"""Orders page: staff mark a WhatsApp shop COD order confirmed (the customer said yes on the phone).
POST /api/v1/orders/{deal_id}/cod-confirm needs deals.manage; tenant comes from the session only."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
OWNER = {"tenant_id": T1, "role": "owner", "user_id": "u-owner", "permissions": []}
VIEWER = {"tenant_id": T1, "role": "staff", "user_id": "u-v", "permissions": ["deals.view"]}
MANAGER = {"tenant_id": T1, "role": "staff", "user_id": "u-m", "permissions": ["deals.manage"]}
CONFIRM_BY = "2099-01-01T10:00:00+00:00"


class StaffCodConfirmTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u"}
        app.dependency_overrides[get_tenant_id] = lambda: T1
        self.patch = patch("app.routes.orders.get_supabase", return_value=self.db)
        self.patch.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.patch.stop()
        app.dependency_overrides.clear()

    def as_(self, ctx):
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx

    def deal(self, did="D1", tenant=T1, stage="awaiting_payment", confirmed=None, confirm_by=CONFIRM_BY):
        row = {"id": did, "tenant_id": tenant, "lead_id": "L1", "stage": stage, "shop_payment": "cod",
               "cod_confirmed_at": confirmed, "cod_confirm_by": confirm_by}
        self.db.rows("deals").append(row)
        return row

    def post(self, did="D1"):
        return self.client.post(f"/api/v1/orders/{did}/cod-confirm")

    def test_view_only_is_403_and_nothing_changes(self):
        row = self.deal()
        self.as_(VIEWER)
        self.assertEqual(self.post().status_code, 403)
        self.assertIsNone(row["cod_confirmed_at"])

    def test_manager_confirms(self):
        row = self.deal()
        self.as_(MANAGER)
        res = self.post()
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json(), {"confirmed": True})
        self.assertTrue(row["cod_confirmed_at"])

    def test_already_confirmed_is_409_with_sentence(self):
        row = self.deal(confirmed="2026-12-03T05:00:00+00:00")
        self.as_(OWNER)
        res = self.post()
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()["detail"],
                         "This order can't be confirmed now (already confirmed, cancelled or timed out).")
        self.assertEqual(row["cod_confirmed_at"], "2026-12-03T05:00:00+00:00")

    def test_cancelled_or_timed_out_is_409(self):
        self.deal("D1", stage="lost")
        self.deal("D2", confirm_by=None)          # the 2-hour job already took it
        self.as_(OWNER)
        self.assertEqual(self.post("D1").status_code, 409)
        self.assertEqual(self.post("D2").status_code, 409)

    def test_other_tenants_deal_is_409_and_untouched(self):
        row = self.deal("DX", tenant=T2)
        self.as_(OWNER)
        self.assertEqual(self.post("DX").status_code, 409)
        self.assertIsNone(row["cod_confirmed_at"])


if __name__ == "__main__":
    unittest.main()
