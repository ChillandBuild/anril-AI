"""Orders page, Accept orders first: GET /api/v1/orders/requests lists this business's chat orders waiting to be
accepted (deals.view); POST /api/v1/orders/requests/{id}/accept and /decline decide one (deals.manage). The tenant
comes from the session only: another business's request is 404 and never changes."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
VIEWER = {"tenant_id": T1, "role": "staff", "user_id": "u-v", "permissions": ["deals.view"]}
MANAGER = {"tenant_id": T1, "role": "staff", "user_id": "u-m", "permissions": ["deals.manage"]}
R1, R2, R3, R4 = (f"00000000-0000-4000-8000-00000000000{i}" for i in range(1, 5))
SOON = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
GONE = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()


class AcceptRouteTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.rows("leads").append({"id": "L1", "tenant_id": T1, "name": "Priya S", "phone": "+919840012345"})
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u"}
        app.dependency_overrides[get_tenant_id] = lambda: T1
        self.patches = [patch("app.routes.orders.get_supabase", return_value=self.db),
                        patch("app.services.shop_chat_menu.pay_options", AsyncMock(return_value=True)),
                        patch("app.services.shop_chat_menu.to_catalogue", AsyncMock(return_value=True)),
                        patch("app.services.shop_accept.get_shop_settings", return_value={"accept_first": True})]
        for p in self.patches:
            p.start()
        self.client = TestClient(app)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        app.dependency_overrides.clear()

    def as_(self, ctx):
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx

    def request(self, rid=R1, tenant=T1, status="waiting", accept_by=SOON):
        row = {"id": rid, "tenant_id": tenant, "lead_id": "L1", "status": status, "accept_by": accept_by,
               "lines": [{"item_id": "geo", "variant_id": None, "qty": 2}], "total_paise": 22000,
               "ship": {"ship": "delivery", "address": {"line1": "14 Race Course Road", "pincode": "641018"}},
               "created_at": "2026-12-16T10:00:00+00:00"}
        self.db.rows("shop_order_requests").append(row)
        return row

    def test_the_list_shows_only_this_businesss_waiting_orders(self):
        self.request(R1)
        self.request(R2, status="declined")
        self.request(R3, tenant=T2)
        self.request(R4, accept_by=GONE)
        self.as_(VIEWER)
        res = self.client.get("/api/v1/orders/requests")
        self.assertEqual(res.status_code, 200, res.text)
        [one] = res.json()["requests"]
        self.assertEqual((one["id"], one["customer"], one["total_paise"], one["how"]),
                         (R1, "Priya S", 22000, "Delivery to 14 Race Course Road, 641018"))
        self.assertEqual(one["items"], 2)

    def test_view_only_cannot_accept(self):
        row = self.request()
        self.as_(VIEWER)
        self.assertEqual(self.client.post(f"/api/v1/orders/requests/{R1}/accept").status_code, 403)
        self.assertEqual(row["status"], "waiting")

    def test_manager_accepts_and_declines(self):
        a, b = self.request(R1), self.request(R2)
        self.as_(MANAGER)
        self.assertEqual(self.client.post(f"/api/v1/orders/requests/{R1}/accept").json()["status"], "accepted")
        self.assertEqual(self.client.post(f"/api/v1/orders/requests/{R2}/decline").json(), {"status": "declined", "told": True})
        self.assertEqual((a["status"], b["status"]), ("accepted", "declined"))

    def test_a_made_up_id_is_404_not_a_crash(self):
        self.as_(MANAGER)
        with patch("app.services.shop_accept.decide", AsyncMock(side_effect=AssertionError("reached the database"))):
            self.assertEqual(self.client.post("/api/v1/orders/requests/not-an-id/accept").status_code, 404)

    def test_another_businesss_request_is_404(self):
        row = self.request(tenant=T2)
        self.as_(MANAGER)
        self.assertEqual(self.client.post(f"/api/v1/orders/requests/{R1}/accept").status_code, 404)
        self.assertEqual(row["status"], "waiting")

    def test_an_answered_or_late_request_is_409(self):
        self.request(R1, status="declined")
        self.request(R2, accept_by=GONE)
        self.as_(MANAGER)
        for rid in (R1, R2):
            res = self.client.post(f"/api/v1/orders/requests/{rid}/accept")
            self.assertEqual(res.status_code, 409, rid)
            self.assertIn("already answered", res.json()["detail"])
