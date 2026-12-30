"""Verified, per-batch packet tables below B's existing timeline LRU."""

import json
import time
from collections import Counter
from pathlib import Path
from threading import Lock

from phasezero.fixtures import sha
from phasezero.seek_index import BusySeek, SeekIndex

_guard = Lock()
_readers = {}


def identity(path):
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


class NotCacheable(Exception):
    pass


class BatchPackets:
    def __init__(self, batch, sources, hashes, version):
        if not batch or not version:
            raise ValueError("Unknown packet scope")
        self.scope = batch, version, "show_packets/pts,duration,flags/v1"
        self.sources = {}
        self.stats = Counter()
        self.index = SeekIndex(32)
        for source, expected in zip(sources, hashes, strict=True):
            path = Path(source).resolve()
            info = identity(path)
            if path in self.sources or sha(path) != expected or info != identity(path):
                raise ValueError("Wrong packet source")
            self.sources[path] = (info, expected)

    def __enter__(self):
        with _guard:
            if self.sources.keys() & _readers.keys():
                raise ValueError("Source already registered")
            _readers.update(dict.fromkeys(self.sources, self))
        return self

    def __exit__(self, *_):
        with _guard:
            for path in self.sources:
                del _readers[path]
        self.index.clear()

    def get(self, path, params, read):
        info, expected = self.sources[path]

        def check():
            if identity(path) != info:
                raise ValueError("Source changed during batch")

        check()

        def build():
            data = read()
            if not data:
                raise NotCacheable(data)
            check()
            payload = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
            if len(payload) > 1024 * 1024:
                raise NotCacheable(data)
            return payload

        start = time.monotonic()
        try:
            raw, hit = self.index.resolve(
                (self.scope, expected, params), build, lambda: 1
            )
        except NotCacheable as exc:
            return exc.args[0]
        except BusySeek:
            # Contention must not turn a valid interval into a missing one.
            return read()
        check()
        out = json.loads(raw)
        with _guard:
            self.stats["hits" if hit else "builds"] += 1
            self.stats["hit_ms" if hit else "build_ms"] += round(
                (time.monotonic() - start) * 1000, 3
            )
            if not hit:
                self.stats["published_bytes"] += len(raw)
        return out


def packets(source, params, read):
    with _guard:
        if not _readers:
            cache = None
        else:
            path = Path(source).resolve()
            cache = _readers.get(path)
    if cache is None:
        return read()
    return cache.get(path, params, read)
