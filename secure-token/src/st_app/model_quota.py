"""Free-tier quota awareness: skip a model before it is rate limited, and step aside after it is.

- ``admit(model_key)`` counts one request against the model's roster RPM / RPD and says whether it is allowed.
- ``cool_down(model_key, seconds)`` after a 429: the model is skipped until the time passes (honours Retry-After).
- ``out_of_credit(db, provider)`` after a 402: every model of that provider is marked UNAVAILABLE in the registry
  and stays off until an operator sets it back to AVAILABLE (a 402 does not fix itself).

Counters live in this process (each API or worker process keeps its own). That is deliberately simple: the cost of
a miss is one 429, which the gateway already handles by moving to the next model for the same task class.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable

from sqlalchemy import update
from sqlalchemy.orm import Session

from . import model_roster
from .telemetry_models import ModelRegistry

DEFAULT_COOLDOWN_SECONDS = 60.0
MAX_COOLDOWN_SECONDS = 3600.0

_lock = threading.Lock()
_minute: dict[str, deque[float]] = {}
_day: dict[str, deque[float]] = {}
_cooldown_until: dict[str, float] = {}
_clock: Callable[[], float] = time.monotonic


def set_clock(clock: Callable[[], float]) -> None:
    """Tests only: replace the monotonic clock."""
    global _clock
    _clock = clock


def reset() -> None:
    with _lock:
        _minute.clear()
        _day.clear()
        _cooldown_until.clear()


def _trim(window: deque[float], now: float, span: float) -> None:
    while window and window[0] <= now - span:
        window.popleft()


def cooling(model_key: str) -> float:
    """Seconds left on this model's cooldown (0 when it may be used)."""
    with _lock:
        until = _cooldown_until.get(model_key, 0.0)
        return max(0.0, until - _clock())


def available(model_key: str) -> bool:
    """True when the model is not cooling down and has room under its RPM/RPD (does not count a request)."""
    entry = model_roster.by_key(model_key)
    now = _clock()
    with _lock:
        if _cooldown_until.get(model_key, 0.0) > now:
            return False
        if entry is None:
            return True
        minute = _minute.setdefault(model_key, deque())
        day = _day.setdefault(model_key, deque())
        _trim(minute, now, 60.0)
        _trim(day, now, 86_400.0)
        return not ((entry.rpm and len(minute) >= entry.rpm) or (entry.rpd and len(day) >= entry.rpd))


def admit(model_key: str) -> bool:
    """Count one request if the model has room; False means skip it for now."""
    entry = model_roster.by_key(model_key)
    now = _clock()
    with _lock:
        if _cooldown_until.get(model_key, 0.0) > now:
            return False
        if entry is None:
            return True
        minute = _minute.setdefault(model_key, deque())
        day = _day.setdefault(model_key, deque())
        _trim(minute, now, 60.0)
        _trim(day, now, 86_400.0)
        if (entry.rpm and len(minute) >= entry.rpm) or (entry.rpd and len(day) >= entry.rpd):
            return False
        minute.append(now)
        day.append(now)
        return True


def cool_down(model_key: str, seconds: float | None) -> float:
    """Skip this model for ``seconds`` (default 60, capped at an hour). Returns the cooldown applied."""
    span = min(max(seconds if seconds is not None else DEFAULT_COOLDOWN_SECONDS, 1.0), MAX_COOLDOWN_SECONDS)
    with _lock:
        _cooldown_until[model_key] = max(_cooldown_until.get(model_key, 0.0), _clock() + span)
    return span


def out_of_credit(db: Session, provider: str) -> int:
    """Mark every model of ``provider`` UNAVAILABLE (a 402 Payment Required). Returns rows changed."""
    result = db.execute(update(ModelRegistry).where(ModelRegistry.provider == provider,
                                                    ModelRegistry.availability_state != "UNAVAILABLE")
                        .values(availability_state="UNAVAILABLE"))
    return int(getattr(result, "rowcount", 0) or 0)
