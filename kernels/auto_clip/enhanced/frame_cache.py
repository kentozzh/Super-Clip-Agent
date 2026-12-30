"""Process-local A02. Only immutable source thumbnails enter this cache."""

from bisect import bisect_right, insort
from collections import OrderedDict, defaultdict
from threading import Lock
from zlib import crc32

import numpy as np

from auto_clip.media.timeline import remaining
from phasezero.seek_index import positions
from phasezero.telemetry import job_key

# 2048 * 48 * 48 * 3 * 2 = 27 MiB of sampled pixels per worker.
_LIMIT = 2048
_images = OrderedDict()
_owners = {}
_times = defaultdict(list)
_guard = Lock()
_writers = tuple(Lock() for _ in range(64))


def clear_frame_cache():
    """Reset between isolated runs after the workers have drained."""
    with _guard:
        _images.clear()
        _times.clear()
        _owners.clear()
    positions.clear()


def _drop(key):
    profile, pts = key
    del _images[key]
    _owners.pop(key, None)
    _times[profile].remove(pts)
    if not _times[profile]:
        del _times[profile]


def load_source(profile, targets, decode, deadline, stats):
    """Resolve exact requested ticks to *observed* source PTS, never to rounded clocks.

    Serialize misses only within a source / transform / seek anchor. Lock wait
    is bounded: under pressure the caller uses ordinary, uncached sampling.
    """
    writer = _writers[hash(profile) % len(_writers)]
    if not writer.acquire(timeout=min(2.0, remaining(deadline) / 4)):
        raise TimeoutError("Source sample busy")
    try:
        found = {}
        owner = job_key()
        with _guard:
            for target in targets:
                times = _times.get(profile, ())
                pos = bisect_right(times, target)
                if not pos:
                    continue
                key = profile, times[pos - 1]
                pts, image, until = _images[key]
                writer_job, end, checksum = _owners[key]
                if (pts != key[1] or until != end or image.flags.writeable
                        or image.shape != (48, 48, 3) or image.dtype != np.int16
                        or not image.flags.c_contiguous or crc32(image) != checksum):
                    _drop(key)
                    stats["source_invalid"] += 1
                    continue
                if pts <= target < until:
                    _images.move_to_end(key)
                    found[target] = pts, image, until
                    if owner and writer_job and writer_job != owner:
                        stats["cross_job_hits"] += 1
        stats["source_hits"] += len(found)
        missing = [t for t in targets if t not in found]
        if missing:
            fresh = decode(missing)
            remaining(deadline)
            if set(fresh) != set(missing) or any(
                not pts <= tick < until or thumbnail.shape != (48, 48, 3)
                or thumbnail.dtype != np.int16 or not thumbnail.flags.c_contiguous
                for tick, (pts, thumbnail, until) in fresh.items()
            ):
                raise ValueError("Invalid source sample")
            # Publish only after the entire requested group has validated.
            with _guard:
                for pts, thumbnail, until in fresh.values():
                    key = profile, pts
                    thumbnail = np.frombuffer(thumbnail.tobytes(), dtype=np.int16).reshape(thumbnail.shape)
                    if key not in _images:
                        insort(_times[profile], pts)
                    _images[key] = pts, thumbnail, until
                    _owners[key] = owner, until, crc32(thumbnail)
                    _images.move_to_end(key)
                while len(_images) > _LIMIT:
                    _drop(next(iter(_images)))
            found.update(fresh)
        with _guard:
            stats["source_cache_bytes"] = len(_images) * 48 * 48 * 3 * 2
        return found
    finally:
        writer.release()
