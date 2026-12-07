"""Shop cart caps, short-stock flag, saved addresses, pincode lookup."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import shop_cart, shop_pincode
from app.services.shop_settings import ShopError
from tests.shop_fixture import SETTINGS, T1, add_item, add_variant, make_db


class ShopCartTests(unittest.TestCase):
    def setUp(self):
        self.db = make_db()

    def qty(self, lines):
        return lines[0]["qty"] if lines else None

    def test_qty_capped_at_10_untracked(self):
        add_item(self.db, "a", stock=None)
        self.assertEqual(self.qty(shop_cart.set_line(self.db, T1, "L1", "a", None, 99)), 10)

    def test_qty_capped_at_stock(self):
        add_item(self.db, "a", stock=3)
        self.assertEqual(self.qty(shop_cart.set_line(self.db, T1, "L1", "a", None, 8)), 3)

    def test_zero_removes_line(self):
        add_item(self.db, "a")
        shop_cart.set_line(self.db, T1, "L1", "a", None, 2)
        self.assertEqual(shop_cart.set_line(self.db, T1, "L1", "a", None, 0), [])
        self.assertEqual(shop_cart.get_lines(self.db, T1, "L1"), [])

    def test_not_ready_item_refused(self):
        add_item(self.db, "a", status="draft")
        with self.assertRaises(ShopError):
            shop_cart.set_line(self.db, T1, "L1", "a", None, 1)

    def test_saved_address_has_no_street(self):
        self.db.rows("customer_addresses").append({
            "id": "ad1", "tenant_id": T1, "lead_id": "L1", "name": "Ann", "phone": "9", "line1": "12 Secret Rd",
            "line2": None, "city": "Surat", "state": "Gujarat", "pincode": "395001", "last_used_at": "2026-12-01T00:00:00+00:00"})
        out = shop_cart.saved_addresses(self.db, T1, "L1")
        self.assertEqual(out, [{"id": "ad1", "name": "Ann", "city": "Surat", "pincode": "395001"}])

    def test_view_marks_short_line(self):
        add_item(self.db, "a", stock=5, price=20000)
        shop_cart.set_line(self.db, T1, "L1", "a", None, 4)
        self.db.rows("catalog_items")[0]["stock_quantity"] = 2  # someone else bought some
        v = shop_cart.view(self.db, T1, "L1", dict(SETTINGS))
        self.assertTrue(v["lines"][0]["short"])
        self.assertEqual(v["items_paise"], 80000)
        self.assertEqual(v["total_paise"], 85000)

    def test_confirmed_cod_hold_reduces_available(self):
        from app.services import shop_catalog
        add_item(self.db, "a", stock=5)
        self.db.rows("deals").append({"id": "D1", "tenant_id": T1, "shop_payment": "cod", "stage": "awaiting_payment",
                                      "cod_confirmed_at": "2026-12-01T00:00:00+00:00"})
        self.db.rows("deals").append({"id": "D2", "tenant_id": T1, "shop_payment": "cod", "stage": "awaiting_payment",
                                      "cod_confirmed_at": None})
        for d in ("D1", "D2"):
            self.db.rows("deal_items").append({"deal_id": d, "catalog_item_id": "a", "variant_id": None, "qty": 2})
        self.assertEqual(shop_catalog.available(self.db, T1, "a", None), 3)

    def test_variant_required_when_item_has_sizes(self):
        add_item(self.db, "a")
        add_variant(self.db, "v1", "a")
        with self.assertRaises(ShopError):
            shop_cart.set_line(self.db, T1, "L1", "a", None, 1)

    def test_pincode_bad_format_none(self):
        with patch("app.services.shop_pincode.httpx.get") as get:
            for bad in ("12345", "0123456", "abcdef", "", "1234567"):
                self.assertIsNone(shop_pincode.lookup(bad))
        get.assert_not_called()

    def test_pincode_lookup_and_failure(self):
        shop_pincode._cache.clear()
        with patch("app.services.shop_pincode.httpx.get") as get:
            get.return_value.json.return_value = [{"PostOffice": [{"District": "Surat", "State": "Gujarat"}]}]
            self.assertEqual(shop_pincode.lookup("395001"), {"city": "Surat", "state": "Gujarat"})
            shop_pincode.lookup("395001")
            self.assertEqual(get.call_count, 1)
            get.side_effect = RuntimeError("down")
            self.assertIsNone(shop_pincode.lookup("560001"))


if __name__ == "__main__":
    unittest.main()
