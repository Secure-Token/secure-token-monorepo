"""Business-day arithmetic for delivery estimates."""
from __future__ import annotations

from datetime import date, timedelta


def is_business_day(day: date, holidays: set[date] = frozenset()) -> bool:
    return day.weekday() < 5 and day not in holidays


def add_business_days(start: date, days: int, holidays: set[date] = frozenset()) -> date:
    """The date `days` business days after start (start itself is not counted)."""
    if days < 0:
        raise ValueError("days must be non-negative")
    current = start
    remaining = days
    while remaining:
        current += timedelta(days=1)
        if is_business_day(current, holidays):
            remaining -= 1
    return current


def business_days_between(start: date, end: date, holidays: set[date] = frozenset()) -> int:
    """Business days in (start, end]; negative when end is before start."""
    if end < start:
        return -business_days_between(end, start, holidays)
    count, current = 0, start
    while current < end:
        current += timedelta(days=1)
        if is_business_day(current, holidays):
            count += 1
    return count
