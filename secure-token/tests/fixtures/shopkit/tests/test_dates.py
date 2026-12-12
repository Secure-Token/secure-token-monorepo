import unittest
from datetime import date

from shop.dates import add_business_days, business_days_between, is_business_day


class DateTests(unittest.TestCase):
    def test_weekends_and_holidays(self):
        self.assertFalse(is_business_day(date(2024, 6, 1)))  # Saturday
        friday = date(2024, 5, 31)
        self.assertEqual(add_business_days(friday, 1), date(2024, 6, 3))
        self.assertEqual(add_business_days(friday, 1, {date(2024, 6, 3)}), date(2024, 6, 4))
        self.assertEqual(add_business_days(friday, 0), friday)

    def test_between(self):
        self.assertEqual(business_days_between(date(2024, 5, 31), date(2024, 6, 7)), 5)
        self.assertEqual(business_days_between(date(2024, 6, 7), date(2024, 5, 31)), -5)
