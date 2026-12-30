"""Bound concurrency within one batch and keep source order on reassembly."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
import os
from threading import BoundedSemaphore
from time import perf_counter

from .phase0 import enabled, record


# A window never leaves its worker, preserving the retry ledger, usage counters,
# request cache and transfer budget. Only its permit changes at the HTTP boundary.
_SLOT = ContextVar("window_slot", default=None)


class _Slot:
    def __init__(self, window, local, requests):
        self.window = window
        self.permits = {"prepare": local, "request": requests}
        self.current = None

    def switch(self, stage):
        if stage == self.current:
            return
        now = perf_counter()
        if self.current:
            self.permits[self.current].release()
            record("b02_window", start_ms=self.window.start_ms, stage=self.current,
                   wait_s=self.wait, seconds=now-self.started)
            self.current = None
        if stage:
            self.permits[stage].acquire()
            self.started = perf_counter()
            self.wait = self.started-now
            self.current = stage

    @contextmanager
    def hold(self):
        token = _SLOT.set(self)
        try:
            self.switch("prepare")
            yield
        finally:
            self.switch(None)
            _SLOT.reset(token)


def window_stage(stage):
    slot = _SLOT.get()
    if slot is not None:
        slot.switch(stage)


def recovery_cut(window, ends):
    """Prefer a real episode boundary in the middle half of a long failed window."""
    start, end = window.start_ms, window.end_ms
    midpoint = (start+end)//2
    margin = max(60_000, (end-start)//4)
    return min((t for t in ends if start+margin <= t <= end-margin),
               key=lambda t: abs(t-midpoint), default=midpoint)


def worker_count(model):
    # Custom adapters can opt in by isolating per-thread usage and accepting
    # the parent transfer budget. Never assume a third-party adapter is safe.
    if not callable(getattr(model, "window_context", None)):
        return 1
    try:
        workers = int(os.getenv("CLIPPER_WINDOW_WORKERS", "2"))
    except ValueError:
        raise ValueError("CLIPPER_WINDOW_WORKERS must be an integer from 1 to 4") from None
    if not 1 <= workers <= 4:
        raise ValueError("CLIPPER_WINDOW_WORKERS must be an integer from 1 to 4")
    return workers


def map_windows(model, windows, read, workers):
    """Keep only the configured number in flight, even for very long batches."""
    if workers <= 1 or len(windows) <= 1:
        return [read(window) for window in windows]
    transfer = model.transfer
    pipeline = (enabled("B02") and len(windows) > workers
                and getattr(model, "window_pipeline", False))
    if pipeline:
        local = BoundedSemaphore(2)
        requests = BoundedSemaphore(workers)
    # At most two additional windows may be local or waiting on a request slot.
    capacity = workers + 2 if pipeline else workers

    def process(window):
        with model.window_context(transfer):
            if pipeline:
                with _Slot(window, local, requests).hold():
                    return read(window)
            return read(window)

    values = [None] * len(windows)
    remaining = iter(enumerate(windows))
    with ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="story") as pool:
        pending = {}
        while True:
            while len(pending) < capacity:
                item = next(remaining, None)
                if item is None:
                    break
                i, window = item
                pending[pool.submit(process, window)] = i
            if not pending:
                return values
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                values[pending.pop(future)] = future.result()
