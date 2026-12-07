"""Public shop routes: the token decides tenant and customer; only Ready products show."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from tests.shop_fixture import SETTINGS, T1, T2, TOKEN, add_item, add_variant, make_db


class ShopPublicTests(unittest.TestCase):
    def setUp(self):
        self.db = make_db()
        self.settings = dict(SETTINGS)
        self.patches = [
            patch("app.routes.shop_public.get_supabase", return_value=self.db),
            patch("app.routes.shop_public.get_shop_settings", side_effect=lambda t: self.settings),
            patch("app.routes.shop_public.get_business_details", return_value={"legal_name": "Anril Silks", "city": "Surat"}),
        ]
        for p in self.patches:
            p.start()
        self.client = TestClient(app)
        self.base = f"/api/v1/public/shop/{TOKEN}"

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def names(self, **params):
        return [i["name"] for i in self.client.get(self.base + "/products", params=params).json()["items"]]

    def test_unknown_token_404(self):
        r = self.client.get("/api/v1/public/shop/nope")
        self.assertEqual((r.status_code, r.json()["detail"]), (404, "This link has expired"))

    def test_shop_off_returns_410(self):
        self.settings["enabled"] = False
        for path in ("", "/products", "/cart", "/addresses", "/pincode/560001"):
            self.assertEqual(self.client.get(self.base + path).status_code, 410, path)

    def test_header(self):
        body = self.client.get(self.base).json()
        self.assertEqual(body["shop_name"], "Anril Silks")
        self.assertEqual(body["trust"], {"city": "Surat", "customer_first_name": "Ann"})
        self.assertIn("Delivery", body["delivery_line"])

    def test_lists_only_ready_products_of_token_tenant(self):
        add_item(self.db, "a", name="Mine")
        add_item(self.db, "b", name="Theirs", tenant=T2)
        self.assertEqual(self.names(), ["Mine"])

    def test_draft_and_service_items_hidden(self):
        add_item(self.db, "a", name="Ok")
        add_item(self.db, "b", name="Draft", status="draft")
        add_item(self.db, "c", name="Haircut", item_type="service")
        self.assertEqual(self.names(), ["Ok"])

    def test_sold_out_listed_last(self):
        add_item(self.db, "a", name="Aaa", stock=0)
        add_item(self.db, "b", name="Bbb", stock=4)
        items = self.client.get(self.base + "/products").json()["items"]
        self.assertEqual([(i["name"], i["sold_out"]) for i in items], [("Bbb", False), ("Aaa", True)])

    def test_card_price_is_lowest_variant(self):
        add_item(self.db, "a", price=100000)
        add_variant(self.db, "v1", "a", size="S", price=90000)
        add_variant(self.db, "v2", "a", size="L", price=None)
        self.assertEqual(self.client.get(self.base + "/products").json()["items"][0]["price_paise"], 90000)

    def test_left_tag_only_when_tracked_and_low(self):
        add_item(self.db, "a", name="A", stock=2, low=3)
        add_item(self.db, "b", name="B", stock=50, low=3)
        add_item(self.db, "c", name="C", stock=None, low=3)
        left = {i["name"]: i["left"] for i in self.client.get(self.base + "/products").json()["items"]}
        self.assertEqual(left, {"A": 2, "B": None, "C": None})

    def test_cod_hold_makes_list_sold_out(self):
        add_item(self.db, "a", name="Held", stock=1, low=3)
        add_item(self.db, "b", name="Free", stock=5, low=3)
        self.db.rows("deals").append({"id": "D1", "tenant_id": T1, "shop_payment": "cod", "stage": "awaiting_payment",
                                      "cod_confirmed_at": "2026-12-01T00:00:00+00:00"})
        self.db.rows("deal_items").append({"deal_id": "D1", "catalog_item_id": "a", "variant_id": None, "qty": 1})
        items = self.client.get(self.base + "/products").json()["items"]
        self.assertEqual([(i["name"], i["sold_out"], i["left"]) for i in items], [("Free", False, None), ("Held", True, None)])

    def test_variant_hold_and_null_stock_variant_untracked(self):
        add_item(self.db, "a", name="Sized", low=3)
        add_variant(self.db, "v1", "a", stock=2)
        add_item(self.db, "b", name="Loose", low=3)
        add_variant(self.db, "v2", "b", stock=2)
        add_variant(self.db, "v3", "b", size="L", stock=None)
        self.db.rows("deals").append({"id": "D1", "tenant_id": T1, "shop_payment": "cod", "stage": "awaiting_payment",
                                      "cod_confirmed_at": "2026-12-01T00:00:00+00:00"})
        for iid, vid in (("a", "v1"), ("b", "v2")):
            self.db.rows("deal_items").append({"deal_id": "D1", "catalog_item_id": iid, "variant_id": vid, "qty": 2})
        items = {i["name"]: i for i in self.client.get(self.base + "/products").json()["items"]}
        self.assertTrue(items["Sized"]["sold_out"])
        self.assertEqual((items["Loose"]["sold_out"], items["Loose"]["left"]), (False, None))

    def test_category_filter_uses_attributes_category(self):
        add_item(self.db, "a", name="A", category="Sarees")
        add_item(self.db, "b", name="B", category="Kurtas")
        self.assertEqual(self.names(category="Sarees"), ["A"])

    def test_search_and_photo(self):
        add_item(self.db, "a", name="Red Saree")
        add_item(self.db, "b", name="Blue Kurta")
        self.db.rows("catalog_media").append({"tenant_id": T1, "catalog_item_id": "a", "storage_path": "a/1.jpg", "sort_order": 0})
        items = self.client.get(self.base + "/products", params={"q": "saree"}).json()["items"]
        self.assertEqual([(i["name"], i["photo_url"]) for i in items], [("Red Saree", "https://img/a/1.jpg")])

    def test_card_and_page_agree_on_only_n_left(self):
        add_item(self.db, "a", name="Low", stock=8, low=10)
        add_item(self.db, "b", name="Untagged", stock=4, low=None)
        add_item(self.db, "c", name="Sized", low=3)
        add_variant(self.db, "v1", "c", size="S", stock=2)
        add_variant(self.db, "v2", "c", size="L", stock=9, sort=1)
        cards = {i["id"]: i["left"] for i in self.client.get(self.base + "/products").json()["items"]}
        page_a = self.client.get(self.base + "/products/a").json()
        page_b = self.client.get(self.base + "/products/b").json()
        self.assertEqual((cards["a"], page_a["left"]), (8, 8))
        self.assertEqual((cards["b"], page_b["left"]), (None, None))
        sized = self.client.get(self.base + "/products/c").json()
        self.assertEqual([o["left"] for o in sized["options"]], [2, None])
        self.assertIsNone(sized["left"])

    def test_product_detail_and_other_tenant_404(self):
        add_item(self.db, "a")
        add_item(self.db, "b", tenant=T2)
        add_variant(self.db, "v1", "a", stock=3)
        ok = self.client.get(self.base + "/products/a").json()
        self.assertEqual(ok["options"][0]["available"], 3)
        self.assertEqual(self.client.get(self.base + "/products/b").status_code, 404)

    def test_waitlist_uses_token_phone_not_body(self):
        add_item(self.db, "a", stock=0)
        with patch("app.services.orders.add_waitlist") as add:
            r = self.client.post(self.base + "/waitlist", json={"item_id": "a", "variant_id": None, "phone": "+911", "tenant_id": T2})
        self.assertEqual(r.status_code, 200)
        _, kwargs = add.call_args
        self.assertEqual((add.call_args.args[1], kwargs["phone"], kwargs["name"], kwargs["user_id"]),
                         (T1, "+919000000001", "Ann Lee", None))


if __name__ == "__main__":
    unittest.main()
