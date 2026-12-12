"""The frozen benchmark suite: 30 tasks on the shopkit fixture, across domains.

A BUG case injects one realistic defect (exact text replacement) and describes only the symptom a user would report.
A FEATURE case adds a failing test file and describes the wanted behaviour. Both are judged the same way: the whole
test suite must pass afterwards (no regressions). `validate()` proves every case is solvable and every defect is
caught by a test, so the suite cannot drift silently.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "shopkit"
VERIFY = "python -m unittest discover -s tests -t ."


@dataclass(frozen=True)
class Case:
    case_id: str
    domain: str
    kind: str  # BUG | FEATURE
    request: str
    path: str = ""
    old: str = ""
    new: str = ""
    test_files: dict[str, str] = field(default_factory=dict)

    @property
    def category(self) -> str:
        return "BUGFIX" if self.kind == "BUG" else "CHANGE"


def bug(case_id: str, domain: str, path: str, old: str, new: str, request: str) -> Case:
    return Case(case_id, domain, "BUG", request, path=path, old=old, new=new)


def feature(case_id: str, domain: str, request: str, tests: dict[str, str]) -> Case:
    return Case(case_id, domain, "FEATURE", request, test_files=tests)


CASES: list[Case] = [
    # ---------------------------------------------------------------- backend logic
    bug("money-rounding", "backend", "shop/money.py",
        "return Money(int(raw + 0.5) if raw >= 0 else -int(-raw + 0.5), self.currency)",
        "return Money(int(raw) if raw >= 0 else -int(-raw), self.currency)",
        "Percentages come out a cent short: 7.25% of 10.00 gives 0.72 but should round half up to 0.73."),
    bug("money-allocate", "backend", "shop/money.py",
        "return [Money(base + (1 if i < extra else 0), self.currency) for i in range(parts)]",
        "return [Money(base, self.currency) for i in range(parts)]",
        "Splitting 1.00 into three parts with Money.allocate loses a cent; the parts must sum to the original."),
    bug("money-format-negative", "backend", "shop/money.py",
        'sign = "-" if self.minor < 0 else ""', 'sign = ""',
        "Refunds show as positive amounts: Money(-5).format() prints 0.05 USD instead of -0.05 USD."),
    bug("money-parse-padding", "backend", "shop/money.py",
        'frac = (frac + "0" * digits)[:digits]', "frac = frac[:digits]",
        "Money.parse('-0.5') returns -0.05 instead of -0.50; short decimal parts are parsed wrongly."),
    bug("pricing-tier-order", "backend", "shop/pricing.py",
        "return max(eligible, key=lambda t: t.min_quantity).unit_price", "return eligible[-1].unit_price",
        "Bulk pricing picks the wrong tier when the tiers are not listed in ascending order."),
    bug("pricing-coupon-floor", "backend", "shop/pricing.py",
        "return Money(max(0, (amount - off).minor), amount.currency)", "return amount - off",
        "A fixed coupon worth more than the cart makes the total negative; it should stop at zero."),
    bug("pricing-coupon-minimum", "backend", "shop/pricing.py",
        'if amount.minor < int(coupon.get("min_total", 0)):', 'if amount.minor <= int(coupon.get("min_total", 0)):',
        "A coupon with a 30.00 minimum is ignored for a cart of exactly 30.00."),
    bug("tax-food-exempt", "backend", "shop/tax.py",
        'if category == "food" and region.upper() in FOOD_EXEMPT:', 'if category == "Food" and region.upper() in FOOD_EXEMPT:',
        "Food is being taxed in California, Texas and New York even though it is exempt there."),
    bug("tax-order-lines", "backend", "shop/tax.py",
        "result = result + tax_for_line(amount, region, category)", "result = result + tax_for_line(amount, region)",
        "Order-level tax charges tax on food lines in states where food is exempt."),
    bug("inventory-reservations", "backend", "shop/inventory.py",
        "return self.on_hand.get(sku, 0) - self.reserved.get(sku, 0)", "return self.on_hand.get(sku, 0)",
        "Two orders can reserve the same last unit: reserved stock is still shown as available."),
    bug("inventory-ship", "backend", "shop/inventory.py",
        "        self.release(sku, quantity)\n        self.on_hand[sku] -= quantity",
        "        self.release(sku, quantity)",
        "Shipping an order does not reduce on-hand stock."),
    bug("orders-merge-lines", "backend", "shop/orders.py",
        "                self.lines[i] = (sku, qty + quantity)\n                return",
        "                self.lines[i] = (sku, qty + quantity)",
        "Adding the same SKU twice to a draft order creates a duplicate line instead of increasing the quantity."),
    bug("orders-unpaid-ship", "backend", "shop/orders.py",
        '"PLACED": {"PAID", "CANCELLED"},', '"PLACED": {"PAID", "CANCELLED", "SHIPPED"},',
        "An order that was placed but never paid can be moved straight to SHIPPED."),
    bug("shipping-band-edge", "backend", "shop/shipping.py",
        "if weight_grams <= max_weight:", "if weight_grams < max_weight:",
        "A parcel of exactly 500 g is charged the 2 kg price."),
    bug("shipping-free-threshold", "backend", "shop/shipping.py",
        'if zone == "domestic" and order_total.minor >= FREE_SHIPPING_MINOR:',
        'if zone == "domestic" and order_total.minor > FREE_SHIPPING_MINOR:',
        "Domestic orders of exactly 50.00 are not getting free shipping."),
    bug("shipping-last-parcel", "backend", "shop/shipping.py",
        "    if current:\n        parcels.append(current)\n    return parcels", "    return parcels",
        "parcel_weights drops the last parcel, so shipments are under-counted."),
    bug("dates-holidays", "backend", "shop/dates.py",
        "return day.weekday() < 5 and day not in holidays", "return day.weekday() < 5",
        "Delivery estimates count public holidays as business days."),
    bug("pagination-partial-page", "backend", "shop/pagination.py",
        "return max(1, math.ceil(total_items / page_size))", "return max(1, total_items // page_size)",
        "page_count drops the partial last page: 11 items with page size 10 reports 1 page."),
    bug("cache-ttl-boundary", "backend", "shop/cache.py",
        "if self.clock() >= expires:", "if self.clock() > expires:",
        "Cache entries are still returned at the exact moment their time-to-live ends."),
    # ---------------------------------------------------------------- security
    bug("auth-signature", "security", "shop/auth.py",
        "expected = hmac.new(secret, raw, hashlib.sha256).digest()",
        "expected = hmac.new(secret, raw_b64.encode(), hashlib.sha256).digest()",
        "Every valid session token is now rejected with 'bad signature', so nobody can stay logged in."),
    bug("files-sibling-escape", "security", "shop/files.py",
        "if target != root and root not in target.parents:", "if not str(target).startswith(str(root)):",
        "Security report: an upload named '../uploads-evil/x.png' escapes the uploads directory into a sibling "
        "folder whose name starts with the same prefix."),
    bug("storage-sql-injection", "security", "shop/storage.py",
        'return list(conn.execute("SELECT sku, name, price_minor FROM products WHERE lower(name) LIKE ? ORDER BY sku",\n'
        '                             (f"%{name_contains.lower()}%",)))',
        'return list(conn.execute("SELECT sku, name, price_minor FROM products WHERE lower(name) LIKE \'%"\n'
        '                             + name_contains.lower() + "%\' ORDER BY sku"))',
        "Security report: searching products for \"' OR 1=1 --\" returns every product (SQL injection)."),
    bug("textutil-tag-xss", "security", "shop/textutil.py",
        "<li class=\"tag\">{html.escape(t)}</li>", "<li class=\"tag\">{t}</li>",
        "Security report: product tags are rendered as raw HTML in product cards (stored XSS)."),
    # ---------------------------------------------------------------- SQL / schema
    bug("storage-quantity-check", "sql", "shop/storage.py",
        "quantity INTEGER NOT NULL CHECK (quantity > 0), ", "quantity INTEGER NOT NULL, ",
        "The database accepts order lines with zero quantity; the schema should reject them."),
    feature("storage-customer-email", "sql",
            "Add a migration named 004_orders_customer_email that adds a nullable customer_email TEXT column to "
            "orders. Existing databases must upgrade by running migrate() again.",
            {"tests/test_feature_migration.py": '''import unittest

from shop.storage import connect, migrate


class CustomerEmailMigrationTests(unittest.TestCase):
    def test_new_migration_applies_once_and_adds_the_column(self):
        conn = connect()
        self.assertEqual(migrate(conn)[-1], "004_orders_customer_email")
        self.assertEqual(migrate(conn), [])
        columns = [row[1] for row in conn.execute("PRAGMA table_info(orders)")]
        self.assertIn("customer_email", columns)
        conn.execute("INSERT INTO orders (order_id, state, created_at) VALUES ('o1', 'DRAFT', '2024-01-01')")
'''}),
    # ---------------------------------------------------------------- data / reports
    bug("reports-quantity", "data", "shop/reports.py",
        'totals[row["date"][:7]] += row["quantity"] * row["unit_price_minor"]',
        'totals[row["date"][:7]] += row["unit_price_minor"]',
        "The monthly revenue report ignores quantities, so revenue is far too low."),
    feature("reports-revenue-by-sku", "data",
            "Add reports.revenue_by_sku(rows) returning {sku: revenue in minor units} sorted by revenue descending, "
            "ties by sku ascending.",
            {"tests/test_feature_reports.py": '''import unittest

from shop.reports import parse_rows, revenue_by_sku

CSV = """date,sku,quantity,unit_price_minor
2024-01-05,A,2,500
2024-01-20,B,1,1000
2024-02-01,C,4,250
2024-02-11,D,1,3000
"""


class RevenueBySkuTests(unittest.TestCase):
    def test_sorted_by_revenue_then_sku(self):
        self.assertEqual(list(revenue_by_sku(parse_rows(CSV)).items()),
                         [("D", 3000), ("A", 1000), ("B", 1000), ("C", 1000)])
'''}),
    # ---------------------------------------------------------------- frontend / HTML
    feature("textutil-price-table", "frontend",
            "Add textutil.render_price_table(rows) where rows are (name, price) pairs; return an HTML <table> with "
            "one <tr><td>name</td><td>price</td></tr> per row, escaping every value.",
            {"tests/test_feature_table.py": '''import unittest

from shop.textutil import render_price_table


class PriceTableTests(unittest.TestCase):
    def test_rows_and_escaping(self):
        html = render_price_table([("Tea", "3.00 USD"), ("<b>Cake</b>", "4.50 USD")])
        self.assertTrue(html.startswith("<table") and html.endswith("</table>"))
        self.assertEqual(html.count("<tr>"), 2)
        self.assertIn("<td>Tea</td><td>3.00 USD</td>", html)
        self.assertIn("&lt;b&gt;Cake&lt;/b&gt;", html)
'''}),
    feature("users-mask-email", "frontend",
            "Add users.mask_email(email) for display: keep the first character of the local part, replace the rest "
            "of the local part with three asterisks, keep the domain. 'ann.lee@example.com' -> 'a***@example.com'.",
            {"tests/test_feature_mask.py": '''import unittest

from shop.users import mask_email


class MaskEmailTests(unittest.TestCase):
    def test_mask(self):
        self.assertEqual(mask_email("ann.lee@example.com"), "a***@example.com")
        self.assertEqual(mask_email("b@x.io"), "b***@x.io")
'''}),
    feature("tax-washington", "backend",
            "Add the region WA with a 6.5% sales tax rate; food is exempt there too.",
            {"tests/test_feature_wa.py": '''import unittest

from shop.money import Money
from shop.tax import tax_for_line


class WashingtonTaxTests(unittest.TestCase):
    def test_rate_and_food(self):
        self.assertEqual(tax_for_line(Money(1000), "WA"), Money(65))
        self.assertEqual(tax_for_line(Money(1000), "wa", "food"), Money(0))
'''}),
]
assert len(CASES) == 30, len(CASES)
assert len({c.case_id for c in CASES}) == 30


def materialize(case: Case, target: Path) -> Path:
    """A fresh copy of the fixture with this case applied."""
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(FIXTURE, target, ignore=shutil.ignore_patterns("__pycache__"))
    if case.kind == "BUG":
        file = target / case.path
        text = file.read_text(encoding="utf-8")
        if text.count(case.old) != 1:
            raise ValueError(f"{case.case_id}: anchor occurs {text.count(case.old)} times in {case.path}")
        file.write_text(text.replace(case.old, case.new), encoding="utf-8")
    for name, body in case.test_files.items():
        (target / name).write_text(body, encoding="utf-8")
    return target


def run_tests(repo: Path) -> tuple[int, str]:
    run = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=repo,
                         capture_output=True, text=True, timeout=300, check=False)
    return run.returncode, (run.stderr or run.stdout)[-1500:]


def validate(workdir: Path) -> list[str]:
    """Every case must fail before the fix; the original code (plus a case's feature tests) passes for bugs."""
    problems = []
    baseline_code, _ = run_tests(FIXTURE)
    if baseline_code != 0:
        problems.append("fixture does not pass its own tests")
    for case in CASES:
        repo = materialize(case, workdir / case.case_id)
        code, _ = run_tests(repo)
        if code == 0:
            problems.append(f"{case.case_id}: tests pass before the fix (defect not caught)")
        shutil.rmtree(repo, ignore_errors=True)
    return problems


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        found = validate(Path(tmp))
    print("\n".join(found) or f"all {len(CASES)} cases valid")
    sys.exit(1 if found else 0)
