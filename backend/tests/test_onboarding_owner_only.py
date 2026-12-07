"""Onboarding writes the Profile (business_description), so it follows the Profile's rules:
owner-only, at most HARD_WORD_LIMIT words, and saved through save_description so the change
has a version row (final review of the three-drawers work, 2026-12-07)."""
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from app.services.business_profile import HARD_WORD_LIMIT


def _ctx(role: str) -> dict:
    return {"tenant_id": "tenant-1", "user_id": "user-1", "role": role}


def _starter_db():
    db = MagicMock()
    q = db.table.return_value.select.return_value.eq.return_value.eq.return_value.maybe_single.return_value
    q.execute.return_value = MagicMock(data={"key": "coaching", "business_description": "We coach students."})
    return db


class OnboardingProfileWritesAreOwnerOnly(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_id] = lambda: "tenant-1"

    def tearDown(self):
        app.dependency_overrides.clear()

    def _as(self, role: str):
        app.dependency_overrides[get_tenant_and_role] = lambda: _ctx(role)

    @patch("app.routes.onboarding.get_setting", return_value=None)
    @patch("app.routes.onboarding.save_description")
    @patch("app.routes.onboarding.get_supabase")
    def test_member_cannot_apply_a_starter(self, mock_db, mock_save, _get):
        mock_db.return_value = _starter_db()
        self._as("member")
        res = self.client.post("/api/v1/onboarding/apply-starter", json={"key": "coaching", "force": True})
        self.assertEqual(res.status_code, 403)
        mock_save.assert_not_called()

    @patch("app.routes.onboarding.get_setting", return_value=None)
    @patch("app.routes.onboarding.save_description")
    @patch("app.routes.onboarding.get_supabase")
    def test_member_cannot_apply_an_interview_draft(self, mock_db, mock_save, _get):
        self._as("manager")
        res = self.client.post("/api/v1/onboarding/interview/apply",
                               json={"business_description": "We sell sarees.", "force": True})
        self.assertEqual(res.status_code, 403)
        mock_save.assert_not_called()

    @patch("app.services.ai_reply._llm_chat")
    def test_member_cannot_draft_a_description(self, mock_llm):
        self._as("manager")
        res = self.client.post("/api/v1/onboarding/interview/draft",
                               json={"answers": [{"question_id": "what_you_sell", "answer": "Sarees"}]})
        self.assertEqual(res.status_code, 403)
        mock_llm.assert_not_called()

    @patch("app.routes.onboarding.get_setting", return_value=None)
    @patch("app.routes.onboarding.save_description")
    @patch("app.routes.onboarding.get_supabase")
    def test_owner_draft_over_the_word_limit_is_refused(self, mock_db, mock_save, _get):
        self._as("owner")
        too_long = " ".join(["word"] * (HARD_WORD_LIMIT + 1))
        res = self.client.post("/api/v1/onboarding/interview/apply", json={"business_description": too_long})
        self.assertEqual(res.status_code, 422)
        self.assertIn("1,000", res.json()["detail"])
        mock_save.assert_not_called()

    @patch("app.routes.onboarding.get_setting", return_value=None)
    @patch("app.routes.onboarding.save_description")
    @patch("app.routes.onboarding.get_supabase")
    def test_owner_draft_is_saved_with_a_version_row(self, mock_db, mock_save, _get):
        self._as("owner")
        res = self.client.post("/api/v1/onboarding/interview/apply", json={"business_description": "We sell sarees."})
        self.assertEqual(res.status_code, 200)
        mock_save.assert_called_once()
        _db, tenant, text, reason, user = mock_save.call_args.args
        self.assertEqual((tenant, text, reason, user), ("tenant-1", "We sell sarees.", "edit", "user-1"))

    @patch("app.routes.onboarding.get_setting", return_value=None)
    @patch("app.routes.onboarding.save_description")
    @patch("app.routes.onboarding.get_supabase")
    def test_owner_starter_is_saved_with_a_version_row(self, mock_db, mock_save, _get):
        mock_db.return_value = _starter_db()
        self._as("owner")
        res = self.client.post("/api/v1/onboarding/apply-starter", json={"key": "coaching"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(mock_save.call_args.args[1:4], ("tenant-1", "We coach students.", "edit"))


if __name__ == "__main__":
    unittest.main()
