"""
Tests for the per-client health behind `GET /api/v1/operator/alerts`:
`compute_fleet_health` (pure scoring) and the token rule in `_build_fleet_rows`,
run on the in-memory fake database through to the alert it produces.
"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Make app importable without a running server
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes.operator import _build_fleet_rows, compute_alerts, compute_fleet_health
from tests.fake_supabase import FakeSupabase


class ComputeFleetHealthTests(unittest.TestCase):
    def test_healthy_when_no_signals_fire(self):
        health = compute_fleet_health(
            ai_usage=10, near_cap=False, no_activity_14d=False
        )
        self.assertEqual(health, "healthy")

    def test_warning_when_near_cap(self):
        health = compute_fleet_health(
            ai_usage=85, near_cap=True, no_activity_14d=False
        )
        self.assertEqual(health, "warning")

    def test_warning_when_no_activity_14d(self):
        health = compute_fleet_health(
            ai_usage=5, near_cap=False, no_activity_14d=True
        )
        self.assertEqual(health, "warning")

    def test_critical_when_ai_usage_at_or_over_100(self):
        self.assertEqual(
            compute_fleet_health(ai_usage=100, near_cap=True, no_activity_14d=False),
            "critical",
        )
        self.assertEqual(
            compute_fleet_health(ai_usage=140, near_cap=True, no_activity_14d=False),
            "critical",
        )

    def test_critical_when_token_expired_even_with_low_usage(self):
        health = compute_fleet_health(
            ai_usage=0,
            near_cap=False,
            no_activity_14d=False,
            token_expired=True,
        )
        self.assertEqual(health, "critical")

    def test_critical_when_channel_unhealthy_even_with_low_usage(self):
        health = compute_fleet_health(
            ai_usage=0,
            near_cap=False,
            no_activity_14d=False,
            channel_unhealthy=True,
        )
        self.assertEqual(health, "critical")

    def test_critical_takes_priority_over_warning_signals(self):
        health = compute_fleet_health(
            ai_usage=100,
            near_cap=True,
            no_activity_14d=True,
            token_expired=True,
            channel_unhealthy=True,
        )
        self.assertEqual(health, "critical")

    def test_defaults_for_token_expired_and_channel_unhealthy_are_false(self):
        # Omitting the keyword-only deferred signals must not force critical.
        health = compute_fleet_health(ai_usage=50, near_cap=False, no_activity_14d=False)
        self.assertEqual(health, "healthy")


class TokenExpiredTests(unittest.TestCase):
    """Only a recent token_invalid incident means "expired". An empty token box is a channel
    that was never connected, or that the client disconnected."""

    def _client(self, *, features=("whatsapp", "telegram"), settings=None, incident_hours_ago=None, channel="whatsapp"):
        db = FakeSupabase()
        now = datetime.now(timezone.utc)
        db.add("tenants", id="t1", name="Acme Corp", enabled_features=list(features), status="active")
        db.add("messages", tenant_id="t1", direction="inbound", channel="whatsapp", created_at=now.isoformat())
        for key, value in (settings or {}).items():
            db.add("app_settings", tenant_id="t1", key=key, value=value)
        if incident_hours_ago is not None:
            db.add("incidents", tenant_id="t1", type="token_invalid", detail={"channel": channel},
                   created_at=(now - timedelta(hours=incident_hours_ago)).isoformat())
        row = _build_fleet_rows(db)[0]
        alerts = compute_alerts(fleet_rows=[row], scheduler_jobs=[], incidents=[], now=now)
        return row, [a["id"] for a in alerts]

    def assertQuiet(self, result):
        row, alert_ids = result
        self.assertFalse(row["token_expired"])
        self.assertEqual(row["health"], "healthy")
        self.assertEqual(alert_ids, [])

    def assertExpired(self, result):
        row, alert_ids = result
        self.assertTrue(row["token_expired"])
        self.assertEqual(row["health"], "critical")
        self.assertEqual(alert_ids, ["fleet:token_expired:t1"])

    def test_telegram_never_connected_is_not_expired(self):
        self.assertQuiet(self._client(settings={"meta_access_token": "tok", "telegram_bot_token": ""}))

    def test_no_channel_connected_is_not_expired(self):
        self.assertQuiet(self._client())

    def test_rejected_meta_token_is_critical(self):
        self.assertExpired(self._client(settings={"meta_access_token": "tok"}, incident_hours_ago=1))

    def test_rejected_telegram_token_is_critical(self):
        self.assertExpired(self._client(
            features=("telegram",), settings={"telegram_bot_token": "1:a"}, incident_hours_ago=1, channel="telegram"))

    def test_incident_older_than_48_hours_is_ignored(self):
        self.assertQuiet(self._client(
            settings={"meta_access_token": "tok", "telegram_bot_token": "1:a"}, incident_hours_ago=49))

    def test_client_without_messaging_is_never_expired(self):
        self.assertQuiet(self._client(features=("telecalling",), incident_hours_ago=1))


if __name__ == "__main__":
    unittest.main()
