"""Reports > Customers wave 5: warm/cold, why they didn't buy, gone quiet."""
from datetime import datetime, timedelta, timezone

import pytest

from reports_seed import PERIOD, T1, T2, at, seed
from fake_supabase import FakeSupabase
from app.services import lost_reasons, reports_customers, reports_people
from app.services.reports_common import Flags

ALL = Flags(True, True)
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
COMMON = lost_reasons.COMMON
REAL_ESTATE = lost_reasons.BY_KIND["real_estate"]


def test_reason_group():
    g = reports_customers.reason_group
    assert g("Price too high · said next month", COMMON) == "Price too high"
    assert g("price too high", COMMON) == "Price too high"
    assert g("Budget too high", REAL_ESTATE) == "Budget too high"
    assert g("Budget too high", COMMON) == "Other"
    assert g("", COMMON) == "Other" and g(None, COMMON) == "Other"
    assert g("he was rude about it", COMMON) == "Other"


def test_warm_cold_numbers():
    d = seed(FakeSupabase())
    numbers, _ = reports_customers.compute(d, T1, PERIOD, ALL)
    assert numbers["warm"] == 1 and numbers["cold"] == 1  # L2 warm, L4 cold (L6 is an uploaded list, L5 is before the days)


def test_lost_reasons_and_people_match():
    d = seed(FakeSupabase())
    d.tables["leads"][0].update(lost_at=at(12), lost_reason="Price too high · later")
    d.tables["leads"][1].update(lost_at=at(12), lost_reason="price too high")
    d.tables["leads"][2].update(lost_at=at(13), lost_reason="strange typed words")
    d.tables["leads"][3].update(lost_at=at(1), lost_reason="Price too high")  # outside the days
    d.add("leads", id="LD", tenant_id=T1, source="whatsapp", lost_at=at(12), lost_reason="Price too high", deleted_at=at(12))
    rows = reports_customers.lost_reasons(d, T1, PERIOD)
    assert rows[0] == {"reason": "Price too high", "count": 2} and rows[-1] == {"reason": "Other", "count": 1}
    _, extras = reports_customers.compute(d, T1, PERIOD, ALL)
    assert extras["lost_reasons"][0]["people"] == {"metric": "lost_reason", "id": "Price too high"}
    ppl = reports_people.people(d, T1, "lost_reason", PERIOD, "Price too high")
    assert len(ppl) == 2


def buyer(d, lid, *days_ago, tenant=T1, **lead):
    d.add("leads", id=lid, tenant_id=tenant, name=lid, phone=f"9190{lid}", source="whatsapp", **lead)
    for n, ago in enumerate(days_ago):
        d.add("deals", id=f"{lid}-{n}", tenant_id=tenant, stage="won", lead_id=lid, total_paise=100,
              won_at=(NOW - timedelta(days=ago)).isoformat())


def test_quiet_buyers():
    d = FakeSupabase()
    buyer(d, "A59", 59)
    buyer(d, "B61", 61)
    buyer(d, "C74", 74, 64)  # oldest first
    buyer(d, "D", 61, 10)  # later order -> not quiet
    buyer(d, "E", 90)
    buyer(d, "F", 90, opted_out=True)
    buyer(d, "G", 90, archived_at=at(1))
    buyer(d, "H", 90, deleted_at=at(1))
    buyer(d, "I", 90, blocked_at=at(1))
    buyer(d, "X", 90, tenant=T2)
    d.add("customer_feedback", tenant_id=T1, lead_id="E", stars=2, status="answered")
    assert reports_customers.quiet_buyers(d, T1, NOW) == ["C74", "B61"]


def test_gone_quiet_extras_and_people(monkeypatch):
    d = FakeSupabase()
    buyer(d, "B61", 74)
    monkeypatch.setattr(reports_customers, "_now", lambda: NOW)
    monkeypatch.setattr(reports_people, "_now", lambda: NOW)
    _, extras = reports_customers.compute(d, T1, PERIOD, ALL)
    assert extras["gone_quiet"] == {"count": 1, "people": {"metric": "gone_quiet"}}
    rows = reports_people.people(d, T1, "gone_quiet", PERIOD)
    assert rows[0]["lead_id"] == "B61" and rows[0]["detail"] == "Last bought 74 days ago"


def test_warm_cold_people_match_counts():
    d = seed(FakeSupabase())
    numbers, _ = reports_customers.compute(d, T1, PERIOD, ALL)
    assert len(reports_people.people(d, T1, "warm", PERIOD)) == numbers["warm"]
    assert len(reports_people.people(d, T1, "cold", PERIOD)) == numbers["cold"]
