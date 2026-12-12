import unittest

from shop.orders import InvalidTransition, Order


class OrderTests(unittest.TestCase):
    def test_happy_path(self):
        order = Order("o1")
        order.add_line("A", 2)
        order.add_line("A", 1)
        order.add_line("B", 1)
        self.assertEqual(order.lines, [("A", 3), ("B", 1)])
        for state in ("PLACED", "PAID", "SHIPPED", "DELIVERED"):
            order.move(state)
        self.assertEqual(order.item_count(), 4)
        self.assertTrue(order.is_open)
        self.assertEqual(order.history[0], ("DRAFT", "PLACED"))

    def test_refused_transitions(self):
        order = Order("o2")
        with self.assertRaises(InvalidTransition):
            order.move("PLACED")  # empty
        order.add_line("A", 1)
        order.move("PLACED")
        with self.assertRaises(InvalidTransition):
            order.move("SHIPPED")  # must be paid first
        with self.assertRaises(InvalidTransition):
            order.add_line("B", 1)

    def test_terminal_states(self):
        order = Order("o3")
        order.move("CANCELLED")
        self.assertFalse(order.is_open)
        with self.assertRaises(InvalidTransition):
            order.move("PLACED")

    def test_refund_after_return(self):
        order = Order("o4", lines=[("A", 1)])
        for state in ("PLACED", "PAID", "SHIPPED", "RETURNED", "REFUNDED"):
            order.move(state)
        self.assertFalse(order.is_open)
