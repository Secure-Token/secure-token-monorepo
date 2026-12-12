"""Sales reports from CSV rows: date (YYYY-MM-DD), sku, quantity, unit_price_minor."""
from __future__ import annotations

import csv
import io
from collections import defaultdict


def parse_rows(text: str) -> list[dict]:
    rows = []
    for row in csv.DictReader(io.StringIO(text)):
        rows.append({"date": row["date"], "sku": row["sku"], "quantity": int(row["quantity"]),
                     "unit_price_minor": int(row["unit_price_minor"])})
    return rows


def revenue_by_month(rows: list[dict]) -> dict[str, int]:
    """{'2024-01': minor units, ...} in month order."""
    totals: dict[str, int] = defaultdict(int)
    for row in rows:
        totals[row["date"][:7]] += row["quantity"] * row["unit_price_minor"]
    return dict(sorted(totals.items()))


def top_skus(rows: list[dict], n: int = 3) -> list[tuple[str, int]]:
    """By units sold, ties broken by sku ascending."""
    units: dict[str, int] = defaultdict(int)
    for row in rows:
        units[row["sku"]] += row["quantity"]
    return sorted(units.items(), key=lambda item: (-item[1], item[0]))[:n]


def average_order_value(rows: list[dict]) -> float:
    if not rows:
        return 0.0
    return sum(r["quantity"] * r["unit_price_minor"] for r in rows) / len(rows)
