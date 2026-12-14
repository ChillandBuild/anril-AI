"""GET /api/v1/operator/clients/{tenant_id}/modules: one status row per client dashboard module,
so the admin sees every module a client has (enabled, last activity, problem) in one place."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.system_admin import get_system_admin
from app.services import operator_modules

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
ALLOWED_KEYS = {"key", "label", "priority", "state", "last_activity", "problem"}


def _db_with_tenant(features):
    db = MagicMock()
    tenants = MagicMock()
    tenants.select.return_value.eq.return_value.maybe_single.return_value.execute.return_value = MagicMock(
        data={"id": "t1", "enabled_features": features} if features is not None else None
    )
    db.table.side_effect = lambda name: tenants
    return db


class OperatorModulesRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_modules_requires_system_admin(self):
        res = self.client.get("/api/v1/operator/clients/t1/modules")
        self.assertIn(res.status_code, (401, 403))

    @patch("app.routes.operator_modules.get_supabase")
    def test_modules_rejects_unknown_tenant(self, mock_db):
        app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
        mock_db.return_value = _db_with_tenant(None)
        res = self.client.get("/api/v1/operator/clients/nope/modules")
        self.assertEqual(res.status_code, 404)

    @patch("app.services.operator_modules._failed_sms_7d", return_value=0)
    @patch("app.services.operator_modules._latest_ts", return_value=None)
    @patch("app.routes.operator_modules.get_supabase")
    def test_modules_never_returns_secrets(self, mock_db, _ts, _sms):
        app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
        mock_db.return_value = _db_with_tenant(["whatsapp", "sms"])
        res = self.client.get("/api/v1/operator/clients/t1/modules")
        self.assertEqual(res.status_code, 200)
        rows = res.json()["modules"]
        self.assertGreater(len(rows), 10)
        for row in rows:
            self.assertEqual(set(row), ALLOWED_KEYS)


class OperatorModulesLogicTests(unittest.TestCase):
    def _row(self, rows, key):
        return next(r for r in rows if r["key"] == key)

    def test_registry_keys_are_unique_and_labelled(self):
        keys = [m.key for m in operator_modules.MODULES]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(m.label for m in operator_modules.MODULES))

    @patch("app.services.operator_modules._failed_sms_7d", return_value=0)
    @patch("app.services.operator_modules._latest_ts", return_value=None)
    def test_modules_reports_off_when_feature_off(self, _ts, _sms):
        rows = operator_modules.statuses(MagicMock(), "t1", ["whatsapp"], now=NOW)
        self.assertEqual(self._row(rows, "sms")["state"], "off")

    @patch("app.services.operator_modules._failed_sms_7d", return_value=0)
    @patch("app.services.operator_modules._latest_ts")
    def test_modules_active_idle_unused(self, mock_ts, _sms):
        def fake(_db, table, _col, _tid):
            if table == "bookings":
                return (NOW - timedelta(days=2)).isoformat()
            if table == "cash_expenses":
                return (NOW - timedelta(days=90)).isoformat()
            return None
        mock_ts.side_effect = fake
        rows = operator_modules.statuses(MagicMock(), "t1", ["whatsapp", "sms"], now=NOW)
        self.assertEqual(self._row(rows, "bookings")["state"], "active")
        self.assertEqual(self._row(rows, "expenses")["state"], "idle")
        self.assertEqual(self._row(rows, "meta-ads")["state"], "unused")

    @patch("app.services.operator_modules._failed_sms_7d", return_value=3)
    @patch("app.services.operator_modules._latest_ts", return_value=None)
    def test_modules_reports_problem_when_sms_failing(self, _ts, _sms):
        rows = operator_modules.statuses(MagicMock(), "t1", ["sms"], now=NOW)
        self.assertIn("3", self._row(rows, "sms")["problem"])

    @patch("app.services.operator_modules._failed_sms_7d", return_value=0)
    @patch("app.services.operator_modules._latest_ts", return_value=None)
    def test_module_without_activity_source_is_unchecked_not_unused(self, _ts, _sms):
        rows = operator_modules.statuses(MagicMock(), "t1", ["whatsapp"], now=NOW)
        self.assertEqual(self._row(rows, "reports")["state"], "unchecked")

    @patch("app.services.operator_modules._failed_sms_7d", return_value=0)
    @patch("app.services.operator_modules._latest_ts", side_effect=RuntimeError("db down"))
    def test_one_failing_lookup_does_not_break_the_list(self, _ts, _sms):
        rows = operator_modules.statuses(MagicMock(), "t1", ["whatsapp", "sms"], now=NOW)
        self.assertGreater(len(rows), 10)
        self.assertEqual(self._row(rows, "bookings")["state"], "unchecked")

    def _statuses(self, ts=None, features=("inbound_messaging", "outbound_leads", "templates"), sms=0, otp=0, meta=False):
        """statuses() with every lookup faked. ts: {table: datetime} of the latest activity."""
        ts = ts or {}
        latest = lambda _db, table, _col, _tid: ts[table].isoformat() if table in ts else None
        with patch("app.services.operator_modules._latest_ts", side_effect=latest), \
             patch("app.services.operator_modules._failed_sms_7d", return_value=sms), \
             patch("app.services.operator_modules._failed_otp_7d", return_value=otp), \
             patch("app.services.operator_modules._meta_ads_expired", return_value=meta):
            return operator_modules.statuses(MagicMock(), "t1", list(features), now=NOW)

    def test_reach_and_templates_have_a_real_status(self):
        rows = self._statuses({"broadcast_recipients": NOW - timedelta(days=1), "message_templates": NOW - timedelta(days=60)})
        self.assertEqual(self._row(rows, "reach")["state"], "active")
        self.assertEqual(self._row(rows, "templates")["state"], "idle")
        self.assertEqual(self._row(self._statuses(), "reach")["state"], "unused")

    def test_reach_counts_a_broadcast_that_never_got_recipients(self):
        rows = self._statuses({"scheduled_broadcasts": NOW - timedelta(days=45)})
        self.assertEqual(self._row(rows, "reach")["state"], "idle")

    def test_brain_uses_the_newest_of_teaching_and_handovers(self):
        rows = self._statuses({"ai_teach_items": NOW - timedelta(days=90), "chat_handovers": NOW - timedelta(days=2)})
        brain = self._row(rows, "brain")
        self.assertEqual(brain["state"], "active")
        self.assertEqual(brain["last_activity"], (NOW - timedelta(days=2)).isoformat())

    def test_brain_with_neither_is_unchecked_because_it_also_scores_without_a_record(self):
        self.assertEqual(self._row(self._statuses(), "brain")["state"], "unchecked")

    def test_otp_and_meta_ads_problems(self):
        rows = self._statuses(otp=4, meta=True)
        self.assertIn("4 OTP", self._row(rows, "otp")["problem"])
        self.assertIn("expired", self._row(rows, "meta-ads")["problem"])
        quiet = self._statuses()
        self.assertTrue(all(r["problem"] is None for r in quiet))

    def test_meta_ads_expired_flag_is_ignored_once_disconnected(self):
        def db_with(values):
            db = MagicMock()
            db.table.return_value.select.return_value.eq.return_value.in_.return_value.execute.return_value = MagicMock(
                data=[{"key": k, "value": v} for k, v in values.items()])
            return db
        expired = operator_modules._meta_ads_expired
        self.assertTrue(expired(db_with({"meta_ads_access_token": "x", "meta_ads_token_expired": "1"}), "t1"))
        self.assertFalse(expired(db_with({"meta_ads_token_expired": "1"}), "t1"))
        self.assertFalse(expired(db_with({"meta_ads_access_token": "x", "meta_ads_token_expired": ""}), "t1"))

    def test_a_failing_problem_lookup_does_not_break_the_list(self):
        with patch("app.services.operator_modules._latest_ts", return_value=None), \
             patch("app.services.operator_modules._failed_sms_7d", side_effect=RuntimeError("db down")), \
             patch("app.services.operator_modules._failed_otp_7d", side_effect=RuntimeError("db down")), \
             patch("app.services.operator_modules._meta_ads_expired", side_effect=RuntimeError("db down")):
            rows = operator_modules.statuses(MagicMock(), "t1", ["sms"], now=NOW)
        self.assertTrue(all(r["problem"] is None for r in rows))


if __name__ == "__main__":
    unittest.main()
