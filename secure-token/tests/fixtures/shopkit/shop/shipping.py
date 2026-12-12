"""Shipping rates by zone and weight band."""
from __future__ import annotations

from .money import Money

# zone -> list of (max_weight_grams inclusive, price in cents), ascending
RATE_TABLE = {
    "domestic": [(500, 499), (2000, 899), (10000, 1599)],
    "international": [(500, 1499), (2000, 2999), (10000, 5999)],
}
FREE_SHIPPING_MINOR = 5000  # orders of 50.00 or more ship free (domestic only)


class TooHeavy(ValueError):
    pass


def rate(zone: str, weight_grams: int) -> Money:
    if weight_grams <= 0:
        raise ValueError("weight must be positive")
    for max_weight, cents in RATE_TABLE[zone]:
        if weight_grams <= max_weight:
            return Money(cents)
    raise TooHeavy(f"{weight_grams} g exceeds the {zone} table")


def shipping_cost(zone: str, weight_grams: int, order_total: Money) -> Money:
    if zone == "domestic" and order_total.minor >= FREE_SHIPPING_MINOR:
        return Money(0, order_total.currency)
    return rate(zone, weight_grams)


def parcel_weights(item_weights: list[int], max_parcel: int = 10000) -> list[int]:
    """Greedy packing in the given order: start a new parcel when the next item would exceed max_parcel."""
    parcels: list[int] = []
    current = 0
    for weight in item_weights:
        if weight > max_parcel:
            raise TooHeavy(f"item of {weight} g exceeds a parcel")
        if current + weight > max_parcel:
            parcels.append(current)
            current = 0
        current += weight
    if current:
        parcels.append(current)
    return parcels
