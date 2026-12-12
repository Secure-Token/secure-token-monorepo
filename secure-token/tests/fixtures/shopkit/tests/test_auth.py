import unittest

from shop.auth import InvalidToken, has_role, sign, verify

SECRET = b"k" * 32


class AuthTests(unittest.TestCase):
    def test_round_trip(self):
        token = sign({"sub": "u1", "roles": ["admin"]}, SECRET, now=1000)
        claims = verify(token, SECRET, now=1001)
        self.assertEqual(claims["sub"], "u1")
        self.assertTrue(has_role(claims, "admin"))
        self.assertFalse(has_role(claims, "owner"))

    def test_tampering_and_wrong_key(self):
        token = sign({"sub": "u1"}, SECRET, now=1000)
        body, mac = token.split(".")
        forged = sign({"sub": "admin"}, SECRET, now=1000).split(".")[0] + "." + mac
        with self.assertRaises(InvalidToken):
            verify(forged, SECRET, now=1001)
        with self.assertRaises(InvalidToken):
            verify(token, b"x" * 32, now=1001)
        with self.assertRaises(InvalidToken):
            verify("garbage", SECRET)

    def test_expiry(self):
        token = sign({"sub": "u1"}, SECRET, ttl_seconds=60, now=1000)
        verify(token, SECRET, now=1059)
        with self.assertRaises(InvalidToken):
            verify(token, SECRET, now=1061)
