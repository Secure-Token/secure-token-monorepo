import unittest

from shop.reports import average_order_value, parse_rows, revenue_by_month, top_skus

CSV = """date,sku,quantity,unit_price_minor
2024-01-05,A,2,500
2024-01-20,B,1,1500
2024-02-01,A,3,500
2024-02-11,C,3,200
2023-12-31,B,1,1500
"""


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.rows = parse_rows(CSV)

    def test_revenue_by_month_sorted(self):
        self.assertEqual(revenue_by_month(self.rows), {"2023-12": 1500, "2024-01": 2500, "2024-02": 2100})
        self.assertEqual(list(revenue_by_month(self.rows)), ["2023-12", "2024-01", "2024-02"])

    def test_top_skus_ties_by_sku(self):
        self.assertEqual(top_skus(self.rows, 2), [("A", 5), ("C", 3)])
        self.assertEqual(top_skus(self.rows), [("A", 5), ("C", 3), ("B", 2)])

    def test_average(self):
        self.assertEqual(average_order_value(self.rows), 6100 / 5)
        self.assertEqual(average_order_value([]), 0.0)
