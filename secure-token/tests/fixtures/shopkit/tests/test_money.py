import unittest

from shop.money import CurrencyMismatch, Money, total


class MoneyTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(Money.parse("12.34"), Money(1234))
        self.assertEqual(Money.parse("-0.5"), Money(-50))
        self.assertEqual(Money.parse("7", "JPY"), Money(7, "JPY"))
        self.assertEqual(Money.parse("1.234", "KWD"), Money(1234, "KWD"))
        with self.assertRaises(ValueError):
            Money.parse("1.234")

    def test_arithmetic_and_currency(self):
        self.assertEqual(Money(100) + Money(250), Money(350))
        self.assertEqual(Money(100) - Money(250), Money(-150))
        self.assertEqual(Money(199).times(3), Money(597))
        with self.assertRaises(CurrencyMismatch):
            Money(1) + Money(1, "EUR")

    def test_percent_rounds_half_up(self):
        self.assertEqual(Money(1000).percent(7.25), Money(73))   # 72.5 -> 73
        self.assertEqual(Money(999).percent(10), Money(100))     # 99.9 -> 100
        self.assertEqual(Money(-1000).percent(7.25), Money(-73))

    def test_allocate_is_exact(self):
        parts = Money(100).allocate(3)
        self.assertEqual(parts, [Money(34), Money(33), Money(33)])
        self.assertEqual(sum(p.minor for p in Money(1001).allocate(7)), 1001)
        with self.assertRaises(ValueError):
            Money(1).allocate(0)

    def test_format(self):
        self.assertEqual(Money(123456).format(), "1,234.56 USD")
        self.assertEqual(Money(-5).format(), "-0.05 USD")
        self.assertEqual(Money(1500, "JPY").format(), "1,500 JPY")

    def test_total(self):
        self.assertEqual(total([Money(1), Money(2), Money(3)]), Money(6))
        self.assertEqual(total([]), Money(0))
