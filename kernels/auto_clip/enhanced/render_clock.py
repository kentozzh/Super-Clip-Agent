"""Explicit offline clock for the trim,setpts=PTS-STARTPTS,fps=30 render graph."""

import itertools
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from contextvars import ContextVar
from fractions import Fraction
from math import ceil, floor

_active = ContextVar("render_clock", default=None)


class FrameClock:
    """Index actual decoded PTS by FFmpeg fps=30:round=near output tick."""

    def __init__(self, first, last, axis):
        self.axis = tuple(axis)
        self.first, self.last = first, last
        if (
            not self.axis
            or self.axis[0] != first
            or self.axis[-1] >= last
            or any(a >= b for a, b in zip(self.axis, self.axis[1:]))
            or any(not isinstance(t, (int, Fraction)) for t in self.axis)
        ):
            raise ValueError("Unverified presentation axis")
        self.ticks = tuple(floor((p - first) * 30 + Fraction(1, 2)) for p in self.axis)

    def source(self, elapsed):
        tick = elapsed * 30
        if tick != int(tick) or not 0 <= elapsed < self.last - self.first:
            raise ValueError("Outside rendered frame grid")
        # If several input PTS land on the same tick the filter consumes
        # earlier ones before emitting. Never choose a frame by pixel error.
        return self.axis[bisect_right(self.ticks, tick) - 1]


@contextmanager
def use_clock(index):
    if any((clock.first, clock.last) != key[1:] for key, clock in index.items()):
        raise ValueError("Wrong segment")
    token = _active.set(dict(index))
    try:
        yield
    finally:
        _active.reset(token)


def mapped(key, target):
    index = _active.get()
    if index is None:
        return target
    if key not in index:
        raise ValueError("Segment not indexed")
    return index[key].source(target - key[1])


def video_origin(key, start_ms, nominal):
    index = _active.get()
    if index is None:
        return nominal
    if key not in index:
        raise ValueError("Unknown render interval")
    origins = getattr(index[key], "origins", None)
    if origins is None:
        return nominal
    if start_ms not in origins:
        raise ValueError("Unknown output origin")
    return origins[start_ms]


def plan_clocks(parts, media, rendered_frames):
    """Follow per-segment fps, duration trim and video-only concat on verified source axes."""
    from auto_clip.media.timeline import fraction

    clocks, axes = {}, {}
    cursor = expected_ms = 0
    for part in parts:
        asset = media[part.episode_id]
        video = asset.timeline.streams[0]
        base = fraction(part.source_time_base)
        if (
            asset.source.sha256 != part.source_hash
            or part.output_start_ms != expected_ms
            or base <= 0
            or base != fraction(video.original_time_base)
        ):
            raise ValueError("Render identity mismatch")
        if part.episode_id not in axes:
            pts = tuple(fraction(point.original_pts) * base for point in video.points)
            if not pts or any(a >= b for a, b in itertools.pairwise(pts)):
                raise ValueError("Non-monotone presentation axis")
            axes[part.episode_id] = pts
        pts = axes[part.episode_id]
        first = fraction(part.source_start_pts) * base
        last = fraction(part.source_end_pts) * base
        lo, hi = bisect_left(pts, first), bisect_left(pts, last)
        if hi < len(pts) and pts[hi] != last:
            raise ValueError("Ambiguous trim boundary")
        key = (part.source_hash, first, last)
        if key not in clocks:
            clock = FrameClock(first, last, pts[lo:hi])
            clock.origins = {}
            clocks[key] = clock
        clocks[key].origins[expected_ms] = Fraction(cursor, 30)
        # fps rounds each segment independently. concat pads no video frames.
        length = Fraction(part.output_end_ms - expected_ms, 1000)
        ticks = min(floor((last - first) * 30 + Fraction(1, 2)), ceil(length * 30))
        if ticks <= 0:
            raise ValueError("Empty segment")
        cursor += ticks
        expected_ms = part.output_end_ms
    if not cursor or cursor != rendered_frames:
        raise ValueError("Unexpected output frame count")
    return clocks
