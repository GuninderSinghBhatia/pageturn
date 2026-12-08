"""Bounded in-memory caches shared by service requests. Keys include the full reader scope."""
import hashlib
import json
import time
from collections import OrderedDict
from threading import Lock


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).digest()


class RecentResults:
    def __init__(self, capacity, ttl):
        self.capacity = capacity
        self.ttl = ttl
        self.entries = OrderedDict()
        self.lock = Lock()
        self.generation = 0

    def get(self, key):
        with self.lock:
            entry = self.entries.get(key)
            if entry is None:
                return None
            expires, value = entry
            if expires <= time.monotonic():
                del self.entries[key]
                return None
            self.entries.move_to_end(key)
            return value

    def put(self, key, value):
        with self.lock:
            self.entries[key] = (time.monotonic() + self.ttl, value)
            self.entries.move_to_end(key)
            if len(self.entries) > self.capacity:
                self.entries.popitem(last=False)

    def invalidate(self):
        with self.lock:
            self.generation += 1
            self.entries.clear()


decisions = RecentResults(1024, 300)
passages = RecentResults(256, 30)
