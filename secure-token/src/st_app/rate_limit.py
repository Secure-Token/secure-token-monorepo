"""Sliding-window rate limiter shared by every API instance through PostgreSQL.

Each allowed request is one ``rate_limit_hit`` row. A transaction-scoped advisory lock on (bucket, key) makes
the count-then-insert exact under concurrency, across processes and hosts. Keys are stored as SHA-256 hashes.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import text


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__("rate limited")
        self.retry_after = retry_after


class SharedRateLimiter:
    def __init__(self, window_seconds: float = 60.0, engine_factory: Callable | None = None):
        self.window = timedelta(seconds=window_seconds)
        self._engine_factory = engine_factory

    def _engine(self):
        if self._engine_factory is not None:
            return self._engine_factory()
        from .database import engine
        return engine

    @staticmethod
    def _key(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    def check(self, bucket: str, key: str, limit: int) -> None:
        """Record one hit, or raise RateLimited(retry_after_seconds) when the window is full."""
        key_hash = self._key(key)
        now = datetime.now(UTC)
        since = now - self.window
        with self._engine().begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"{bucket}:{key_hash}"})
            conn.execute(text("DELETE FROM rate_limit_hit WHERE bucket = :b AND key_hash = :k AND hit_at < :since"),
                         {"b": bucket, "k": key_hash, "since": since})
            count, oldest = conn.execute(text(
                "SELECT count(*), min(hit_at) FROM rate_limit_hit WHERE bucket = :b AND key_hash = :k"),
                {"b": bucket, "k": key_hash}).one()
            if count >= limit:
                retry = max(1, int((oldest + self.window - now).total_seconds()) + 1)
                raise RateLimited(retry)
            conn.execute(text("INSERT INTO rate_limit_hit (bucket, key_hash, hit_at) VALUES (:b, :k, :now)"),
                         {"b": bucket, "k": key_hash, "now": now})

    def reset(self) -> None:
        with self._engine().begin() as conn:
            conn.execute(text("DELETE FROM rate_limit_hit"))
