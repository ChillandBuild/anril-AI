"""A lead who hides their phone behind a WhatsApp username has phone=None and a wa_user_id:
per-lead sends go to that ID; a lead with neither is refused."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.routes import leads as leads_route
from app.services import share_product as sp
from tests.fake_supabase import FakeSupabase

LEAD = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc)


class StaffReplyTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
        app.dependency_overrides[get_tenant_and_role] = lambda: {
            "tenant_id": "t1", "role": "owner", "user_id": "u1", "caller_id": None, "permissions": [],
        }
        self.db = FakeSupabase()
        self.send = AsyncMock(return_value="wamid.1")
        for p in (patch.object(leads_route, "get_supabase", return_value=self.db),
                  patch.object(leads_route, "send_whatsapp", self.send)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_username_lead_is_sent_to_its_whatsapp_id(self):
        self.db.add("leads", id=LEAD, tenant_id="t1", phone=None, wa_user_id="IN.123", source="whatsapp")
        res = self.client.post(f"/api/v1/leads/{LEAD}/send", json={"content": "hi"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.send.await_args.args[0], "IN.123")

    def test_lead_with_no_address_is_refused(self):
        self.db.add("leads", id=LEAD, tenant_id="t1", phone=None, wa_user_id=None, source="whatsapp")
        res = self.client.post(f"/api/v1/leads/{LEAD}/send", json={"content": "hi"})
        self.assertEqual(res.status_code, 400)
        self.send.assert_not_awaited()


class ShareProductAddressTests(unittest.IsolatedAsyncioTestCase):
    async def test_username_lead_gets_the_product_at_its_whatsapp_id(self):
        db = FakeSupabase()
        db.add("leads", id="l1", tenant_id="t1", phone=None, wa_user_id="IN.123", source="whatsapp", opted_out=False,
               deleted_at=None, last_inbound_at=(NOW - timedelta(hours=2)).isoformat())
        db.add("catalog_items", id="p2", tenant_id="t1", name="Basic reading", price_paise=4950, description=None)
        text = AsyncMock(return_value="wamid.txt")
        with patch.object(sp, "send_whatsapp", text):
            await sp.share_product(db, "t1", "l1", "p2", now=NOW)
        self.assertEqual(text.await_args.args[0], "IN.123")


if __name__ == "__main__":
    unittest.main()
