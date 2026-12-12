"""A small LRU cache with per-entry time-to-live."""
from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable


class TTLCache:
    def __init__(self, capacity: int, ttl_seconds: float, clock: Callable[[], float] = time.monotonic):
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity, self.ttl, self.clock = capacity, ttl_seconds, clock
        self._data: OrderedDict[str, tuple[float, object]] = OrderedDict()

    def get(self, key: str, default=None):
        item = self._data.get(key)
        if item is None:
            return default
        expires, value = item
        if self.clock() >= expires:
            del self._data[key]
            return default
        self._data.move_to_end(key)
        return value

    def put(self, key: str, value: object) -> None:
        self._data[key] = (self.clock() + self.ttl, value)
        self._data.move_to_end(key)
        while len(self._data) > self.capacity:
            self._data.popitem(last=False)

    def __len__(self) -> int:
        now = self.clock()
        return sum(1 for expires, _ in self._data.values() if now < expires)
