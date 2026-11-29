"""v9.2 wave 4 task 4: Results compare with the period before, Interested count, late callbacks, This month."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from unittest.mock import patch

from app.services import call_iq_reports as svc
from app.services import callback_stats as cs
from fake_supabase import FakeSupabase

T1 = str(uuid.UUID(int=1))
IST = timedelta(hours=5, minutes=30)
NOW = datetime(2026, 11, 22, 7, 0, tzinfo=timezone.utc)  # 12:30 PM IST, 22 Nov
TODAY = "2026-11-22T05:00:00+00:00"
YESTERDAY = "2026-11-21T05:00:00+00:00"
EARLIER_THIS_MONTH = "2026-11-03T05:00:00+00:00"
LAST_MONTH_SAME_RANGE = "2026-10-20T05:00:00+00:00"   # inside 1-22 Oct
LAST_MONTH_AFTER_RANGE = "2026-10-28T05:00:00+00:00"  # past 22 Oct: not compared


def ist(y, m, d):
    """Midnight IST of a date as an ISO string (what the bounds return)."""
    return (datetime(y, m, d, tzinfo=timezone.utc) - IST).isoformat()


def ctx(role="owner", perms=()):
    return {"tenant_id": T1, "role": role, "user_id": "u", "caller_id": None, "permissions": list(perms)}


def caller(db, name, **fields):
    return db.add("callers", tenant_id=T1, name=name, active=True, **fields)["id"]


def call(db, cid, at, outcome=None, manual="connected"):
    db.add("call_logs", tenant_id=T1, caller_id=cid, status="completed", manual_status=manual, created_at=at, outcome=outcome)


# -- bounds -------------------------------------------------------------------


def test_previous_today_is_yesterday_by_this_time():
    # 12:30 PM IST on 22 Nov compares with 21 Nov from midnight up to 12:30 PM IST.
    assert svc.previous_bounds("today", NOW) == (ist(2026, 11, 21), "2026-11-21T07:00:00+00:00")


def test_previous_today_leaves_out_yesterday_after_this_time():
    db = FakeSupabase()
    a, _ = seed(db)
    call(db, a, "2026-11-21T08:00:00+00:00", "interested_booked")  # 1:30 PM IST yesterday: after "now"
    out = svc.results(db, ctx(), "today", NOW)
    assert out["previous"]["calls"] == 2


def test_previous_7d_and_30d_are_the_same_days_just_before():
    assert svc.previous_bounds("7d", NOW) == (ist(2026, 11, 9), ist(2026, 11, 16))
    assert svc.previous_bounds("30d", NOW) == (ist(2026, 9, 24), ist(2026, 10, 24))


def test_month_bounds_start_on_the_first_in_india():
    assert svc.period_bounds("month", svc.RESULT_DAYS, NOW) == (ist(2026, 11, 1), ist(2026, 11, 23))


def test_previous_month_runs_to_the_same_day_of_month():
    assert svc.previous_bounds("month", NOW) == (ist(2026, 10, 1), ist(2026, 10, 23))


def test_previous_month_from_31_march_is_1_to_28_february():
    now = datetime(2026, 3, 31, 7, 0, tzinfo=timezone.utc)
    assert svc.previous_bounds("month", now) == (ist(2026, 2, 1), ist(2026, 3, 1))


def test_previous_month_from_31_march_in_a_leap_year_is_1_to_29_february():
    now = datetime(2028, 3, 31, 7, 0, tzinfo=timezone.utc)
    assert svc.previous_bounds("month", now) == (ist(2028, 2, 1), ist(2028, 3, 1))


def test_previous_month_in_january_is_december():
    now = datetime(2026, 1, 10, 7, 0, tzinfo=timezone.utc)
    assert svc.previous_bounds("month", now) == (ist(2025, 12, 1), ist(2025, 12, 11))


def test_previous_unknown_period_is_none():
    assert svc.previous_bounds("yearly", NOW) is None


# -- results ------------------------------------------------------------------


def seed(db):
    a = caller(db, "Anitha", user_id="u-anitha")
    b = caller(db, "Bala", user_id="u-bala")
    call(db, a, TODAY, "interested_booked")
    call(db, a, TODAY, "interested_needs_time")
    call(db, a, TODAY, "not_interested")
    call(db, b, TODAY, None, manual="not_reachable")
    call(db, a, YESTERDAY, "interested_booked")
    call(db, b, YESTERDAY, None)
    db.add("bookings", tenant_id=T1, status="booked", created_by="u-anitha", source="phone", created_at=TODAY)
    db.add("bookings", tenant_id=T1, status="booked", created_by="u-anitha", source="phone", created_at=YESTERDAY)
    db.add("bookings", tenant_id=T1, status="booked", created_by="u-bala", source="phone", created_at=YESTERDAY)
    db.add("deals", tenant_id=T1, stage="won", sold_by=a, won_at=TODAY, total_paise=50000, gst_paise=0)
    db.add("deals", tenant_id=T1, stage="won", sold_by=a, won_at=YESTERDAY, total_paise=70000, gst_paise=10000)
    return a, b


def test_interested_counted_per_person_and_in_total():
    db = FakeSupabase()
    seed(db)
    out = svc.results(db, ctx(), "today", NOW)
    rows = {r["name"]: r for r in out["callers"]}
    assert rows["Anitha"]["interested"] == 2 and rows["Bala"]["interested"] == 0
    assert out["totals"]["interested"] == 2


def test_previous_totals_come_from_the_day_before():
    db = FakeSupabase()
    seed(db)
    out = svc.results(db, ctx(), "today", NOW)
    assert out["previous"] == {"calls": 2, "connected": 2, "visits": 2, "orders": 1, "interested": 1, "revenue_paise": 60000}


def test_previous_for_this_month_stops_at_the_same_day_of_last_month():
    db = FakeSupabase()
    a, _ = seed(db)
    call(db, a, EARLIER_THIS_MONTH, "interested_booked")
    call(db, a, LAST_MONTH_SAME_RANGE, "interested_booked")
    call(db, a, LAST_MONTH_AFTER_RANGE, "interested_booked")  # after 22 Oct: left out
    out = svc.results(db, ctx(), "month", NOW)
    assert out["totals"]["calls"] == 7  # 4 today + 2 yesterday + 1 on 3 Nov
    assert out["previous"]["calls"] == 1 and out["previous"]["interested"] == 1


def test_previous_has_no_money_without_deals_view():
    db = FakeSupabase()
    seed(db)
    out = svc.results(db, ctx("caller", ["team.view"]), "today", NOW)
    assert "revenue_paise" not in out["previous"] and "revenue_paise" not in out["totals"]
    assert all("revenue_paise" not in r for r in out["callers"])
    assert out["previous"]["orders"] == 1
    with_money = svc.results(db, ctx("caller", ["team.view", "deals.view"]), "today", NOW)
    assert with_money["previous"]["revenue_paise"] == 60000


def test_empty_results_have_zero_previous_and_callbacks():
    out = svc.results(FakeSupabase(), ctx(), "today", NOW)
    assert out["totals"]["interested"] == 0
    assert out["previous"] == {"calls": 0, "connected": 0, "visits": 0, "orders": 0, "interested": 0, "revenue_paise": 0}
    assert out["callbacks"] == {"late": 0, "total": 0}


def test_callbacks_lookup_failure_is_none_not_zero():
    with patch.object(svc, "callbacks_in", side_effect=RuntimeError("db blip")):
        out = svc.results(FakeSupabase(), ctx(), "today", NOW)
    assert out["callbacks"] is None


def test_callbacks_late_of_total_in_the_period():
    db = FakeSupabase()
    caller(db, "Anitha")
    db.add("leads", id="l1", tenant_id=T1, assigned_to="c1")
    kept = db.add("follow_up_jobs", tenant_id=T1, lead_id="l1", cadence="callback", status="sent", scheduled_for=(NOW - timedelta(hours=3)).isoformat())
    db.add("follow_up_jobs", tenant_id=T1, lead_id="l1", cadence="callback", status="pending", scheduled_for=(NOW - timedelta(hours=2)).isoformat())
    db.add("follow_up_jobs", tenant_id=T1, lead_id="l1", cadence="callback", status="pending", scheduled_for=(NOW - timedelta(minutes=5)).isoformat())  # window open
    db.add("follow_up_jobs", tenant_id=T1, lead_id="l1", cadence="callback", status="pending", scheduled_for=(NOW - timedelta(days=3)).isoformat())  # before today
    db.add("call_logs", tenant_id=T1, follow_up_job_id=kept["id"], created_at=(NOW - timedelta(hours=3) + timedelta(minutes=2)).isoformat())
    out = svc.results(db, ctx(), "today", NOW)
    assert out["callbacks"] == {"late": 1, "total": 2}
    assert svc.results(db, ctx(), "7d", NOW)["callbacks"] == {"late": 2, "total": 3}


def test_callbacks_in_matches_kept_on_time():
    db = FakeSupabase()
    db.add("leads", id="l1", tenant_id=T1, assigned_to="c1")
    at = NOW - timedelta(days=2)
    j = db.add("follow_up_jobs", tenant_id=T1, lead_id="l1", cadence="callback", status="sent", scheduled_for=at.isoformat())
    db.add("follow_up_jobs", tenant_id=T1, lead_id="l1", cadence="callback", status="pending", scheduled_for=(at - timedelta(hours=1)).isoformat())
    db.add("call_logs", tenant_id=T1, follow_up_job_id=j["id"], created_at=(at + timedelta(minutes=3)).isoformat())
    got = cs.callbacks_in(db, T1, None, (NOW - timedelta(days=30)).isoformat(), NOW.isoformat(), NOW)
    assert (got["kept"], got["due"], got["late"], got["total"]) == (1, 2, 1, 2)
    assert cs.kept_on_time(db, T1, None, NOW) == {"kept": 1, "due": 2, "percent": 50, "days": 30}


@pytest.mark.parametrize("period", ["today", "7d", "30d", "month"])
def test_every_period_answers(period):
    assert svc.results(FakeSupabase(), ctx(), period, NOW)["period"] == period
