"""Reports > Overview "Right now" highlights (wave 5): who sees what, and the bookings-today count."""
import json
from datetime import datetime, timezone

import pytest

from reports_seed import PERIOD, T1, T2, MissingTables, at, seed, seed_money
from fake_supabase import FakeSupabase
from app.services import reports_data, reports_overview
from app.services.reports_common import Flags

ALL, ORDERS_ONLY, NONE = Flags(True, True), Flags(True, False), Flags(False, False)
NOW = datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc)
TEN_AM_IST = datetime(2026, 10, 16, 4, 30, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def no_held(monkeypatch):
    monkeypatch.setattr("app.services.deals_reports.held_quantities", lambda *a, **k: {})


@pytest.fixture
def db():
    d = seed_money(seed(FakeSupabase()))
    d.add("bookings", tenant_id=T1, status="booked", start_at="2026-10-16T12:30:00+00:00", booking_date="2026-10-16")
    return d


def keys(out):
    return {h["key"] for h in out["highlights"]}


def test_orders_viewer_sees_all_four(db):
    out = reports_overview.report(db, T1, PERIOD, False, ALL, now=TEN_AM_IST)
    assert keys(out) == {"top_seller", "money_back", "orders_waiting", "bookings_today"}
    by = {h["key"]: h for h in out["highlights"]}
    assert by["top_seller"]["value"] == "Rice 5kg" and by["top_seller"]["sales_paise"] == 118_000
    assert by["orders_waiting"]["value"] == 1 and by["orders_waiting"]["to_collect_paise"] == 20_000
    assert by["bookings_today"]["value"] == 1 and by["bookings_today"]["href"] == "/dashboard/bookings"
    assert by["money_back"]["kind"] == "ratio"


def test_analytics_only_login_has_no_money(db):
    out = reports_overview.report(db, T1, PERIOD, True, NONE, now=TEN_AM_IST)
    assert keys(out) == {"orders_waiting", "bookings_today"}
    text = json.dumps(out["highlights"])
    assert "_paise" not in text and "money_back" not in text and "top_seller" not in text
    assert "top_seller" not in out


def test_no_ad_spend_means_no_money_back(db):
    db.tables["ad_insights_daily"] = []
    db.tables["google_ads_spend"] = []
    out = reports_overview.report(db, T1, PERIOD, False, ALL, now=TEN_AM_IST)
    assert "money_back" not in keys(out)


def test_compare_carries_before_on_money_back(db):
    out = reports_overview.report(db, T1, PERIOD, True, ALL, now=TEN_AM_IST)
    assert "before" in next(h for h in out["highlights"] if h["key"] == "money_back")


def test_bookings_still_today_window():
    d = FakeSupabase()
    d.add("bookings", tenant_id=T1, status="booked", start_at="2026-10-16T03:30:00+00:00")  # 09:00 IST, already past
    d.add("bookings", tenant_id=T1, status="booked", start_at="2026-10-16T12:30:00+00:00")  # 18:00 IST
    d.add("bookings", tenant_id=T1, status="booked", start_at="2026-10-17T04:00:00+00:00")  # tomorrow
    d.add("bookings", tenant_id=T1, status="cancelled", start_at="2026-10-16T10:00:00+00:00")
    d.add("bookings", tenant_id=T2, status="booked", start_at="2026-10-16T10:00:00+00:00")
    assert reports_data.bookings_still_today(d, T1, TEN_AM_IST) == 1


def test_bookings_none_when_table_missing():
    assert reports_data.bookings_still_today(MissingTables("bookings"), T1, NOW) is None


def test_waiting_for_payment_read_once(db, monkeypatch):
    calls = []
    real = reports_overview.waiting_for_payment
    monkeypatch.setattr(reports_overview, "waiting_for_payment", lambda *a, **k: calls.append(1) or real(*a, **k))
    reports_overview.report(db, T1, PERIOD, False, ALL, now=NOW)
    assert len(calls) == 1
