"""Fingerprint the actual local inference assets, never download during a job."""

import atexit
import hashlib
import os
import threading
from contextlib import ExitStack
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from auto_clip.phase0 import enabled, record
from auto_clip.providers.base import ProviderError

_LOCK = threading.Lock()
_HANDLES = ExitStack()
_PROJECT = Path(__file__).resolve().parent.joinpath("../../../../..").resolve()
_TRUSTED_ROOTS = (_PROJECT / "runtime" / "weights", _PROJECT / ".cache" / "models")
_snapshot = None


def release_snapshot() -> None:
    """Release the one worker-local, immutable Windows snapshot between runs."""
    global _snapshot
    with _LOCK:
        _snapshot = None
        _HANDLES.close()


atexit.register(release_snapshot)


def _packages():
    versions = []
    for package in ("faster-whisper", "ctranslate2"):
        try:
            package_version = version(package)
        except PackageNotFoundError:
            package_version = "not-installed"
        versions.append(f"{package}:{package_version}\0".encode())
    return tuple(versions)


def _fingerprint(files, packages):
    digest = hashlib.sha256()
    for file in files:
        digest.update(file.name.encode("utf-8") + b"\0")
        with file.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
    for item in packages:
        digest.update(item)
    return digest.hexdigest()


def _identity(files, packages):
    identities = []
    for file in files:
        info = file.stat()
        if file.resolve() != file or info.st_nlink != 1:
            raise OSError("Snapshot must contain isolated regular files")
        identities.append((file, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
    return tuple(identities), packages


def _locked_fingerprint(files, packages):
    """A05. Never infer immutability from mtime or a read-only attribute."""
    import _winapi

    global _snapshot
    with _LOCK:
        key = _identity(files, packages)
        if _snapshot is not None and _snapshot[0] == key:
            record("weights", hit=True, read_bytes=0)
            return _snapshot[1]
        _snapshot = None
        _HANDLES.close()
        with ExitStack() as handles:
            for file in files:
                # FILE_SHARE_READ only. Existing writers prevent acquisition,
                # subsequent writers and renames are denied until CloseHandle.
                handle = _winapi.CreateFile(
                    str(file), _winapi.GENERIC_READ, 1, 0, _winapi.OPEN_EXISTING, 0, 0,
                )
                handles.callback(_winapi.CloseHandle, handle)
            digest = _fingerprint(files, packages)
            if _identity(files, packages) != key:
                raise OSError("Snapshot changed while acquiring read handles")
            _HANDLES.enter_context(handles.pop_all())
            _snapshot = (key, digest)
            record("weights", hit=False, read_bytes=sum(item[3] for item in key[0]))
            return digest


def model_fingerprint(path: Path) -> str:
    try:
        required = ("model.bin", "config.json", "tokenizer.json")
        if not all((path / name).is_file() for name in required):
            raise OSError
        files = sorted(
            {
                *(path / name for name in required),
                *path.glob("vocabulary.*"),
                *path.glob("preprocessor_config.json"),
            }
        )
        packages = _packages()
        snapshot = os.getenv("MAC_WHISPER_SNAPSHOT")
        if enabled("A05") and os.name == "nt" and snapshot:
            try:
                root = path.resolve(strict=True)
                if (any(root.is_relative_to(directory) for directory in _TRUSTED_ROOTS)
                        and root == Path(snapshot).resolve(strict=True)):
                    return _locked_fingerprint([root / f.name for f in files], packages)
            except (OSError, RuntimeError, ValueError):
                record("weights", hit=False, reason="unlocked")
        return _fingerprint(files, packages)
    except OSError:
        raise ProviderError(
            "Local ASR model files are missing or unreadable",
            code="configuration_invalid",
            stage="asr",
        ) from None
