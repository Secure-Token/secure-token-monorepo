"""Order lifecycle. Transitions not listed here are refused."""
from __future__ import annotations

from dataclasses import dataclass, field

TRANSITIONS = {
    "DRAFT": {"PLACED", "CANCELLED"},
    "PLACED": {"PAID", "CANCELLED"},
    "PAID": {"SHIPPED", "REFUNDED"},
    "SHIPPED": {"DELIVERED", "RETURNED"},
    "DELIVERED": {"RETURNED"},
    "RETURNED": {"REFUNDED"},
    "CANCELLED": set(),
    "REFUNDED": set(),
}
TERMINAL = {state for state, nexts in TRANSITIONS.items() if not nexts}


class InvalidTransition(Exception):
    pass


@dataclass
class Order:
    order_id: str
    lines: list[tuple[str, int]] = field(default_factory=list)  # (sku, quantity)
    state: str = "DRAFT"
    history: list[tuple[str, str]] = field(default_factory=list)

    def add_line(self, sku: str, quantity: int) -> None:
        if self.state != "DRAFT":
            raise InvalidTransition("lines can only change while the order is a draft")
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        for i, (existing, qty) in enumerate(self.lines):
            if existing == sku:
                self.lines[i] = (sku, qty + quantity)
                return
        self.lines.append((sku, quantity))

    def move(self, new_state: str) -> None:
        if new_state not in TRANSITIONS.get(self.state, set()):
            raise InvalidTransition(f"{self.state} -> {new_state}")
        if new_state == "PLACED" and not self.lines:
            raise InvalidTransition("cannot place an empty order")
        self.history.append((self.state, new_state))
        self.state = new_state

    @property
    def is_open(self) -> bool:
        return self.state not in TERMINAL

    def item_count(self) -> int:
        return sum(quantity for _, quantity in self.lines)
