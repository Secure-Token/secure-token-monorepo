import unittest

from shop.money import Money
from shop.shipping import TooHeavy, parcel_weights, rate, shipping_cost


class ShippingTests(unittest.TestCase):
    def test_band_edges_are_inclusive(self):
        self.assertEqual(rate("domestic", 500), Money(499))
        self.assertEqual(rate("domestic", 501), Money(899))
        self.assertEqual(rate("international", 10000), Money(5999))
        with self.assertRaises(TooHeavy):
            rate("domestic", 10001)

    def test_free_domestic_over_threshold(self):
        self.assertEqual(shipping_cost("domestic", 800, Money(5000)), Money(0))
        self.assertEqual(shipping_cost("domestic", 800, Money(4999)), Money(899))
        self.assertEqual(shipping_cost("international", 800, Money(9000)), Money(2999))

    def test_parcels(self):
        self.assertEqual(parcel_weights([4000, 4000, 4000]), [8000, 4000])
        self.assertEqual(parcel_weights([10000, 1]), [10000, 1])
        self.assertEqual(parcel_weights([]), [])
        with self.assertRaises(TooHeavy):
            parcel_weights([10001])
