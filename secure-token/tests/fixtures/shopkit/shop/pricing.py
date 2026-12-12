"""Discounts and tiered pricing."""
from __future__ import annotations

from dataclasses import dataclass

from .money import Money


@dataclass(frozen=True)
class Tier:
    min_quantity: int
    unit_price: Money


def tiered_unit_price(tiers: list[Tier], quantity: int) -> Money:
    """The price of the highest tier whose min_quantity <= quantity. Tiers may be given in any order."""
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    eligible = [t for t in tiers if t.min_quantity <= quantity]
    if not eligible:
        raise ValueError("no tier covers this quantity")
    return max(eligible, key=lambda t: t.min_quantity).unit_price


def apply_percent_discount(amount: Money, percent: float) -> Money:
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return amount - amount.percent(percent)


def apply_coupon(amount: Money, coupon: dict) -> Money:
    """coupon: {"kind": "PERCENT"|"FIXED", "value": number, "min_total": minor units (optional)}.
    A coupon never makes the total negative and is ignored below its minimum."""
    if amount.minor < int(coupon.get("min_total", 0)):
        return amount
    if coupon["kind"] == "PERCENT":
        return apply_percent_discount(amount, float(coupon["value"]))
    if coupon["kind"] == "FIXED":
        off = Money(int(coupon["value"]), amount.currency)
        return Money(max(0, (amount - off).minor), amount.currency)
    raise ValueError(f"unknown coupon kind {coupon['kind']}")


def bundle_price(items: list[Money], bundle_percent: float, min_items: int = 3) -> Money:
    """Sum of items; a bundle discount applies when at least `min_items` are bought."""
    subtotal = Money(0, items[0].currency if items else "USD")
    for item in items:
        subtotal = subtotal + item
    if len(items) >= min_items:
        return apply_percent_discount(subtotal, bundle_percent)
    return subtotal
