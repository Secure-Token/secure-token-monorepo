import unittest

from shop.money import Money
from shop.tax import UnknownRegion, gross_from_net, rate_for, tax_for_line, tax_for_order


class TaxTests(unittest.TestCase):
    def test_rates(self):
        self.assertEqual(rate_for("ca"), 7.25)
        with self.assertRaises(UnknownRegion):
            rate_for("ZZ")

    def test_food_exemption(self):
        self.assertEqual(tax_for_line(Money(1000), "CA", "food"), Money(0))
        self.assertEqual(tax_for_line(Money(1000), "DE", "food"), Money(190))
        self.assertEqual(tax_for_line(Money(1000), "CA"), Money(73))

    def test_order_tax_is_per_line(self):
        lines = [(Money(333), "general"), (Money(333), "general"), (Money(500), "food")]
        self.assertEqual(tax_for_order(lines, "TX"), Money(42))  # 20.81->21 twice, food exempt

    def test_gross(self):
        self.assertEqual(gross_from_net(Money(10000), "FR"), Money(12000))
