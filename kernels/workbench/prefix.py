"""Batch-local, unpublished full-episode exports during subsequent screening waits."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4

from .intake import checksum

OPENING_MS = 15_000


class _OpeningOverlap(Exception):
    """Reject this nomination without treating it as a model/service failure."""


def touches_opening(timeline, start):
    # A prefix is followed by its first source episode, not always episode 1.
    for track in timeline.tracks:
        if track.start <= start < track.end:
            return start - track.start < OPENING_MS
    raise ValueError("Prefix starts outside its source episode")


def relay_batch(home, side, batch_id):
    """Only a confirmed full relay order may opt in, including on a single series."""
    if not batch_id:
        return False
    try:
        uri = (home / "control.sqlite3").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.1)) as db:
            return db.execute("""
                SELECT 1 FROM attempts a JOIN series s ON s.id=a.task
                WHERE a.side=? AND a.batch=? AND a.state='active' AND a.attempt=1
                  AND json_extract(s.choice,'$.mode')='relay'
                  AND json_extract(s.plan,'$.focus') IS NULL
            """, (side, batch_id)).fetchone() is not None
    except (sqlite3.Error, OSError):
        return False


def allowed(home, job):
    if "prefixed" not in job.variants or job.highlight_count < 2:
        return False
    try:
        uri = (home / "control.sqlite3").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.1)) as db:
            return db.execute("""
                SELECT 1 FROM attempts a JOIN series s ON s.id=a.task
                WHERE a.side='b' AND a.batch=? AND a.state='active'
                  AND json_extract(s.choice,'$.mode') IN ('staggered','relay')
                  AND json_extract(s.plan,'$.focus') IS NULL
            """, (job.batch_id,)).fetchone() is not None
    except (sqlite3.Error, OSError):
        return False


def headroom():
    from .resources import snapshot
    row = snapshot()
    if any(row.get(k) is None for k in ("disk", "ram", "vram", "nvenc", "cpu", "gpu", "nvdec")):
        return False
    return (row["disk"] >= 12 * 1024 and row["ram"] >= 12288 and row["vram"] >= 4608
            and row["nvenc"] < 50 and max(row["cpu"], row["gpu"], row["nvdec"]) < 80)


def identity(sources):
    return tuple((p, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                 for p in sources for s in (p.stat(),))


class PrefixQueue:
    """One encoder, one batch and one frozen timeline. Only publish consumes files."""

    def __init__(self, directory, sources, render, capacity=headroom):
        self.directory, self.sources = directory, sources
        self.render, self.capacity = render, capacity
        self.tasks = {}
        self.latest = None
        self._offers = Lock()
        self.stats = dict(started=0, used=0, skipped=0, failed=0)

    def __enter__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="prefix")
        return self

    def __exit__(self, *args):
        self.pool.shutdown(wait=True, cancel_futures=True)

    def _stage(self, spans, options):
        if not self.capacity():
            self.stats["skipped"] += 1
            return None
        before = identity(self.sources)
        path = self.directory / ("prefix-" + uuid4().hex + ".mp4")
        self.stats["started"] += 1
        self.render(spans, path, "prefixed", **options)
        return path, before, checksum(path)

    def offer(self, spans, options):
        key = (spans, tuple(sorted(options.items())))
        with self._offers:
            if key in self.tasks or (self.latest is not None and not self.latest.done()):
                return
            self.latest = self.pool.submit(self._stage, spans, dict(options))
            self.tasks[key] = self.latest

    def use(self, spans, target, options):
        task = self.tasks.pop((tuple(spans), tuple(sorted(options.items()))), None)
        if task is None:
            return False
        try:
            result = task.result()
            if result is None:
                return False
            path, before, digest = result
            if (before != identity(self.sources) or path.resolve() != path
                    or checksum(path) != digest):
                self.stats["failed"] += 1
                return False
            path.replace(target)
        except Exception:
            # The normal foreground stage retains its own verification and error policy.
            self.stats["failed"] += 1
            return False
        self.stats["used"] += 1
        return True


def offer_pick(queue, pick):
    from clipper.media import Span
    spans = tuple(Span(**v) for v in pick.get("spans", [])) or (
        Span(pick["start_ms"], pick["end_ms"]),)
    options = {k: pick[k] for k in ("attenuation_db", "tail_fade_ms", "tail_hold_ms")
               if pick.get(k)}
    queue.offer(spans, options)


def render_prefix(render, spans, path, variant, **kwargs):
    from clipper.media import encoding_policy

    def unavailable():
        raise RuntimeError("Background NVENC unavailable")

    with encoding_policy(None, unavailable):
        return render(spans, path, variant, **kwargs)


def after_preview(future, finished, offer):
    """Let the foreground preview finish first. Never block the model thread."""
    def ready(item):
        if not item.cancelled() and item.exception() is None and not finished.is_set():
            offer()
    future.add_done_callback(ready)


def pipeline_for(job, workers, count, observe):
    if (workers != 2 or count <= workers or set(job.variants) != {"highlight", "prefixed"}):
        return False
    try:
        row = observe()
        return row["ram"] >= 12288 and row["disk"] >= 12288 and row["vram"] >= 4608
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return False


def install(module, home, *, pipeline=False, background=True):
    """Adapt only the dedicated workbench process, preserving native stage ownership."""
    if pipeline:
        from .resources import snapshot
        native_windows = module.map_windows

        def windows(model, items, read, workers):
            if workers <= 1 or not getattr(model, "window_pipeline", False):
                return native_windows(model, items, read, workers)
            batch = read.__self__
            active = (batch.job.highlight_count >= 2 and relay_batch(home, "b", batch.job.batch_id) and
                      pipeline_for(batch.job, workers, len(items), snapshot))
            batch.timings["window_pipeline"] = active
            # Keep the worker's model instance intact. The native window dispatcher
            # only uses its transfer budget, context factory and pipeline capability.
            slots = SimpleNamespace(transfer=model.transfer, window_context=model.window_context,
                                    window_pipeline=active)
            return native_windows(slots, items, read, workers)

        module.map_windows = windows

    class DeskBatch(module.Batch):
        ahead = None
        prior = None

        def select(self, evidence, directory):
            if not background or not self.queue.enabled or not allowed(home, self.job):
                return super().select(evidence, directory)
            start = self.queue.start
            late = (pipeline and set(self.job.variants) == {"highlight", "prefixed"}
                    and relay_batch(home, "b", self.job.batch_id))

            def ready():
                start()
                # Let native preview preparation go first. The model invokes this
                # callback once, only after its next request body is complete.
                pick = self.prior

                def offer():
                    try:
                        offer_pick(self.ahead, pick)
                    except Exception:
                        # A scheduling failure must never disrupt a paid request.
                        self.ahead.stats["failed"] += 1

                if pick is not None:
                    if self.queue.future is None:
                        offer()
                    elif late:
                        after_preview(self.queue.future, self.finished, offer)

            render = partial(render_prefix, super().render_spans)
            with PrefixQueue(directory, self.sources, render) as ahead:
                self.ahead = ahead
                self.timings["prefix_prepare"] = ahead.stats
                self.queue.start = ready
                try:
                    return super().select(evidence, directory)
                finally:
                    self.queue.start = start

        def inspect(self, candidate, edit, *args, **kwargs):
            # Alignment, dialogue restoration and repairs may all move the in-point.
            # Check the actual cut before accepting even a cached review.
            if "prefixed" in self.job.variants and touches_opening(self.timeline, edit.spans[0].start_ms):
                raise _OpeningOverlap
            return super().inspect(candidate, edit, *args, **kwargs)

        def _decision(self):
            decision = super()._decision()
            if decision and "prefixed" in self.job.variants:
                for pick in decision.highlights:
                    if touches_opening(self.timeline, (pick.spans or [pick])[0].start_ms):
                        return None
            return decision

        def publish(self, results):
            if "prefixed" in self.job.variants:
                for row in results["highlights"]:
                    start = (row.get("spans") or [row])[0]["start_ms"]
                    if touches_opening(self.timeline, start):
                        raise ValueError("高光与起始集开场重叠，无法发布接原片版")
                self.timings["prefix_guard_ms"] = OPENING_MS
            return super().publish(results)

        def _screen_pick(self, candidate, evidence, directory, chosen, *args, **kwargs):
            self.prior = chosen[-1] if chosen else None
            self.finished = Event()
            try:
                return super()._screen_pick(candidate, evidence, directory, chosen, *args, **kwargs)
            except _OpeningOverlap:
                self.timings["opening_skips"] = self.timings.get("opening_skips", 0) + 1
                return None
            finally:
                self.finished.set()

        def render_spans(self, spans, path, variant="highlight", **options):
            if variant == "prefixed" and self.ahead and self.ahead.use(spans, path, options):
                return
            return super().render_spans(spans, path, variant, **options)

    module.Batch = DeskBatch
