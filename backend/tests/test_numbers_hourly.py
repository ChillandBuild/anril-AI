"""The Numbers page's hour-by-hour chart: who counts toward Meta's limit, by the hour they stop counting."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.routes import numbers as number_routes
from app.services.outbound_router import load_hourly
from tests.fake_supabase import FakeSupabase

T = "t1"
MAIN, BACKUP = ("11111111-1111-4111-8111-11111111111" + c for c in "12")


def _rpc_rows(_params):
    return [
        {"phone_number_id": None, "hours_ago": 0, "recipients": 4},
        {"phone_number_id": None, "hours_ago": 23, "recipients": 2},
        {"phone_number_id": MAIN, "hours_ago": 0, "recipients": 3},
        {"phone_number_id": BACKUP, "hours_ago": 5, "recipients": 1},
    ]


class LoadHourlyTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.rpc_handlers = {"messaging_limit_hourly": _rpc_rows}

    def test_load_hourly_puts_oldest_hour_first(self):
        h = load_hourly(self.db, T)
        self.assertEqual(len(h.total), 24)
        self.assertEqual(h.total[23], 4)  # sent in the last hour: the newest slot
        self.assertEqual(h.total[0], 2)   # sent 23 h ago: the oldest slot, next to free up
        self.assertEqual(sum(h.total), 6)

    def test_load_hourly_splits_per_number(self):
        h = load_hourly(self.db, T)
        self.assertEqual(h.per_number[MAIN][23], 3)
        self.assertEqual(h.per_number[BACKUP][18], 1)
        self.assertEqual(sum(h.per_number[BACKUP]), 1)

    def test_load_hourly_ignores_hours_outside_the_window(self):
        self.db.rpc_handlers = {"messaging_limit_hourly": lambda _p: [
            {"phone_number_id": None, "hours_ago": 24, "recipients": 9},
            {"phone_number_id": None, "hours_ago": -1, "recipients": 9},
        ]}
        self.assertEqual(sum(load_hourly(self.db, T).total), 0)


class PoolResponseTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.rpc_handlers = {
            "messaging_limit_hourly": _rpc_rows,
            "messaging_limit_usage": lambda _p: [{"phone_number_id": None, "recipients": 6, "first_sent_at": None}],
        }
        for nid, role in ((MAIN, "primary"), (BACKUP, "standby")):
            self.db.add("phone_numbers", id=nid, tenant_id=T, role=role, status="active", meta_phone_number_id=nid[-2:],
                        meta_status="CONNECTED", paused_outbound=False, quality_rating="green")
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
        app.dependency_overrides[get_tenant_id] = lambda: T
        app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": T, "role": "owner", "user_id": "u1", "permissions": []}
        self.db.add("app_settings", tenant_id=T, key="meta_business_portfolio_name", value="Astro Tamil")
        for target, value in (("get_supabase", self.db), ("get_unlocked_number_ids", {MAIN, BACKUP})):
            p = patch.object(number_routes, target, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_pool_response_has_hourly_and_portfolio_name(self):
        res = self.client.get("/api/v1/numbers/")
        self.assertEqual(res.status_code, 200, res.text)
        pool = res.json()["numbers_pool"]
        self.assertEqual(pool["portfolio_name"], "Astro Tamil")
        self.assertEqual(pool["hourly"]["total"][23], 4)
        self.assertEqual(pool["hourly"]["per_number"][MAIN][23], 3)

    def test_pool_counts_come_from_the_one_hourly_call(self):
        del self.db.rpc_handlers["messaging_limit_usage"]  # one database call per page load, not two
        body = self.client.get("/api/v1/numbers/").json()
        self.assertEqual(body["numbers_pool"]["meta_sent_24h"], 6)
        sent = {r["id"]: r["health"]["sent_24h"] for r in body["data"]}
        self.assertEqual(sent, {MAIN: 3, BACKUP: 1})

    def test_pool_response_survives_hourly_failure(self):
        with patch.object(number_routes, "load_hourly", side_effect=Exception("no rpc")):
            res = self.client.get("/api/v1/numbers/")
        self.assertEqual(res.status_code, 200, res.text)
        pool = res.json()["numbers_pool"]
        self.assertEqual(pool["meta_sent_24h"], 6)  # the plain 24h count still shows
        hourly = pool["hourly"]
        self.assertEqual(hourly["total"], [0] * 24)
        self.assertEqual(hourly["per_number"], {})


if __name__ == "__main__":
    unittest.main()
