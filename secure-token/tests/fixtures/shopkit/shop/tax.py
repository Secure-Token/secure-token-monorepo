"""Sales tax by region. Rates are percentages; some regions exempt food."""
from __future__ import annotations

from .money import Money

RATES = {"CA": 7.25, "NY": 4.0, "TX": 6.25, "OR": 0.0, "DE": 19.0, "FR": 20.0}
FOOD_EXEMPT = {"CA", "TX", "NY"}


class UnknownRegion(KeyError):
    pass


def rate_for(region: str) -> float:
    try:
        return RATES[region.upper()]
    except KeyError as error:
        raise UnknownRegion(region) from error


def tax_for_line(amount: Money, region: str, category: str = "general") -> Money:
    if category == "food" and region.upper() in FOOD_EXEMPT:
        return Money(0, amount.currency)
    return amount.percent(rate_for(region))


def tax_for_order(lines: list[tuple[Money, str]], region: str) -> Money:
    """Tax is computed per line and summed (never on the rounded order total)."""
    currency = lines[0][0].currency if lines else "USD"
    result = Money(0, currency)
    for amount, category in lines:
        result = result + tax_for_line(amount, region, category)
    return result


def gross_from_net(net: Money, region: str) -> Money:
    return net + net.percent(rate_for(region))
