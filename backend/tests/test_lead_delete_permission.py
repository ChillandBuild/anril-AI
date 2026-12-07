"""DELETE /api/v1/leads/{id} (Chats "Delete", Customers "Delete customer") needs the owner or leads.manage.

Before this, any signed-in team member could delete a customer with a direct API call.
"""
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from tests.fake_supabase import FakeSupabase


def U(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "anril-lead-delete:" + name))


OWNER = {"tenant_id": "tenant-1", "role": "owner", "user_id": "user-1", "permissions": []}
MANAGER = {"tenant_id": "tenant-1", "role": "member", "user_id": "user-2",
           "permissions": ["leads.view", "leads.manage"]}
# A chat agent: can read and reply in Chats, but not manage customers.
AGENT = {"tenant_id": "tenant-1", "role": "member", "user_id": "user-3",
         "permissions": ["leads.view", "conversations.view", "conversations.reply"]}


class LeadDeletePermissionTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.lead = U("lead")
        self.db.rows("leads").extend([
            {"id": self.lead, "tenant_id": "tenant-1", "deleted_at": None, "ai_enabled": True},
            {"id": U("lead-t2"), "tenant_id": "tenant-2", "deleted_at": None, "ai_enabled": True},
        ])
        self.db.rows("follow_up_jobs").append(
            {"id": U("job"), "lead_id": self.lead, "tenant_id": "tenant-1", "status": "pending"})
        self.patch = patch("app.routes.leads.get_supabase", return_value=self.db)
        self.patch.start()
        self.ctx = OWNER
        app.dependency_overrides[get_tenant_and_role] = lambda: self.ctx
        app.dependency_overrides[get_tenant_id] = lambda: self.ctx["tenant_id"]
        app.dependency_overrides[get_current_user] = lambda: {"user_id": self.ctx["user_id"]}
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.patch.stop()

    def _lead_row(self, lead_id=None) -> dict:
        return next(r for r in self.db.rows("leads") if r["id"] == (lead_id or self.lead))

    def _delete(self, lead_id=None):
        return self.client.delete(f"/api/v1/leads/{lead_id or self.lead}")

    def test_team_member_without_leads_manage_gets_403_and_lead_stays(self):
        self.ctx = AGENT
        res = self._delete()
        self.assertEqual(res.status_code, 403)
        self.assertIsNone(self._lead_row()["deleted_at"])
        self.assertTrue(self._lead_row()["ai_enabled"])
        self.assertEqual(self.db.rows("follow_up_jobs")[0]["status"], "pending")

    def test_member_with_leads_manage_deletes(self):
        self.ctx = MANAGER
        res = self._delete()
        self.assertEqual(res.status_code, 200)
        self.assertIsNotNone(self._lead_row()["deleted_at"])
        self.assertFalse(self._lead_row()["ai_enabled"])
        self.assertEqual(self.db.rows("follow_up_jobs")[0]["status"], "skipped")

    def test_owner_deletes_without_explicit_permission(self):
        self.ctx = OWNER
        self.assertEqual(self._delete().status_code, 200)
        self.assertIsNotNone(self._lead_row()["deleted_at"])

    def test_other_business_lead_is_404_and_untouched(self):
        self.ctx = MANAGER
        self.assertEqual(self._delete(U("lead-t2")).status_code, 404)
        self.assertIsNone(self._lead_row(U("lead-t2"))["deleted_at"])


if __name__ == "__main__":
    unittest.main()
