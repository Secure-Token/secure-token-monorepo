import unittest

from shop.inventory import Inventory, OutOfStock


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.inv = Inventory()
        self.inv.receive("A", 10)
        self.inv.receive("B", 2)

    def test_reserve_reduces_available(self):
        self.inv.reserve("A", 4)
        self.assertEqual(self.inv.available("A"), 6)
        with self.assertRaises(OutOfStock):
            self.inv.reserve("A", 7)

    def test_release_and_ship(self):
        self.inv.reserve("A", 4)
        self.inv.release("A", 1)
        self.assertEqual(self.inv.available("A"), 7)
        self.inv.ship("A", 3)
        self.assertEqual(self.inv.on_hand["A"], 7)
        self.assertEqual(self.inv.available("A"), 7)
        with self.assertRaises(ValueError):
            self.inv.release("A", 1)

    def test_low_stock(self):
        self.inv.reserve("A", 8)
        self.assertEqual(self.inv.low_stock(2), ["A", "B"])
        self.assertEqual(self.inv.low_stock(1), [])

    def test_bad_quantities(self):
        with self.assertRaises(ValueError):
            self.inv.receive("A", 0)
        with self.assertRaises(ValueError):
            self.inv.reserve("A", -1)
