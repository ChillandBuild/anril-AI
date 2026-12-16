"""GET /api/v1/operator/attention: everything waiting on an admin, most urgent first."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.system_admin import get_system_admin
from app.services import operator_attention as att

ALLOWED_ITEM_KEYS = {"kind", "severity", "title", "detail", "tenant_id", "tenant_name", "created_at", "href"}

ALERTS = [
    {"id": "a1", "severity": "warning", "title": "Near AI cap", "detail": "Acme near cap", "tenant_id": "t1", "href": "/operator/client/t1"},
    {"id": "a2", "severity": "critical", "title": "Messaging token expired", "detail": "Beta token expired", "tenant_id": "t2", "href": "/operator/client/t2"},
]
SUBS = [
    {"id": "s-new", "tenant_id": "t3", "tenant_name": "Gamma", "submitted_at": "2026-12-12T10:00:00+00:00"},
    {"id": "s-old", "tenant_id": "t4", "tenant_name": "Delta", "submitted_at": "2026-12-10T10:00:00+00:00"},
]
PW = [{"id": "p1", "identifier": "a@b.c", "business_name": "Eps", "created_at": "2026-12-11T10:00:00+00:00", "message_body_never": "x"}]
SMS = [{"id": "c1", "tenant_id": "t5", "tenant_name": "Zeta", "created_at": "2026-12-11T09:00:00+00:00"}]
SETUP = [{"id": "h1", "tenant_id": "t6", "tenant_name": "Eta", "kind": "catalogue", "created_at": "2026-12-11T08:00:00+00:00"}]


class BuildTests(unittest.TestCase):
    def build(self, **over):
        args = dict(alerts=ALERTS, subscription_requests=SUBS, password_help=PW, sms_credits=SMS, setup_help=SETUP)
        args.update(over)
        return att.build_attention(**args)

    def test_requests_link_to_the_page_where_they_are_acted_on(self):
        hrefs = {i["kind"]: i["href"] for i in self.build()["items"] if i["kind"] != "alert"}
        self.assertEqual(hrefs["sms_credits"], "/operator/attention#sms-credits")
        self.assertEqual(hrefs["setup_help"], "/operator/clients")
        self.assertEqual(hrefs["subscription_request"], "/operator/subscription-requests")
        self.assertEqual(hrefs["password_help"], "/operator/password-help")

    def test_attention_counts_each_source(self):
        counts = self.build()["counts"]
        self.assertEqual(counts, {
            "alerts_critical": 1, "alerts_warning": 1, "subscription_requests": 2,
            "password_help": 1, "sms_credits": 1, "setup_help": 1,
        })

    def test_attention_orders_critical_before_requests_before_warnings(self):
        kinds = [(i["kind"], i["severity"]) for i in self.build()["items"]]
        self.assertEqual(kinds[0], ("alert", "critical"))
        self.assertEqual(kinds[-1], ("alert", "warning"))
        middle = [k for k, _ in kinds[1:-1]]
        self.assertTrue(all(k != "alert" for k in middle))

    def test_requests_oldest_first(self):
        subs = [i for i in self.build()["items"] if i["kind"] == "subscription_request"]
        self.assertEqual([i["tenant_name"] for i in subs], ["Delta", "Gamma"])

    def test_attention_returns_no_secrets_or_message_text(self):
        for item in self.build()["items"]:
            self.assertEqual(set(item), ALLOWED_ITEM_KEYS)

    def test_empty_everything_is_zero(self):
        out = self.build(alerts=[], subscription_requests=[], password_help=[], sms_credits=[], setup_help=[])
        self.assertEqual(out["items"], [])
        self.assertEqual(sum(out["counts"].values()), 0)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_attention_requires_system_admin(self):
        self.assertIn(self.client.get("/api/v1/operator/attention").status_code, (401, 403))

    @patch("app.services.operator_attention._fetch_setup_help", side_effect=RuntimeError("down"))
    @patch("app.services.operator_attention._fetch_sms_credits", return_value=SMS)
    @patch("app.services.operator_attention._fetch_password_help", return_value=PW)
    @patch("app.services.operator_attention._fetch_subscription_requests", return_value=SUBS)
    @patch("app.services.operator_attention._fetch_alerts", return_value=ALERTS)
    def test_attention_survives_one_source_failing(self, *_):
        app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
        res = self.client.get("/api/v1/operator/attention")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["counts"]["setup_help"], 0)
        self.assertEqual(body["counts"]["subscription_requests"], 2)


if __name__ == "__main__":
    unittest.main()
