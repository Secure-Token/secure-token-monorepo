import unittest

from shop.pagination import page, page_count, page_links


class PaginationTests(unittest.TestCase):
    def test_page_count(self):
        self.assertEqual(page_count(0, 10), 1)
        self.assertEqual(page_count(10, 10), 1)
        self.assertEqual(page_count(11, 10), 2)

    def test_page(self):
        items = list(range(25))
        self.assertEqual(page(items, 3, 10), [20, 21, 22, 23, 24])
        self.assertEqual(page(items, 4, 10), [])

    def test_links(self):
        self.assertEqual(page_links(5, 10), [1, None, 3, 4, 5, 6, 7, None, 10])
        self.assertEqual(page_links(1, 3), [1, 2, 3])
