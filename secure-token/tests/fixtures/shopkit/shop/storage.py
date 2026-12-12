"""SQLite persistence with ordered, idempotent migrations."""
from __future__ import annotations

import sqlite3

MIGRATIONS = [
    ("001_products", "CREATE TABLE products (sku TEXT PRIMARY KEY, name TEXT NOT NULL, price_minor INTEGER NOT NULL)"),
    ("002_orders", "CREATE TABLE orders (order_id TEXT PRIMARY KEY, state TEXT NOT NULL, created_at TEXT NOT NULL)"),
    ("003_order_lines", "CREATE TABLE order_lines (order_id TEXT NOT NULL REFERENCES orders(order_id), "
                        "sku TEXT NOT NULL REFERENCES products(sku), quantity INTEGER NOT NULL CHECK (quantity > 0), "
                        "PRIMARY KEY (order_id, sku))"),
]


def connect(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Apply pending migrations in order; returns the names applied this call."""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)")
    done = {row[0] for row in conn.execute("SELECT name FROM schema_migrations")}
    applied = []
    for name, sql in MIGRATIONS:
        if name in done:
            continue
        conn.execute(sql)
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (name,))
        applied.append(name)
    conn.commit()
    return applied


def add_product(conn: sqlite3.Connection, sku: str, name: str, price_minor: int) -> None:
    conn.execute("INSERT INTO products (sku, name, price_minor) VALUES (?, ?, ?)", (sku, name, price_minor))


def find_products(conn: sqlite3.Connection, name_contains: str) -> list[tuple[str, str, int]]:
    """Case-insensitive substring search; parameters are always bound, never formatted into SQL."""
    return list(conn.execute("SELECT sku, name, price_minor FROM products WHERE lower(name) LIKE ? ORDER BY sku",
                             (f"%{name_contains.lower()}%",)))
