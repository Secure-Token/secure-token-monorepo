"""Stock levels with reservations. Reserved stock is not available to other orders."""
from __future__ import annotations

from dataclasses import dataclass, field


class OutOfStock(Exception):
    pass


@dataclass
class Inventory:
    on_hand: dict[str, int] = field(default_factory=dict)
    reserved: dict[str, int] = field(default_factory=dict)

    def receive(self, sku: str, quantity: int) -> None:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        self.on_hand[sku] = self.on_hand.get(sku, 0) + quantity

    def available(self, sku: str) -> int:
        return self.on_hand.get(sku, 0) - self.reserved.get(sku, 0)

    def reserve(self, sku: str, quantity: int) -> None:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.available(sku) < quantity:
            raise OutOfStock(f"{sku}: wanted {quantity}, available {self.available(sku)}")
        self.reserved[sku] = self.reserved.get(sku, 0) + quantity

    def release(self, sku: str, quantity: int) -> None:
        held = self.reserved.get(sku, 0)
        if quantity > held:
            raise ValueError("cannot release more than is reserved")
        self.reserved[sku] = held - quantity

    def ship(self, sku: str, quantity: int) -> None:
        """Shipping consumes a reservation and the stock it held."""
        self.release(sku, quantity)
        self.on_hand[sku] -= quantity

    def low_stock(self, threshold: int) -> list[str]:
        """SKUs whose available quantity is at or below the threshold, sorted."""
        return sorted(sku for sku in self.on_hand if self.available(sku) <= threshold)
