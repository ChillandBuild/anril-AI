"""The team's "Ask for number" button: sends WhatsApp's "Share my number" button to a lead that has only a
WhatsApp ID, inside the 24-hour window, and never to another business's lead."""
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
from tests.fake_supabase import FakeSupabase

LEAD = "11111111-1111-1111-1111-111111111111"
WA_ID = "IN.13491208655302741918"


def _recent() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()


class AskNumberTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
        app.dependency_overrides[get_tenant_and_role] = lambda: {
            "tenant_id": "t1", "role": "owner", "user_id": "u1", "caller_id": None, "permissions": [],
        }
        self.db = FakeSupabase()
        self.send = AsyncMock(return_value={"messages": [{"id": "wamid.ask"}]})
        for p in (patch.object(leads_route, "get_supabase", return_value=self.db),
                  patch("app.services.meta_cloud.send_request_contact_info", self.send),
                  patch("app.services.audit_log.get_supabase", return_value=self.db, create=True)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        app.dependency_overrides.clear()

    def _lead(self, **row):
        base = {"id": LEAD, "tenant_id": "t1", "phone": None, "wa_user_id": WA_ID, "source": "whatsapp",
                "blocked_at": None, "deleted_at": None, "last_inbound_at": _recent(),
                "last_inbound_phone_number_id": None}
        base.update(row)
        self.db.add("leads", **base)

    def _post(self):
        return self.client.post(f"/api/v1/leads/{LEAD}/ask-number")

    def test_sends_the_share_my_number_button_to_the_whatsapp_id(self):
        self._lead()
        res = self._post()
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.send.await_args.kwargs["to_number"], WA_ID)
        saved = [m for m in self.db.rows("messages") if m["lead_id"] == LEAD]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["direction"], "outbound")
        self.assertEqual(saved[0]["meta_message_id"], "wamid.ask")

    def test_another_businesss_lead_is_not_found(self):
        self._lead(tenant_id="t2")
        self.assertEqual(self._post().status_code, 404)
        self.send.assert_not_awaited()

    def test_a_lead_with_a_phone_is_refused(self):
        self._lead(phone="+919876543210")
        res = self._post()
        self.assertEqual(res.status_code, 409)
        self.assertIn("already has a number", res.json()["detail"])
        self.send.assert_not_awaited()

    def test_a_lead_with_no_whatsapp_id_is_refused(self):
        self._lead(wa_user_id=None, phone=None, ig_user_id="ig1", source="instagram")
        self.assertEqual(self._post().status_code, 409)
        self.send.assert_not_awaited()

    def test_closed_24_hour_window_is_refused_with_a_plain_reason(self):
        self._lead(last_inbound_at=(datetime.now(timezone.utc) - timedelta(hours=30)).isoformat())
        res = self._post()
        self.assertEqual(res.status_code, 409)
        self.assertIn("message you first", res.json()["detail"])
        self.send.assert_not_awaited()

    def test_a_blocked_lead_is_refused(self):
        self._lead(blocked_at=_recent())
        self.assertEqual(self._post().status_code, 409)
        self.send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
