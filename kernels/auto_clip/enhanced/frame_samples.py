"""Check that a particular source event survived rendering on the correct output clock."""

from collections import defaultdict
from contextlib import ExitStack
from datetime import datetime
from fractions import Fraction
from itertools import islice
from math import floor
from pathlib import Path
from time import perf_counter

import av
import cv2
import numpy as np

from auto_clip.editing.output_first import FPS
from auto_clip.enhanced.audio_samples import event_scope
from auto_clip.enhanced.frame_cache import clear_frame_cache, load_source
from auto_clip.enhanced.render_clock import mapped, video_origin
from auto_clip.media.render import _fit
from auto_clip.media.source_check import _expected_image
from auto_clip.media.timeline import MediaError, fraction, remaining
from auto_clip.models import PreparedMedia
from auto_clip.phase0 import batch_key, enabled, record
from phasezero.seek_index import positions

__all__ = ["clear_frame_cache", "iter_events", "sample_event", "sample_events"]

_MAX_MAE = 12
_MIN_DISTINCT = 3


def _frames(path, targets, deadline, *, project=None, stats=None, seek_from=None):
    """One backward keyframe seek. Only select displayed frames, never repeat an EOF."""
    samples = []
    with av.open(str(path), timeout=remaining(deadline)) as container:
        stream = container.streams.video[0]
        # Most delivered GOPs span several seconds. Decode their preroll with a
        # bounded number of frame workers rather than one thread per CPU.
        stream.thread_type = "FRAME"
        stream.thread_count = 3
        start = targets[0] if seek_from is None else seek_from
        container.seek(floor(start / stream.time_base), stream=stream, backward=True)
        remaining(deadline)
        previous = None
        projected = None

        def sample(until):
            # A01 retains only the exact 48x48 samples used by the original
            # comparison. Never hold one full-resolution frame per target.
            nonlocal projected
            if not project or previous is None:
                return previous
            if projected is None or projected[0] != previous[0]:
                projected = previous[0], project(previous[1]), until
            return projected

        for frame in container.decode(video=0):
            remaining(deadline)
            if stats is not None:
                stats["frames_decoded"] += 1
                if frame.is_corrupt:
                    raise ValueError("Corrupt decoded picture")
            if frame.pts is None:
                raise ValueError("Missing presentation time")
            now = frame.pts * frame.time_base
            if previous and now <= previous[0]:
                raise ValueError("Nonmonotonic presentation time")
            while len(samples) < len(targets) and targets[len(samples)] < now:
                samples.append(sample(now))
            if len(samples) == len(targets):
                break
            previous = now, frame
        while len(samples) < len(targets):
            target = targets[len(samples)]
            if not previous:
                samples.append(None)
                continue
            time, frame = previous
            until = time + (getattr(frame, "duration", None) or 0) * frame.time_base
            samples.append(sample(until) if time <= target < until else None)
        return (stream.width, stream.height), samples


def _thumbnail(rgb, canvas, fit):
    # Black padding can otherwise dominate MAE for mixed portrait/landscape sources.
    left, top = (canvas[0] - fit[0]) // 2, (canvas[1] - fit[1]) // 2
    image = rgb[top:top + fit[1], left:left + fit[0]]
    return cv2.resize(image, (48, 48), interpolation=cv2.INTER_AREA).astype(np.int16)


def _window(media, part, start_ms, end_ms, divisions):
    origin = fraction(media.timeline.common_origin)
    base = fraction(part.source_time_base)
    first, last = (fraction(pts) * base for pts in (part.source_start_pts, part.source_end_pts))
    if (
        abs((first - origin) * 1000 - part.source_start_ms) > 2
        or abs((last - origin) * 1000 - part.source_end_ms) > 2
    ):
        raise ValueError("Source timing conflict")
    offset = Fraction(part.output_start_ms, 1000)
    start = offset + Fraction(start_ms - part.source_start_ms, 1000)
    step = Fraction(end_ms - start_ms, 1000 * divisions)
    return origin, first, last, start, start + step * divisions, [
        start + i * step for i in range(1, divisions)
    ]


def _map_samples(part, window, rendered):
    _, first, last, start, stop, _ = window
    # Use the actual output PTS, not a nominal frame number or the requested clock.
    points = {t: image for t, image in filter(None, rendered) if start <= t < stop}
    # fps=30 runs before concat. Keep the event window on the plan clock,
    # but subtract a frame-aligned video start from the decoded output PTS.
    # Even 1/3 ms of rounding up would otherwise pick the preceding source frame.
    video_start = Fraction((part.output_start_ms * FPS + 500) // 1000, FPS)
    key = (part.source_hash, first, last)
    video_start = video_origin(key, part.output_start_ms, video_start)
    targets = [mapped(key, first + t - video_start) for t in points]
    return points, targets


def _compare(output, media, part, start_ms, end_ms, deadline, *, divisions=6, prepared=None):
    window = _window(media, part, start_ms, end_ms, divisions)
    origin, first, last = window[:3]
    if prepared is None:
        canvas, rendered = _frames(output, window[-1], deadline)
        points, targets = _map_samples(part, window, rendered)
        if not points:
            return []
        _, raw = _frames(media.source.path, targets, deadline)
    else:
        canvas, points, targets, raw = prepared
    fit = _fit(media, canvas)
    seen = set()
    records = []
    for (clock, image), expected, sample in zip(points.items(), targets, raw, strict=True):
        remaining(deadline)
        if not sample:
            continue
        pts, frame = sample
        source_ms = (pts - origin) * 1000
        if (pts in seen or not first <= pts < last
                or not start_ms <= source_ms < end_ms):
            continue
        seen.add(pts)
        if prepared is None:
            source = _expected_image(frame.to_ndarray(format="rgb24"), media, canvas)
            reference = _thumbnail(source, canvas, fit)
            actual = _thumbnail(image.to_ndarray(format="rgb24"), canvas, fit)
        else:
            reference, actual = frame, image
        error = float(np.abs(reference - actual).mean())
        records.append({
            "source_ms": round(float(source_ms), 3),
            "expected_source_ms": round(float((expected - origin) * 1000), 3),
            "output_ms": round(float(clock * 1000), 3),
            "mae": round(error, 4), "match": error <= _MAX_MAE,
        })
    return records


def _sample_event(
    output: Path, media: PreparedMedia, part, start_ms: int, end_ms: int, deadline_at: datetime,
    *, prepared=None,
) -> dict:
    """Verify distinct source frames, including actual in-event frames for tiny cues."""
    result = {"status": "insufficient", "reason": "", "frames": [], "matches": 0}
    try:
        remaining(deadline_at)
        if media.source.sha256 != part.source_hash:
            return {**result, "reason": "source_identity"}
        if not part.source_start_ms <= start_ms < end_ms <= part.source_end_ms:
            return {**result, "reason": "outside_segment"}
        scope = event_scope(part, start_ms, end_ms)
        result.update(scope)
        if scope.get("reason"):
            return result
        begin, end = scope.get("context_ms", scope["event_ms"])
        records = _compare(output, media, part, begin, end, deadline_at,
                           divisions=6 if scope["independent"] else 12, prepared=prepared)
        remaining(deadline_at)
    except MediaError as error:
        return {**result, "reason": error.code}
    except (av.error.FFmpegError, cv2.error, OSError, ValueError, IndexError, ArithmeticError):
        return {**result, "reason": "decode_failed"}
    matches = sum(r["match"] for r in records)
    result.update(frames=records, matches=matches)
    if not scope["independent"]:
        offset = part.output_start_ms - part.source_start_ms
        for row in records:
            row["in_event"] = (
                start_ms <= row["source_ms"] < end_ms
                and start_ms <= row["output_ms"] - offset < end_ms
            )
        core = [r for r in records if r["in_event"]]
        result["event_matches"] = sum(r["match"] for r in core)
        if not core:
            return {**result, "reason": "no_event_frame"}
        if not all(r["match"] for r in core):
            return {**result, "status": "mismatch", "reason": "event_frame"}
    if matches >= _MIN_DISTINCT:
        result.update(status="matched")
    elif len(records) - matches >= _MIN_DISTINCT:
        result.update(status="mismatch", reason="frame_content")
    else:
        result.update(reason="insufficient_frames")
    return result


def _anchor(container, stream, target):
    """Ask the demuxer which key packet the original event seek would use."""
    container.seek(floor(target / stream.time_base), stream=stream, backward=True)
    packet = next(container.demux(stream), None)
    if not packet or not packet.is_keyframe or packet.pos is None or packet.pos < 0:
        raise ValueError("No unambiguous anchor")
    return packet.pos, packet.pts, packet.dts


def _transform(media):
    video = next(v for v in media.source.streams if v.kind == "video")
    return (
        video.width, video.height, video.rotation_degrees,
        fraction(video.sample_aspect_ratio) if video.sample_aspect_ratio else 1,
        fraction(media.timeline.common_origin), getattr(media.timeline, "mapping_version", "1"),
    )


def _complete_windows(requests, samples):
    # A missing output frame forces native review for the entire affected
    # event, never a partial comparison or a substitute frame.
    return {
        index: [samples[t][:2] for t in times]
        for index, _, times in requests
        if times and all(samples.get(t) is not None for t in times)
    }


def _identity(path):
    stat = Path(path).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _source_positions(path, windows, deadline, stats, batch, stack):
    # Only reuse the exact observation made by _anchor for this source.
    # Decoded pixels still go through load_source, including its transform key.
    identity = _identity(path)
    source = windows[0][1].source.sha256
    version = av.__version__, tuple(av.library_versions.items())
    container = None

    def observe(target):
        nonlocal container
        if container is None:
            container = stack.enter_context(av.open(str(path), timeout=remaining(deadline)))
            stats["source_opens"] += 1
        stream = container.streams.video[0]
        codec = stream.codec_context
        layout = (container.format.name, stream.index, stream.time_base,
                  (stream.width, stream.height), codec.name, codec.pix_fmt,
                  codec.colorspace, codec.color_range)
        anchor = _anchor(container, stream, target)
        if identity != _identity(path):
            raise ValueError("Source changed during indexing")
        return layout, anchor

    anchors = {}
    layout = None
    for _, media, times in windows:
        if source != media.source.sha256:
            raise ValueError("Mixed source group")
        target = times[0]
        if target in anchors:
            continue
        key = ("video:0/backward/v1", batch, source, identity, version, target)
        (header, anchor), hit = positions.resolve(
            key, lambda target=target: observe(target), lambda: remaining(deadline)
        )
        if layout is not None and layout != header:
            raise ValueError("Source stream changed")
        layout = header
        anchors[target] = anchor
        stats["index_hits" if hit else "index_misses"] += 1
    return identity, layout, anchors


def _read_windows(path, windows, deadline, stats, *, source_canvas=None, batch=""):
    """Decode each compatible keyframe group once, returning samples in event order."""
    result = {}
    with ExitStack() as stack:
        indexed = source_canvas and batch and enabled("S2")
        if indexed:
            identity, layout, anchors = _source_positions(
                path, windows, deadline, stats, batch, stack
            )
            size = layout[3]
        else:
            container = stack.enter_context(av.open(str(path), timeout=remaining(deadline)))
            if source_canvas:
                stats["source_opens"] += 1
            stream = container.streams.video[0]
            size = stream.width, stream.height
            anchors = {}
            if source_canvas and batch:
                identity = _identity(path)
                codec = stream.codec_context
                layout = (container.format.name, stream.index, stream.time_base, size,
                          codec.name, codec.pix_fmt, codec.colorspace, codec.color_range)
        canvas = source_canvas or size
        groups = defaultdict(list)
        for index, media, targets in windows:
            remaining(deadline)
            fit = _fit(media, canvas)
            if targets[0] not in anchors:
                anchors[targets[0]] = _anchor(container, stream, targets[0])
            anchor = anchors[targets[0]]
            groups[anchor, fit].append((index, media, targets))
        for (anchor, fit), requests in groups.items():
            media = requests[0][1]
            targets = sorted({target for _, _, times in requests for target in times})

            def project(frame, media=media, fit=fit):
                if (frame.width, frame.height) != size:
                    raise ValueError("Variable geometry")
                pixels = frame.to_ndarray(format="rgb24")
                if source_canvas:
                    pixels = _expected_image(pixels, media, canvas)
                return _thumbnail(pixels, canvas, fit)

            def decode(times, seek_from=targets[0], project=project):
                # A partial hit must still seek from this group's first target.
                # Changing the starting packet can change open-GOP output.
                stats["source_reads" if source_canvas else "output_reads"] += 1
                actual, samples = _frames(path, times, deadline, project=project,
                                          stats=stats, seek_from=seek_from)
                if actual != size or (source_canvas and any(item is None for item in samples)):
                    raise ValueError("Incomplete group")
                return dict(zip(times, samples, strict=True))

            if source_canvas and batch:
                profile = (
                    batch, media.source.sha256, identity, layout, anchor, _transform(media),
                    av.__version__, tuple(av.library_versions.items()), cv2.__version__,
                    "rgb24/fit-lanczos4/area48/v1", canvas, fit,
                )
                samples = load_source(profile, targets, decode, deadline, stats)
            else:
                samples = decode(targets)
            result.update(_complete_windows(requests, samples))
        if source_canvas and batch and identity != _identity(path):
            raise ValueError("Source changed during sampling")
    return canvas, result


def _prepare(requests, deadline, batch, stats):
    windows, outputs, sources = {}, defaultdict(list), defaultdict(list)
    samples = {}
    for i, (output, media, part, start, end, _) in enumerate(requests):
        if (media.source.sha256 != part.source_hash
                or not part.source_start_ms <= start < end <= part.source_end_ms):
            continue
        scope = event_scope(part, start, end)
        if scope.get("reason"):
            continue
        left, right = scope.get("context_ms", scope["event_ms"])
        w = _window(media, part, left, right, 6 if scope["independent"] else 12)
        windows[i] = w
        outputs[output].append((i, media, w[-1]))
    for output, jobs in outputs.items():
        canvas, rendered = _read_windows(output, jobs, deadline, stats)
        for i, media, _ in jobs:
            if i not in rendered:
                stats["incomplete_output_events"] += 1
                continue
            points, targets = _map_samples(requests[i][2], windows[i], rendered[i])
            if not points:
                continue
            samples[i] = canvas, points, targets
            key = media.source.path, media.source.sha256, canvas, _transform(media)
            sources[key].append((i, media, targets))
    for (path, _, canvas, _), jobs in sources.items():
        _, raw = _read_windows(path, jobs, deadline, stats, source_canvas=canvas, batch=batch)
        for i, _, _ in jobs:
            samples[i] = (*samples[i], raw[i])
    return samples


def iter_events(requests):
    """Limit speculative work and let verification stop at the first failure."""
    merge = enabled("A01")
    batch = batch_key() if enabled("A02") else ""
    requests = iter(requests)
    while group := list(islice(requests, 16 if merge else 1)):
        deadline = min(r[-1] for r in group)
        prepared = {}
        if merge or batch:
            stats = defaultdict(int)
            started = perf_counter()
            try:
                if remaining(deadline) > 10:
                    prepared = _prepare(group, deadline, batch, stats)
            except (MediaError, av.error.FFmpegError, cv2.error, OSError, ValueError,
                    IndexError, ArithmeticError, StopIteration):
                # Fall back to the original per-event path, including its EOF
                # handling and error order. Never substitute a nearby frame.
                stats["fallback"] = 1
            record("frame_group", events=len(group), prepared=len(prepared),
                   elapsed_s=perf_counter() - started, **stats)
        for i, args in enumerate(group):
            yield _sample_event(*args, prepared=prepared.get(i))


def sample_events(requests):
    """Batch version of sample_event for offline replay."""
    return list(iter_events(requests))


def sample_event(
    output: Path, media: PreparedMedia, part, start_ms: int, end_ms: int, deadline_at: datetime,
) -> dict:
    args = (output, media, part, start_ms, end_ms, deadline_at)
    if enabled("A02") and batch_key():
        return next(iter_events((args,)))
    return _sample_event(*args)
