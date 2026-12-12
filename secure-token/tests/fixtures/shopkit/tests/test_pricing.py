import unittest

from shop.money import Money
from shop.pricing import Tier, apply_coupon, apply_percent_discount, bundle_price, tiered_unit_price


class PricingTests(unittest.TestCase):
    TIERS = [Tier(10, Money(800)), Tier(1, Money(1000)), Tier(50, Money(650))]

    def test_tiers_any_order(self):
        self.assertEqual(tiered_unit_price(self.TIERS, 1), Money(1000))
        self.assertEqual(tiered_unit_price(self.TIERS, 10), Money(800))
        self.assertEqual(tiered_unit_price(self.TIERS, 49), Money(800))
        self.assertEqual(tiered_unit_price(self.TIERS, 50), Money(650))
        with self.assertRaises(ValueError):
            tiered_unit_price(self.TIERS, 0)

    def test_percent_discount(self):
        self.assertEqual(apply_percent_discount(Money(1000), 15), Money(850))
        self.assertEqual(apply_percent_discount(Money(1000), 0), Money(1000))
        with self.assertRaises(ValueError):
            apply_percent_discount(Money(1000), 120)

    def test_coupons(self):
        self.assertEqual(apply_coupon(Money(5000), {"kind": "PERCENT", "value": 10}), Money(4500))
        self.assertEqual(apply_coupon(Money(500), {"kind": "FIXED", "value": 800}), Money(0))
        self.assertEqual(apply_coupon(Money(2000), {"kind": "FIXED", "value": 500, "min_total": 3000}), Money(2000))
        self.assertEqual(apply_coupon(Money(3000), {"kind": "FIXED", "value": 500, "min_total": 3000}), Money(2500))

    def test_bundle(self):
        self.assertEqual(bundle_price([Money(1000)] * 2, 10), Money(2000))
        self.assertEqual(bundle_price([Money(1000)] * 3, 10), Money(2700))
