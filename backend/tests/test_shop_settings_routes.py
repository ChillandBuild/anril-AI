"""Dashboard routes for the online shop: settings, banner upload, counter QR."""
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from tests.shop_fixture import T1, T2, add_item, make_db

OWNER = {"tenant_id": T1, "role": "owner", "user_id": "u-owner", "permissions": []}
VIEWER = {"tenant_id": T1, "role": "staff", "user_id": "u-v", "permissions": ["catalog.view"]}
NOBODY = {"tenant_id": T1, "role": "staff", "user_id": "u-n", "permissions": []}
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
GOOD = {"enabled": True, "categories": ["Sarees"], "arrives_min_days": 3, "arrives_max_days": 5, "cod_enabled": True}  # a way to pay


class ShopRouteTests(unittest.TestCase):
    def setUp(self):
        self.db = make_db()
        self.db.rows("phone_numbers").append({"tenant_id": T1, "number": "+919800000000", "role": "primary", "status": "active"})
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u"}
        app.dependency_overrides[get_tenant_id] = lambda: T1
        self.patches = [patch("app.routes.shop.get_supabase", return_value=self.db),
                        patch("app.routes.orders.submit_missing_templates", AsyncMock(return_value=[])),
                        patch("app.routes.shop.get_shop_settings", return_value=dict(GOOD)),
                        patch("app.services.payment_razorpay.get_setting", return_value=None)]
        for p in self.patches:
            p.start()
        self.client = TestClient(app)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        app.dependency_overrides.clear()

    def as_(self, ctx):
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx

    def test_get_requires_catalog_view(self):
        self.as_(NOBODY)
        self.assertEqual(self.client.get("/api/v1/shop/settings").status_code, 403)
        self.as_(VIEWER)
        res = self.client.get("/api/v1/shop/settings")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["settings"]["categories"], ["Sarees"])

    def test_razorpay_connected_flag_never_leaks_keys(self):
        self.as_(VIEWER)
        keys = {"razorpay_key_id": "rzp_live_SECRETID", "razorpay_key_secret": "SECRETVALUE"}
        with patch("app.services.payment_razorpay.get_setting", side_effect=lambda k, fallback=None, tenant_id=None:
                   keys.get(k) if tenant_id == T1 else None):
            res = self.client.get("/api/v1/shop/settings")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIs(res.json()["razorpay_connected"], True)
        self.assertNotIn("SECRETID", res.text)
        self.assertNotIn("SECRETVALUE", res.text)
        keys.pop("razorpay_key_secret")   # only half set up is not connected
        with patch("app.services.payment_razorpay.get_setting", side_effect=lambda k, fallback=None, tenant_id=None: keys.get(k)):
            res = self.client.get("/api/v1/shop/settings")
        self.assertIs(res.json()["razorpay_connected"], False)
        self.assertNotIn("SECRETID", res.text)

    def test_put_requires_catalog_manage(self):
        self.as_(VIEWER)
        self.assertEqual(self.client.put("/api/v1/shop/settings", json=GOOD).status_code, 403)
        self.as_(OWNER)
        res = self.client.put("/api/v1/shop/settings", json=GOOD)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["categories"], ["Sarees"])

    def test_put_bad_value_is_400_with_sentence(self):
        self.as_(OWNER)
        res = self.client.put("/api/v1/shop/settings", json={**GOOD, "arrives_min_days": 9, "arrives_max_days": 2})
        self.assertEqual(res.status_code, 400)
        self.assertIn("cannot be more than", res.json()["detail"])

    def test_banner_rejects_non_image_bytes(self):
        self.as_(OWNER)
        res = self.client.post("/api/v1/shop/banner", files={"file": ("a.png", b"not an image at all", "image/png")})
        self.assertEqual(res.status_code, 400)

    def test_banner_rejects_over_2mb(self):
        self.as_(OWNER)
        res = self.client.post("/api/v1/shop/banner", files={"file": ("a.png", PNG + b"0" * (2 * 1024 * 1024), "image/png")})
        self.assertEqual(res.status_code, 413)

    def test_banner_uploads_png(self):
        self.as_(OWNER)
        res = self.client.post("/api/v1/shop/banner", files={"file": ("a.png", PNG, "image/png")})
        self.assertEqual(res.status_code, 200, res.text)
        path = self.db.storage.from_.return_value.upload.call_args[0][0]
        self.assertRegex(path, rf"^shop/{T1}/banner-[0-9a-f-]+\.png$")
        self.assertTrue(res.json()["url"].startswith("https://"))

    def test_banner_storage_failure_is_502(self):
        self.as_(OWNER)
        self.db.storage.from_.return_value.upload.side_effect = RuntimeError("storage down")
        res = self.client.post("/api/v1/shop/banner", files={"file": ("a.png", PNG, "image/png")})
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.json()["detail"], "Couldn't save the picture. Try again.")

    def test_banner_needs_manage(self):
        self.as_(VIEWER)
        res = self.client.post("/api/v1/shop/banner", files={"file": ("a.png", PNG, "image/png")})
        self.assertEqual(res.status_code, 403)

    def test_categories_available_only_ready_products(self):
        add_item(self.db, "I1", category="Sarees")
        add_item(self.db, "I2", category="Kurtas")
        add_item(self.db, "I3", category="Drafts", status="draft")
        add_item(self.db, "I4", category="Haircut", item_type="service")
        add_item(self.db, "I5", tenant=T2, category="Other shop")
        add_item(self.db, "I6", category="Sarees")
        add_item(self.db, "I7")
        self.as_(VIEWER)
        res = self.client.get("/api/v1/shop/settings")
        self.assertEqual(res.json()["categories_available"], ["Kurtas", "Sarees"])

    def test_qr_made_once_and_reused(self):
        self.as_(OWNER)
        first = self.client.post("/api/v1/shop/qr")
        self.assertEqual(first.status_code, 200, first.text)
        body = first.json()
        self.assertTrue(body["url"].endswith("/q/" + body["code"]))
        second = self.client.post("/api/v1/shop/qr").json()
        self.assertEqual(second["code"], body["code"])
        rows = self.db.rows("qr_links")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["first_message"], "Hi")

    def test_qr_needs_manage(self):
        self.as_(VIEWER)
        self.assertEqual(self.client.post("/api/v1/shop/qr").status_code, 403)


if __name__ == "__main__":
    unittest.main()
