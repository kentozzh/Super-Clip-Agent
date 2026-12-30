"""Batch-scoped, in-memory observations of real demuxer seeks. No inferred anchors."""

from collections import OrderedDict
from hashlib import sha256
from threading import Lock


class BusySeek(TimeoutError):
    pass


class SeekIndex:
    def __init__(self, capacity=8192):
        self.capacity = capacity
        self.entries = OrderedDict()
        self.guard = Lock()
        self.writers = tuple(Lock() for _ in range(64))

    def clear(self):
        # Called after all consumers have drained.
        with self.guard:
            self.entries.clear()

    @staticmethod
    def stamp(key, value):
        return sha256(repr((key, value)).encode("utf8")).digest()

    def resolve(self, key, build, remaining):
        lock = self.writers[hash(key) % len(self.writers)]
        if not lock.acquire(timeout=min(1.0, remaining() / 4)):
            raise BusySeek("Busy source index")
        try:
            with self.guard:
                cached = self.entries.get(key)
                if cached is not None:
                    value, tag = cached
                    if self.stamp(key, value) == tag:
                        self.entries.move_to_end(key)
                        return value, True
                    del self.entries[key]
            value = build()
            remaining()
            entry = value, self.stamp(key, value)
            with self.guard:
                self.entries[key] = entry
                while len(self.entries) > self.capacity:
                    self.entries.popitem(last=False)
            return value, False
        finally:
            lock.release()


positions = SeekIndex()
