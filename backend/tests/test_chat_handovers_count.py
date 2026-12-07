"""Tests for GET /api/v1/chat-handovers/count -- the dashboard 'Escalations'
KPI (today_only=true) and the sidebar/conversations-page backlog badge
(today_only omitted, must keep counting the full pending queue)."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role


class ChatHandoverCountTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_and_role] = lambda: {
            "tenant_id": "tenant-1", "role": "owner", "permissions": [],
        }

    def tearDown(self):
        app.dependency_overrides.clear()

    def _mock_db(self, mock_get_db, count):
        db = MagicMock()
        tbl = MagicMock()
        base_chain = tbl.select.return_value.eq.return_value.eq.return_value
        base_chain.execute.return_value = MagicMock(count=count)
        base_chain.gte.return_value.execute.return_value = MagicMock(count=count)
        db.table.return_value = tbl
        mock_get_db.return_value = db
        return tbl, base_chain

    @patch("app.routes.chat_handovers.get_supabase")
    def test_default_counts_the_full_pending_backlog_without_a_date_filter(self, mock_get_db):
        tbl, base_chain = self._mock_db(mock_get_db, count=4)

        res = self.client.get("/api/v1/chat-handovers/count")

        self.assertEqual(res.json(), {"count": 4})
        base_chain.gte.assert_not_called()

    @patch("app.routes.chat_handovers.get_supabase")
    def test_today_only_filters_on_opened_at_since_ist_midnight(self, mock_get_db):
        tbl, base_chain = self._mock_db(mock_get_db, count=1)

        res = self.client.get("/api/v1/chat-handovers/count?today_only=true")

        self.assertEqual(res.json(), {"count": 1})
        base_chain.gte.assert_called_once()
        args, _ = base_chain.gte.call_args
        self.assertEqual(args[0], "opened_at")
        cutoff = datetime.fromisoformat(args[1])
        now = datetime.now(timezone.utc)
        # Cutoff is IST midnight expressed in UTC -- always in the past and
        # never more than 24h ago (a fresh IST midnight rolls over daily).
        self.assertLess(cutoff, now)
        self.assertGreater(cutoff, now - timedelta(hours=24))


class ChatHandoverListPagingTests(unittest.TestCase):
    """The Chats "Needs you" tab must be able to list EVERY pending handover
    (one tenant had 104 on 2026-12-06), not just the newest 50, and must get the
    full total from the server so the tab never shows the loaded-list length."""

    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_and_role] = lambda: {
            "tenant_id": "tenant-1", "role": "caller", "permissions": ["conversations.view"],
        }

    def tearDown(self):
        app.dependency_overrides.clear()

    def _mock_db(self, mock_get_db, rows, total):
        db = MagicMock()
        tbl = MagicMock()
        ordered = tbl.select.return_value.eq.return_value.eq.return_value.order.return_value
        ordered.range.return_value.execute.return_value = MagicMock(data=rows, count=total)
        db.table.return_value = tbl
        mock_get_db.return_value = db
        return tbl, ordered

    @patch("app.routes.chat_handovers.get_supabase")
    def test_list_pages_past_50_and_returns_the_full_total(self, mock_get_db):
        rows = [{"id": f"h{i}", "lead_id": f"l{i}", "assigned_to": None} for i in range(10)]
        tbl, ordered = self._mock_db(mock_get_db, rows, total=60)

        res = self.client.get("/api/v1/chat-handovers/?limit=50&offset=50")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["total"], 60)
        self.assertEqual(len(body["data"]), 10)
        ordered.range.assert_called_once_with(50, 99)
        _, kwargs = tbl.select.call_args
        self.assertEqual(kwargs.get("count"), "exact")

    @patch("app.routes.chat_handovers.get_supabase")
    def test_list_defaults_to_first_50(self, mock_get_db):
        tbl, ordered = self._mock_db(mock_get_db, [], total=0)

        res = self.client.get("/api/v1/chat-handovers/")

        self.assertEqual(res.json(), {"data": [], "total": 0})
        ordered.range.assert_called_once_with(0, 49)

    @patch("app.routes.chat_handovers.get_supabase")
    def test_list_rejects_limit_over_100(self, mock_get_db):
        self._mock_db(mock_get_db, [], total=0)
        res = self.client.get("/api/v1/chat-handovers/?limit=500")
        self.assertEqual(res.status_code, 422)

    @patch("app.routes.chat_handovers.get_supabase")
    def test_list_failure_is_an_error_not_an_empty_page(self, mock_get_db):
        tbl, ordered = self._mock_db(mock_get_db, [], total=0)
        ordered.range.return_value.execute.side_effect = RuntimeError("HTTP/2 reset")
        res = self.client.get("/api/v1/chat-handovers/")
        self.assertEqual(res.status_code, 503)

    @patch("app.routes.chat_handovers.get_supabase")
    def test_caller_sees_every_pending_handover_not_only_their_own(self, mock_get_db):
        """Shared pool (Prem, 2026-12-06): everyone with conversations.view sees all."""
        rows = [
            {"id": "a", "lead_id": "la", "assigned_to": None},
            {"id": "b", "lead_id": "lb", "assigned_to": "caller-other"},
        ]
        tbl, ordered = self._mock_db(mock_get_db, rows, total=2)
        res = self.client.get("/api/v1/chat-handovers/")
        self.assertEqual([h["id"] for h in res.json()["data"]], ["a", "b"])
        eq_calls = [c.args for c in tbl.select.return_value.eq.call_args_list]
        self.assertNotIn("assigned_to", [a[0] for a in eq_calls])


if __name__ == "__main__":
    unittest.main()
