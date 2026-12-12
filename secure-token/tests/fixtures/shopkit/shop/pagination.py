"""Pagination for listings."""
from __future__ import annotations

import math


def page_count(total_items: int, page_size: int) -> int:
    if page_size <= 0:
        raise ValueError("page_size must be positive")
    return max(1, math.ceil(total_items / page_size))


def page(items: list, number: int, page_size: int) -> list:
    """1-based page `number`; an out-of-range page is empty."""
    if number < 1:
        raise ValueError("pages start at 1")
    start = (number - 1) * page_size
    return items[start:start + page_size]


def page_links(current: int, total_pages: int, window: int = 2) -> list[int | None]:
    """Page numbers around `current`, always with the first and last; None marks a gap."""
    pages = sorted({1, total_pages, *range(max(1, current - window), min(total_pages, current + window) + 1)})
    links: list[int | None] = []
    for number in pages:
        if links and links[-1] is not None and number - links[-1] > 1:
            links.append(None)
        links.append(number)
    return links
