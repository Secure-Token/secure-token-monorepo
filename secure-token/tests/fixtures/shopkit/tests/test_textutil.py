import unittest

from shop.textutil import render_product_card, slugify, truncate


class TextTests(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(slugify("Café Crème 2L!"), "cafe-creme-2l")
        self.assertEqual(slugify("  --Hello,   World--  "), "hello-world")

    def test_truncate(self):
        self.assertEqual(truncate("short", 10), "short")
        self.assertEqual(truncate("the quick brown fox", 12), "the quick…")
        self.assertLessEqual(len(truncate("abcdefghijklmnop", 8)), 8)

    def test_card_escapes(self):
        card = render_product_card("<script>x</script>", "1.00 USD", ['a"b', "<i>"])
        self.assertNotIn("<script>", card)
        self.assertIn("&lt;script&gt;", card)
        self.assertIn("&lt;i&gt;", card)
        self.assertIn("a&quot;b", card)
