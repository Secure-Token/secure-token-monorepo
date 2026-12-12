import unittest

from shop.users import is_valid_email, is_valid_username, normalize_email, password_problems


class UserTests(unittest.TestCase):
    def test_email(self):
        self.assertTrue(is_valid_email("ann.lee+shop@mail.example.co"))
        self.assertFalse(is_valid_email("ann@localhost"))
        self.assertFalse(is_valid_email("@example.com"))
        self.assertEqual(normalize_email("  Ann.Lee@EXAMPLE.Com "), "Ann.Lee@example.com")

    def test_username(self):
        self.assertTrue(is_valid_username("ann_lee2"))
        self.assertFalse(is_valid_username("2ann"))
        self.assertFalse(is_valid_username("an"))
        self.assertFalse(is_valid_username("Ann"))

    def test_password(self):
        self.assertEqual(password_problems("Correct-Horse-9"), [])
        self.assertIn("too short", password_problems("Ab1"))
        self.assertIn("needs a digit", password_problems("CorrectHorseBattery"))
        self.assertIn("needs mixed case", password_problems("correct-horse-99"))
        self.assertIn("too common", password_problems("password"))
