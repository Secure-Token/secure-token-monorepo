"""Money as integer minor units (cents). Never floats."""
from __future__ import annotations

from dataclasses import dataclass

CURRENCY_DIGITS = {"USD": 2, "EUR": 2, "JPY": 0, "KWD": 3}


class CurrencyMismatch(ValueError):
    pass


@dataclass(frozen=True, order=True)
class Money:
    minor: int
    currency: str = "USD"

    @classmethod
    def parse(cls, text: str, currency: str = "USD") -> "Money":
        """'12.34' -> Money(1234). Accepts a leading minus and at most the currency's digits."""
        digits = CURRENCY_DIGITS[currency]
        text = text.strip()
        negative = text.startswith("-")
        if negative:
            text = text[1:]
        whole, _, frac = text.partition(".")
        if len(frac) > digits:
            raise ValueError(f"too many decimal places for {currency}")
        frac = (frac + "0" * digits)[:digits]
        value = int(whole or "0") * 10 ** digits + int(frac or "0")
        return cls(-value if negative else value, currency)

    def _check(self, other: "Money") -> None:
        if self.currency != other.currency:
            raise CurrencyMismatch(f"{self.currency} != {other.currency}")

    def __add__(self, other: "Money") -> "Money":
        self._check(other)
        return Money(self.minor + other.minor, self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self._check(other)
        return Money(self.minor - other.minor, self.currency)

    def times(self, quantity: int) -> "Money":
        return Money(self.minor * quantity, self.currency)

    def percent(self, rate_percent: float) -> "Money":
        """Round half up to the nearest minor unit."""
        raw = self.minor * rate_percent / 100
        return Money(int(raw + 0.5) if raw >= 0 else -int(-raw + 0.5), self.currency)

    def allocate(self, parts: int) -> list["Money"]:
        """Split into `parts` amounts that differ by at most one minor unit and sum exactly to self."""
        if parts <= 0:
            raise ValueError("parts must be positive")
        base, extra = divmod(self.minor, parts)
        return [Money(base + (1 if i < extra else 0), self.currency) for i in range(parts)]

    def format(self) -> str:
        digits = CURRENCY_DIGITS[self.currency]
        sign = "-" if self.minor < 0 else ""
        whole, frac = divmod(abs(self.minor), 10 ** digits) if digits else (abs(self.minor), 0)
        body = f"{whole:,}" + (f".{frac:0{digits}d}" if digits else "")
        return f"{sign}{body} {self.currency}"


def total(amounts: list[Money], currency: str = "USD") -> Money:
    result = Money(0, currency)
    for amount in amounts:
        result = result + amount
    return result
