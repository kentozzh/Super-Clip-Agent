"""Per-process opt-ins. Never write production metadata or model inputs."""

import json
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

_scope = ContextVar("phasezero_scope", default=None)
_writer = Lock()
OPTIONS = {"A01", "A02", "A03", "A04", "A05", "A06", "A07", "A_CLOCK", "B01", "B02", "B03", "B05", "S2"}


def enabled(option: str) -> bool:
    return option in OPTIONS and option in os.getenv("MAC_PHASE0", "").split(",")


def batch_key() -> str:
    current = _scope.get()
    return current[0] if current is not None else os.getenv("MAC_BATCH", "")


def job_key() -> str:
    current = _scope.get()
    return current[1] if current else ""


@contextmanager
def batch_scope(batch_id: str, job_id: str = ""):
    token = _scope.set((batch_id, job_id))
    try:
        yield
    finally:
        _scope.reset(token)


def record(event: str, **fields) -> None:
    output = os.getenv("MAC_TRACE")
    if not output:
        return
    scope = _scope.get()
    # A separate file per worker avoids interprocess writes to a shared file.
    try:
        directory = Path(output).resolve()
        if not directory.is_relative_to(Path(__file__).resolve().parents[1] / "runtime"):
            return
        row = dict(batch=batch_key(), job=scope[1] if scope else "")
        row.update(fields)
        row.update(event=event, monotonic_ns=time.monotonic_ns())
        with _writer:
            directory.mkdir(parents=True, exist_ok=True)
            with (directory / f"worker-{os.getpid()}.jsonl").open("a", encoding="utf-8") as file:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
    except (OSError, TypeError, ValueError):
        # Telemetry must never change an editorial or publishing decision.
        return
