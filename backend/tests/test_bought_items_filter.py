"""Broadcast / Customers filter "Bought these items in the last N days" (docs/plans/offers.md D6): one
database filter on the person's won orders, never an id list in the URL."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.main import app
from tests.fake_supabase import FakeSupabase
from tests.test_customer_groups import OWNER, U, _lead

NOW = datetime.now(timezone.utc)
SAREE, KURTI = U("saree"), U("kurti")


def ago(days):
    return (NOW - timedelta(days=days)).isoformat()


@pytest.fixture
def client():
    db = FakeSupabase()
    for name in ("A", "B", "C", "D"):
        _lead(db, U(name))
    _lead(db, U("other"), tenant_id="tenant-2")
    deal = lambda i, lead, stage, items, won_at, tenant="tenant-1": db.rows("deals").append(
        {"id": f"d{i}", "tenant_id": tenant, "lead_id": lead, "stage": stage, "item_ids": items, "won_at": won_at,
         "total_paise": 100})
    deal(1, U("A"), "won", [SAREE], ago(10))           # saree, 10 days ago
    deal(2, U("B"), "won", [KURTI, SAREE], ago(100))   # saree, 100 days ago
    deal(3, U("C"), "awaiting_payment", [SAREE], None)  # never paid
    deal(4, U("D"), "won", [KURTI], ago(5))            # kurti only
    deal(5, U("other"), "won", [SAREE], ago(1), tenant="tenant-2")
    app.dependency_overrides[get_tenant_and_role] = lambda: OWNER
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
    with patch("app.routes.leads.get_supabase", return_value=db):
        yield TestClient(app)
    app.dependency_overrides.clear()


def ids(client, **params):
    return sorted(r["id"] for r in client.get("/api/v1/leads/", params=params).json()["data"])


def test_bought_these_items_at_any_time(client):
    assert ids(client, bought_item_ids=[SAREE]) == sorted([U("A"), U("B")])
    assert ids(client, bought_item_ids=[SAREE, KURTI]) == sorted([U("A"), U("B"), U("D")])


def test_bought_these_items_in_the_last_n_days(client):
    assert ids(client, bought_item_ids=[SAREE], bought_within_days=30) == [U("A")]


def test_bought_anything_in_the_last_n_days(client):
    assert ids(client, bought_within_days=30) == sorted([U("A"), U("D")])


@pytest.mark.parametrize("params", [{"bought_within_days": 0}, {"bought_within_days": 731},
                                    {"bought_item_ids": ["not-a-uuid"]}])
def test_bad_values_are_refused(client, params):
    assert client.get("/api/v1/leads/", params=params).status_code == 422


# ── a Customers group that fills itself: the way a broadcast reaches past buyers ──

from app.routes.leads import LeadFilters  # noqa: E402
from app.services import group_rules  # noqa: E402


def test_a_group_rule_keeps_bought_items_and_days():
    rule = group_rules.GroupRule(bought_item_ids=[SAREE, SAREE], bought_within_days=30).as_dict()
    assert rule == {"bought_item_ids": [SAREE], "bought_within_days": 30}
    f = group_rules.apply_rule(LeadFilters(), rule)
    assert [str(i) for i in f.bought_item_ids] == [SAREE] and f.bought_within_days == 30
    assert group_rules.describe(rule) == "bought 1 picked item · bought in the last 30 days"


@pytest.mark.parametrize("bad", [{"bought_item_ids": ["nope"]}, {"bought_within_days": 0},
                                 {"bought_item_ids": [U(str(i)) for i in range(51)]}])
def test_a_bad_bought_rule_is_refused(bad):
    with pytest.raises(ValueError):
        group_rules.GroupRule(**bad)

