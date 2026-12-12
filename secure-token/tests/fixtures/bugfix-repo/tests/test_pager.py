import unittest

from src.pager import page_count, page_slice


class PageCountTest(unittest.TestCase):
    def test_exact_multiple(self):
        self.assertEqual(page_count(9, 3), 3)

    def test_partial_last_page_needs_its_own_page(self):
        self.assertEqual(page_count(10, 3), 4)

    def test_empty(self):
        self.assertEqual(page_count(0, 3), 0)

    def test_rejects_non_positive_page_size(self):
        with self.assertRaises(ValueError):
            page_count(5, 0)


class PageSliceTest(unittest.TestCase):
    def test_second_page(self):
        self.assertEqual(page_slice(2, 3), (3, 6))


if __name__ == "__main__":
    unittest.main()
