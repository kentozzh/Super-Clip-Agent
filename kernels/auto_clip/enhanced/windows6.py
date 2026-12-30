"""Isolated local evidence tasks. Cache exact source windows only, never match decisions."""

import asyncio
import hashlib
import time
from collections import OrderedDict
from threading import Lock

import av
import numpy as np

from auto_clip.media.timeline import remaining
from auto_clip.phase0 import batch_key, record

_samples = OrderedDict()
_guard = Lock()
_slots = [Lock() for _ in range(32)]
_LIMIT = 256  # At most 256 x 1240 ms x 8000 samples/s x 8 B, ~19.4 MiB.


def clear():
    with _guard:
        _samples.clear()


def identity(path):
    s = path.stat()
    return (path.resolve(), s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def read(path, sha, start, length, before, after, deadline, decode):
    batch = batch_key()
    if not batch or not 0 < length <= 1240:
        return decode(path, start, length, deadline)
    initial = identity(path)
    key = (
        batch,
        sha,
        initial,
        start,
        length,
        before,
        after,
        "audio:0/absolute/mono/flt/8k/f64/preroll500/fresh/no-pad/v1",
        av.__version__,
    )
    writer = _slots[hash(key) % len(_slots)]
    tick = time.monotonic()
    if not writer.acquire(timeout=min(0.25, remaining(deadline) / 8)):
        record("a06_busy")
        return decode(path, start, length, deadline)
    try:
        remaining(deadline)
        with _guard:
            data = _samples.pop(key, None)
            if data and hashlib.sha256(data[0]).digest() == data[1] and initial == identity(path):
                _samples[key] = data
                record("a06_read", hit=True, size=len(data[0]), elapsed=time.monotonic() - tick)
                return np.frombuffer(data[0], dtype=np.float64)
        pcm = decode(path, start, length, deadline)
        remaining(deadline)
        if (
            pcm is None
            or pcm.dtype != np.float64
            or pcm.shape != (length * 8,)
            or not np.isfinite(pcm).all()
            or identity(path) != initial
        ):
            return pcm
        raw = pcm.tobytes()
        with _guard:
            _samples[key] = (raw, hashlib.sha256(raw).digest())
            while len(_samples) > _LIMIT:
                _samples.popitem(last=False)
        record("a06_read", hit=False, size=len(raw), elapsed=time.monotonic() - tick)
        return np.frombuffer(raw, dtype=np.float64)
    finally:
        writer.release()


async def pair(motion, voice):
    async def local(call):
        start = time.monotonic()
        try:
            return await asyncio.to_thread(*call)
        finally:
            record("a07_lane", start=start, seconds=time.monotonic() - start)

    return await asyncio.gather(local(motion), local(voice), return_exceptions=True)
