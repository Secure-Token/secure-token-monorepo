import sqlite3
import unittest

from shop.storage import add_product, connect, find_products, migrate


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.conn = connect()

    def test_migrations_are_idempotent_and_ordered(self):
        self.assertEqual(migrate(self.conn), ["001_products", "002_orders", "003_order_lines"])
        self.assertEqual(migrate(self.conn), [])

    def test_constraints(self):
        migrate(self.conn)
        add_product(self.conn, "A", "Apple", 100)
        self.conn.execute("INSERT INTO orders VALUES ('o1', 'DRAFT', '2024-01-01')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO order_lines VALUES ('o1', 'A', 0)")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO order_lines VALUES ('o1', 'ZZZ', 1)")

    def test_search_is_parameterized(self):
        migrate(self.conn)
        add_product(self.conn, "A", "Green Apple", 100)
        add_product(self.conn, "B", "Banana", 50)
        self.assertEqual(find_products(self.conn, "APPLE"), [("A", "Green Apple", 100)])
        self.assertEqual(find_products(self.conn, "' OR 1=1 --"), [])
