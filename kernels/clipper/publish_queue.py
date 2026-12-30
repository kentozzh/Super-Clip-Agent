"""B01. Render at most two frozen cuts. The caller alone commits in rank order."""
import os
import shutil
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock
from time import perf_counter
from uuid import uuid4

from .media import Span, encoding_policy
from .phase0 import enabled, record


_RENDER_SLOTS = BoundedSemaphore(2)  # Across concurrently running batches in this process.


@dataclass
class Export:
    rank: int
    item: dict
    name: str
    path: Path
    spans: tuple[Span, ...]
    options: dict
    extra: dict
    reused: bool
    pending: Future | None = None

    @classmethod
    def plan(cls, batch, variant, rank, item):
        cut = Span(item["start_ms"], item["end_ms"])
        spans = tuple(Span(**s) for s in item.get("spans", [])) or (cut,)
        name = f"export/{rank}/{variant}"
        path = batch.job.workdir / f"{rank}-{variant}.mp4"
        options = {k: item[k] for k in ("attenuation_db", "tail_fade_ms", "tail_hold_ms") if item.get(k)}
        extra = {"cut": [cut.start_ms, cut.end_ms], **options}
        if len(spans) > 1:
            extra["spans"] = item["spans"]
        reused = bool(batch.cached(name, extra) and batch.store.ready_output(batch.job.id, variant, rank))
        return cls(rank, item, name, path, spans, options, extra, reused)

    def write(self, batch, variant, multiple, previous):
        preview = batch.previews.get((self.spans, tuple(sorted(self.options.items()))))
        if variant == "highlight" and preview and preview.exists():
            preview.replace(self.path)
        elif self.pending is not None:
            # Consume a failed future once. Only the original stage retry policy
            # can request another render, and that attempt runs synchronously.
            future, self.pending = self.pending, None
            future.result().replace(self.path)
        else:
            batch.render_spans(self.spans, self.path, variant, **self.options)
        if getattr(batch.job, "folder", None):
            return batch.store.deliver(batch.job, self.path, self.item, self.rank, variant,
                                       multiple, previous.get("path"))
        return self.path


def _prepare(batch, task, path, pressure, encoding_lock):
    # render_spans includes the original stream, timestamp and full decode checks.
    # No writing to the canonical path, SQLite or the delivery folder here.
    def fallback():
        pressure.set()
        record("b01_nvenc_fallback", job=batch.job.id, rank=task.rank)

    started = perf_counter()
    with _RENDER_SLOTS, encoding_policy(encoding_lock, fallback):
        acquired = perf_counter()
        try:
            batch.render_spans(task.spans, path, "prefixed", **task.options)
        except Exception:
            pressure.set()
            raise
        finally:
            record("b01_render", job=batch.job.id, rank=task.rank, wait_s=acquired-started,
                   seconds=perf_counter()-acquired, failed=not path.is_file())
    return path


def _has_space(path):
    try:
        return shutil.disk_usage(path).free >= 10 * 1024**3
    except OSError:
        return False


def exports(batch, variant, highlights):
    """Caller must close this iterator even when checkpointing is interrupted."""
    tasks = (Export.plan(batch, variant, rank, item) for rank, item in enumerate(highlights, 1))
    lanes = os.getenv("MAC_B01_LANES", "2")
    if (variant != "prefixed" or len(highlights) < 2 or not enabled("B01")
            or lanes not in {"verify", "2"} or not _has_space(batch.job.workdir)):
        yield from tasks
        return

    pending = deque()
    pressure = Event()
    # In verify mode the encoder is serialized. The previous file can still
    # complete its full decode and timestamp checks while the next encodes.
    encoding_lock = Lock() if lanes == "verify" else None
    with ExitStack() as stack:
        try:
            # Use the workdir's inherited ACL on Windows. Files are owned only
            # by this attempt and cleaned up after the render threads drain.
            folder = batch.job.workdir / ("b01-" + uuid4().hex[:12])
            folder.mkdir()
            stack.callback(_cleanup, folder.rmdir)
            staged = stack.enter_context(ExitStack())
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=2, thread_name_prefix="prefixed"))
        except (OSError, RuntimeError):
            yield from tasks
            return
        while True:
            while len(pending) < 2 and not pressure.is_set():
                if not _has_space(batch.job.workdir):
                    pressure.set()
                    break
                task = next(tasks, None)
                if task is None:
                    break
                pending.append(task)
                if not task.reused:
                    path = folder / task.path.name
                    staged.callback(_cleanup, path.unlink)
                    try:
                        task.pending = pool.submit(_prepare, batch, task, path, pressure, encoding_lock)
                    except RuntimeError:
                        pressure.set()
            if not pending:
                break
            yield pending.popleft()
    if pressure.is_set():
        record("b01_serial_fallback", job=batch.job.id)
        yield from tasks


def _cleanup(remove):
    with suppress(OSError):
        remove()
