"""New bill (P72): "Handled by" prefilled from the chat and total ₹ spent on the customer line,
on the fake database. Handled by = last STAFF replier, else the assigned person, else empty; never AI.
Spent = money actually paid, net of refunds."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from app.services.customer_summary import handled_by_for_lead, total_spent_paise
from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
OWNER = {"tenant_id": T1, "role": "owner", "user_id": "u-owner", "permissions": []}


class CustomerSummaryTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.rows("leads").append({"id": "L1", "tenant_id": T1, "name": "Ann", "phone": "+919000000001",
                                      "deleted_at": None, "assigned_to": None})
        for cid, uid, tenant in (("cA", "uA", T1), ("cB", "uB", T1), ("cC", "uC", T1), ("cX", "uX", T2)):
            self.db.rows("callers").append({"id": cid, "tenant_id": tenant, "user_id": uid, "name": cid, "active": True})

    def msg(self, at, user=None, ai=False, direction="outbound", tenant=T1, lead="L1"):
        self.db.rows("messages").append({"id": f"m{len(self.db.rows('messages'))}", "tenant_id": tenant, "lead_id": lead,
                                         "direction": direction, "is_ai_generated": ai, "sent_by_user_id": user,
                                         "content": "hi", "created_at": f"2026-11-28T{at}:00+00:00"})

    def deal(self, did, paid, refunded, lead="L1", tenant=T1, stage="won"):
        self.db.rows("deals").append({"id": did, "tenant_id": tenant, "lead_id": lead, "stage": stage,
                                      "total_paise": paid, "paid_paise": paid, "refunded_paise": refunded,
                                      "created_at": "2026-11-01T10:00:00+00:00"})

    def assign(self, caller_id):
        self.db.rows("leads")[0]["assigned_to"] = caller_id

    # --- Handled by ---
    def test_handled_by_last_staff_replier(self):
        self.msg("10:00", user="uA")
        self.msg("11:00", user="uB")
        self.assertEqual(handled_by_for_lead(self.db, T1, "L1"), "cB")

    def test_handled_by_skips_ai_messages(self):
        self.msg("10:00", user="uA")
        self.msg("11:00", ai=True)
        self.msg("11:30", user="uB", ai=True)   # an AI message is never staff, even with a sender stamped
        self.msg("12:00", direction="inbound")
        self.assertEqual(handled_by_for_lead(self.db, T1, "L1"), "cA")

    def test_handled_by_falls_back_to_assigned(self):
        self.msg("10:00", ai=True)
        self.assign("cC")
        self.assertEqual(handled_by_for_lead(self.db, T1, "L1"), "cC")

    def test_handled_by_none(self):
        self.msg("10:00", ai=True)
        self.msg("10:05", direction="inbound")
        self.assertIsNone(handled_by_for_lead(self.db, T1, "L1"))

    def test_handled_by_other_tenant_caller_ignored(self):
        self.msg("10:00", user="uX")            # uX is a caller only in tenant 2
        self.assertIsNone(handled_by_for_lead(self.db, T1, "L1"))
        self.assign("cX")                       # an assignee from another tenant is ignored too
        self.assertIsNone(handled_by_for_lead(self.db, T1, "L1"))
        self.msg("09:00", user="uA", tenant=T2)  # another tenant's chat rows never count
        self.assertIsNone(handled_by_for_lead(self.db, T1, "L1"))

    def test_handled_by_inactive_caller_ignored(self):
        self.db.rows("callers")[1]["active"] = False   # cB has left the team
        self.msg("11:00", user="uB")
        self.assertIsNone(handled_by_for_lead(self.db, T1, "L1"))
        self.assign("cB")
        self.assertIsNone(handled_by_for_lead(self.db, T1, "L1"))
        self.assign("cC")
        self.assertEqual(handled_by_for_lead(self.db, T1, "L1"), "cC")

    # --- Spent ---
    def test_total_spent_net_of_refunds(self):
        self.deal("D1", 500000, 100000)
        self.deal("D2", 200000, 0)
        self.deal("D3", 900000, 0, tenant=T2)   # another tenant's order never counts
        self.deal("D4", 700000, 0, lead="L2")   # another customer's order never counts
        self.assertEqual(total_spent_paise(self.db, T1, "L1"), 600000)

    def test_total_spent_ignores_overrefund(self):
        self.deal("D1", 100, 300)
        self.assertEqual(total_spent_paise(self.db, T1, "L1"), 0)
        self.deal("D2", 5000, 0)                # an over-refund on one order never eats another's money
        self.assertEqual(total_spent_paise(self.db, T1, "L1"), 5000)

    def test_total_spent_no_orders(self):
        self.assertEqual(total_spent_paise(self.db, T1, "L1"), 0)

    # --- the New bill lookup ---
    def test_find_customer_returns_handled_by_and_spent(self):
        self.msg("10:00", user="uA")
        self.deal("D1", 500000, 100000)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u-owner"}
        app.dependency_overrides[get_tenant_id] = lambda: T1
        app.dependency_overrides[get_tenant_and_role] = lambda: OWNER
        try:
            with patch("app.routes.orders.get_supabase", return_value=self.db):
                res = TestClient(app).get("/api/v1/orders/customer", params={"phone": "9000000001"})
        finally:
            app.dependency_overrides.clear()
        self.assertEqual(res.status_code, 200, res.text)
        out = res.json()
        self.assertEqual((out["handled_by"], out["total_spent_paise"]), ("cA", 400000))
        self.assertEqual(out["orders"], 1)


if __name__ == "__main__":
    unittest.main()
