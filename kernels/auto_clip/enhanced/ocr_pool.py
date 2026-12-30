"""Opt-in per-batch CPU workers. Only the model survives a scan."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import ContextVar
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

_active = ContextVar("ocr_job", default=None)
_scan = ContextVar("ocr_scan", default=None)


def request_id(request):
    raw = json.dumps(
        {k: v for k, v in request.items() if k != "id"}, sort_keys=True, allow_nan=False
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def verify(reply, request):
    if reply.get("id") != request["id"] or request_id(request) != request["id"] or "error" in reply:
        raise RuntimeError("Stale or failed OCR request")
    rows = reply.get("rows")
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("No OCR frames returned")
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != (3 if request["kind"] == "scene" else 2)
            or not isinstance(row[-1], list)
        ):
            raise TypeError("Malformed scan")
        for line in row[-1]:
            if (
                not isinstance(line, list)
                or len(line) != 2
                or not isinstance(line[0], str)
                or not line[0].strip()
                or type(line[1]) not in (int, float)
                or not 0 <= line[1] <= 1
            ):
                raise RuntimeError("Invalid recognition")
    if request["kind"] == "scene":
        expected = {i: stamp for _, entries in request["tasks"] for i, stamp in entries}
        for i, stamp, _ in rows:
            if expected.pop(i, None) != stamp:
                raise RuntimeError("Unexpected OCR timestamp")
        if expected:
            raise RuntimeError("Incomplete OCR scan")
    else:
        _, _, start, end = request["tasks"]
        stamps = [ms for ms, _ in rows]
        if not start <= stamps[0] <= stamps[-1] < end or stamps != sorted(set(stamps)):
            raise RuntimeError("Invalid OCR cut")
    return rows


def _child():
    mask = int(os.environ.pop("MAC_OCR_WORKER_MASK", "0"))
    if mask:
        import ctypes

        kernel = ctypes.windll.kernel32
        proc = ctypes.c_void_p(-1)
        actual, system = ctypes.c_size_t(), ctypes.c_size_t()
        if not (
            kernel.SetProcessAffinityMask(proc, ctypes.c_size_t(mask))
            and kernel.GetProcessAffinityMask(proc, ctypes.byref(actual), ctypes.byref(system))
            and actual.value == mask
        ):
            raise OSError("Cannot verify OCR affinity")
    # -I: no application packages, credentials, or inherited interpreter paths.
    spec = importlib.util.spec_from_file_location("ocr", Path(__file__).with_name("ocr.py"))
    ocr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ocr)
    stream = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        weights = ocr.model_key()
        model = ocr._engine()
        ocr._engine = lambda: model
        print(
            json.dumps({"ready": weights, **({"mask": mask} if mask else {})}),
            file=stream,
            flush=True,
        )
        batch = None
        for seq, line in enumerate(sys.stdin):
            req = json.loads(line)
            try:
                if batch is None:
                    batch = req["batch"]
                if (
                    req["id"] != request_id(req)
                    or req["batch"] != batch
                    or req["seq"] != seq
                    or req["weights"] != weights
                    or req["end"] <= time.time()
                ):
                    raise ValueError("Unexpected scan")
                tasks = req["tasks"]
                paths = [p for p, _ in tasks] if req["kind"] == "scene" else [tasks[0]]
                if len(paths) != len(req["inputs"]):
                    raise ValueError("Unexpected source count")
                for path, (_, expected) in zip(paths, req["inputs"]):
                    with open(path, "rb") as f:
                        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                            raise ValueError("Source changed")
                start = time.monotonic()
                if req["kind"] == "scene":
                    rows = ocr._batch(tasks, req["end"] - 2)
                elif req["kind"] == "cut":
                    path, origin, a, b = tasks
                    with contextlib.redirect_stdout(io.StringIO()) as buf:
                        ocr._worker(path, Fraction(origin), a, b)
                    rows = json.loads(buf.getvalue())
                else:
                    raise ValueError("Unknown scan")
                msg = {"id": req["id"], "rows": rows, "seconds": time.monotonic() - start}
                print(json.dumps(msg, allow_nan=False), file=stream, flush=True)
            except Exception as exc:  # noqa: BLE001 - terminate the isolated worker on any native failure
                print(
                    json.dumps({"id": req["id"], "error": type(exc).__name__}),
                    file=stream,
                    flush=True,
                )
                return


def _read(proc, request=None):
    if request is not None:
        proc.stdin.write(json.dumps(request, allow_nan=False) + "\n")
        proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("OCR process exited")
    return json.loads(line)


def _remaining(deadline):
    left = deadline.timestamp() - time.time()
    if left <= 0:
        raise TimeoutError("OCR expired")
    return left


def worker_env(kind):
    if kind not in ("scene", "cut"):
        raise ValueError("Unknown OCR profile")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DASHSCOPE_", "QWEN_", "AUTO_CLIP_", "MAC_"))
    }
    env["GLOG_minloglevel"] = "2"
    if kind == "scene":
        env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    return env


class BatchOCR:
    def __init__(self, count, trace, *, profiles=False, masks=None):
        self.masks = tuple(masks or ())
        self.affinity = {}
        if masks is not None and (
            len(self.masks) != count
            or any(type(m) is not int or not 0 < m < 2**64 for m in self.masks)
            or (count == 2 and self.masks[0] & self.masks[1])
        ):
            raise ValueError("Invalid or overlapping OCR affinity")
        self.profiles = profiles
        self.kinds = {}
        self.readers = []
        if count not in (1, 2):
            raise ValueError("Only one or two OCR workers supported")
        self.count = count
        self.trace = trace
        self.batch = None
        self.free = queue.Queue(count)
        self.procs = []
        self.lock = threading.Lock()
        self.closed = False

    def record(self, **row):
        with self.lock, self.trace.open("a", encoding="utf8") as f:
            print(json.dumps(row, allow_nan=False), file=f)

    def _ready(self, proc):
        result = {"ready": self.weights}
        if self.masks:
            result["mask"] = self.affinity[proc.pid]
        return result

    def _start(self, kind, mask=None):
        from . import ocr

        env = worker_env(kind)
        if self.masks:
            mask = mask or self.masks[len(self.procs)]
            env["MAC_OCR_WORKER_MASK"] = str(mask)
        proc = subprocess.Popen(
            [
                str(ocr._paths(None)[0]),
                "-IB",
                "-W",
                "ignore",
                str(Path(__file__).resolve()),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="ascii",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=env,
        )
        self.procs.append(proc)
        if self.masks:
            self.affinity[proc.pid] = mask
        self.kinds[proc.pid] = kind
        reader = self.executor.submit(_read, proc)
        self.readers.append(reader)
        return proc, reader

    def for_kind(self, proc, seq, kind, deadline, row):
        if not self.profiles or self.kinds[proc.pid] == kind:
            return proc, seq
        _remaining(deadline)
        start = time.monotonic()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        _remaining(deadline)
        new, reader = (
            self._start(kind, self.affinity[proc.pid]) if self.masks else self._start(kind)
        )
        try:
            if reader.result(timeout=_remaining(deadline)) != self._ready(new):
                raise RuntimeError("Profile worker initialization failed")
            _remaining(deadline)
        except BaseException:
            if new.poll() is None:
                new.kill()
            new.wait()
            raise
        row.update(replaces=proc.pid, switch_s=time.monotonic() - start)
        return new, 0

    def __enter__(self):
        from . import ocr

        if self.closed or self.procs:
            raise RuntimeError("Do not reuse an OCR pool")
        self.weights = ocr.model_key()
        self.executor = ThreadPoolExecutor(self.count)
        started = time.monotonic()
        try:
            for _ in range(self.count):
                self._start("scene")
            readers = self.readers
            for proc, reader in zip(self.procs, readers):
                if reader.result(timeout=max(0, 50 - (time.monotonic() - started))) != self._ready(
                    proc
                ):
                    raise RuntimeError("Different OCR model")
                self.free.put((proc, 0))
            self.record(
                status="ready",
                workers=self.count,
                profiles=self.profiles,
                masks=self.masks,
                seconds=time.monotonic() - started,
                weights=self.weights,
            )
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *exc):
        self.closed = True
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        self.executor.shutdown(wait=True)
        for proc in self.procs:
            proc.stdin.close()
            proc.stdout.close()

    @contextlib.contextmanager
    def bind(self, store, job, lease):
        if self.batch is None:
            self.batch = job.batch_id
        if (
            not self.batch
            or self.batch != job.batch_id
            or job.job_id != lease.job_id
            or self.closed
        ):
            raise ValueError("Wrong batch or lease")
        cancelled = threading.Event()

        def check():
            from auto_clip.jobs.store import StaleLeaseError

            if cancelled.is_set() or self.closed:
                raise StaleLeaseError("Cancelled OCR")
            with store._db() as db:
                if store._assert_lease(db, lease, datetime.now(UTC)) != self.batch:
                    raise StaleLeaseError("OCR batch changed")

        token = _active.set((self, job, lease, check))
        try:
            yield
        finally:
            cancelled.set()
            _active.reset(token)


@contextlib.contextmanager
def acquire(lock, deadline, kind):
    bound = _active.get()
    if bound is None:
        if not lock.acquire(timeout=min(1, _remaining(deadline))):
            raise TimeoutError("OCR slot busy")
        try:
            yield
        finally:
            lock.release()
        return
    pool, job, lease, check = bound
    deadline = min(deadline, lease.deadline_at)
    start = time.monotonic()
    row = {
        "kind": kind,
        "combo": [ep.episode_index for ep in job.bundle.episodes],
        "status": "ocr_unavailable",
    }
    try:
        proc, seq = pool.free.get(timeout=min(1, _remaining(deadline)))
    except queue.Empty as exc:
        pool.record(**row, queue=time.monotonic() - start)
        raise TimeoutError("OCR slot busy") from exc
    row["queue"] = time.monotonic() - start
    state = {"used": False, "complete": False}
    try:
        check()
        # An expired transition must not return a retired process to the queue.
        state["used"] = True
        proc, seq = pool.for_kind(proc, seq, kind, deadline, row)
        state["used"] = False
        token = _scan.set((proc, seq, deadline, state, row))
        try:
            check()
            yield
        finally:
            _scan.reset(token)
    finally:
        if state["used"] and not state["complete"]:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        elif not pool.closed:
            pool.free.put((proc, seq + int(state["used"])))
        if state["used"]:
            pool.record(**row, total=time.monotonic() - start)


def resident():
    return _scan.get() is not None


def scan(tasks):
    proc, seq, deadline, state, row = _scan.get()
    pool, job, lease, check = _active.get()
    if state["used"]:
        raise RuntimeError("Only one scan per slot")
    state["used"] = True
    kind = row["kind"]
    sources = {
        str(ep.asset.path.resolve()): (ep.episode_id, ep.asset.sha256) for ep in job.bundle.episodes
    }
    paths = [path for path, _ in tasks] if kind == "scene" else [tasks[0]]
    if any(p not in sources for p in paths):
        raise RuntimeError("Source outside leased combination")
    inputs = [sources[p] for p in paths]
    # Reconstruct the scan for an independent cold run without exposing any
    # machine paths, recognized lines, or live leases in the trace.
    row["sources"] = inputs
    row["targets"] = [entries for _, entries in tasks] if kind == "scene" else tasks[1:]
    req = {
        "batch": pool.batch,
        "job": lease.job_id,
        "epoch": lease.epoch,
        "combo": row["combo"],
        "seq": seq,
        "inputs": inputs,
        "tasks": tasks,
        "kind": kind,
        "weights": pool.weights,
        "crop": "native-lower-half",
        "end": deadline.timestamp(),
    }
    req["id"] = request_id(req)
    row.update(id=req["id"], pid=proc.pid, seq=seq)
    if pool.masks:
        row["mask"] = pool.affinity[proc.pid]
    check()
    _remaining(deadline)
    future = pool.executor.submit(_read, proc, req)
    while not future.done():
        wait([future], timeout=min(0.2, _remaining(deadline)))
        check()
    try:
        reply = future.result()
        rows = verify(reply, req)
    except (OSError, TypeError, KeyError, ValueError, IndexError) as exc:
        raise RuntimeError("Invalid OCR reply") from exc
    check()
    _remaining(deadline)
    row.update(
        status="text" if any(r[-1] for r in rows) else "empty",
        frames=len(rows),
        evidence=request_id({"rows": rows}),
        scan=reply["seconds"],
    )
    state["complete"] = True
    return rows


if __name__ == "__main__":
    _child()
