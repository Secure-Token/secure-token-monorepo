import unittest

from shop.cache import TTLCache


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class CacheTests(unittest.TestCase):
    def test_lru_eviction(self):
        cache = TTLCache(2, 100, Clock())
        cache.put("a", 1)
        cache.put("b", 2)
        cache.get("a")
        cache.put("c", 3)
        self.assertEqual(cache.get("b"), None)
        self.assertEqual(cache.get("a"), 1)

    def test_ttl(self):
        clock = Clock()
        cache = TTLCache(5, 10, clock)
        cache.put("a", 1)
        clock.now = 9.9
        self.assertEqual(cache.get("a"), 1)
        clock.now = 10
        self.assertEqual(cache.get("a", "gone"), "gone")
        self.assertEqual(len(cache), 0)
