"""T4: live plan-usage numbers, never-metered metrics hidden, renewal date, billing day."""
import calendar
from datetime import date, datetime
from unittest.mock import patch

from app.routes import operator, subscriptions
from app.services import entitlements, plan_usage
from app.services.entitlements import add_one_month, compute_period, compute_period_key
from tests.fake_supabase import FakeSupabase

TENANT = "t-1"


def _at(day: str):
    """Pin 'today' inside entitlements to a fixed date."""
    class _D(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(day + "T12:00:00+00:00")
    return patch.object(entitlements, "datetime", _D)


def _live(db, numbers=(2, 5), seats=(3, 4)):
    for i in range(numbers[0]):
        db.add("phone_numbers", tenant_id=TENANT, status="active")
    db.add("phone_numbers", tenant_id=TENANT, status="archived")
    return (
        patch.object(plan_usage, "numbers_pool_limit", return_value=numbers[1]),
        patch("app.routes.rbac._active_telecaller_count", return_value=seats[0]),
        patch("app.routes.rbac._telecaller_seat_limit", return_value=seats[1]),
    )


def _counters(db, period):
    for metric in ("phone_number", "team_seat_active", "storage_gb", "ai_call_summary",
                   "ai_call_scoring", "ai_reply"):
        db.add("tenant_usage_counters", tenant_id=TENANT, period=period, metric=metric, used=0, included=9)


def test_me_usage_phone_and_seats_match_live_counts():
    db = FakeSupabase()
    db.add("tenant_subscriptions", tenant_id=TENANT, status="active", mrr=100,
           period_start="2099-01-05", period_end="2099-02-05", anchor_day=5)
    _counters(db, "2099-01-05")
    p1, p2, p3 = _live(db)
    with p1, p2, p3, patch.object(subscriptions, "get_supabase", return_value=db):
        out = subscriptions.get_my_subscription({"tenant_id": TENANT})
    rows = {r["metric"]: r for r in out["usage"]}
    assert (rows["phone_number"]["used"], rows["phone_number"]["included"]) == (2, 5)
    assert (rows["team_seat_active"]["used"], rows["team_seat_active"]["included"]) == (3, 4)
    assert rows["ai_reply"]["included"] == 9


def test_never_metered_metrics_hidden():
    db = FakeSupabase()
    db.add("tenant_subscriptions", tenant_id=TENANT, status="active", mrr=100,
           period_start="2099-01-05", period_end="2099-02-05", anchor_day=5)
    _counters(db, "2099-01-05")
    p1, p2, p3 = _live(db)
    with p1, p2, p3, patch.object(subscriptions, "get_supabase", return_value=db):
        out = subscriptions.get_my_subscription({"tenant_id": TENANT})
    metrics = {r["metric"] for r in out["usage"]}
    assert not metrics & {"storage_gb", "ai_call_summary", "ai_call_scoring"}
    assert {"phone_number", "team_seat_active", "ai_reply"} <= metrics


def test_operator_entitlements_period_is_rolled_forward():
    db = FakeSupabase()
    db.add("tenant_subscriptions", tenant_id=TENANT, status="active",
           period_start="2026-01-31", period_end="2026-02-28", anchor_day=31)
    with _at("2026-03-10"), patch.object(operator, "get_supabase", return_value=db):
        out = operator.get_client_entitlements(TENANT, _admin={})["data"]
    assert (out["period_start"], out["period_end"]) == ("2026-02-28", "2026-03-31")
    assert db.rows("tenant_subscriptions")[0]["period_end"] == "2026-02-28"  # no write


def test_anchor_31_renews_28_feb_then_31_mar():
    assert add_one_month(date(2026, 1, 31)) == date(2026, 2, 28)
    with _at("2026-02-01"):
        assert compute_period("2026-01-31", "2026-02-28", 31)[1] == date(2026, 2, 28)
    with _at("2026-03-05"):
        assert compute_period("2026-01-31", "2026-02-28", 31) == (date(2026, 2, 28), date(2026, 3, 31))
    with _at("2026-04-05"):
        assert compute_period("2026-01-31", "2026-02-28", 31) == (date(2026, 3, 31), date(2026, 4, 30))
        assert compute_period_key("2026-01-31", "2026-02-28", 31) == "2026-03-31"


def test_null_anchor_keeps_old_behaviour():
    with _at("2026-03-05"):
        assert compute_period("2026-01-31", "2026-02-28", None) == (date(2026, 2, 28), date(2026, 3, 28))
        assert compute_period_key("2026-01-31", "2026-02-28") == "2026-02-28"


def _old_roll(start, end, today):
    start, end = date.fromisoformat(start), date.fromisoformat(end)
    while today >= end:
        start, end = end, add_one_month(end)
    return start, end


def test_anchor_equal_to_stored_end_day_does_not_move_current_period():
    """For every tenant shape (end day 1..31), the next 12 months of 'today' give the same cycle as
    before, except after a short month, where the old roll drifted off the billing day."""
    for end_day in range(1, 32):
        end = date(2026, 12, min(end_day, 31))
        start = date(2026, 11, min(end_day, 30))
        for m in range(0, 13):
            y, mo = 2026 + (11 + m) // 12, (11 + m) % 12 + 1
            for d in (1, 15, 28):
                today = date(y, mo, d)
                with _at(today.isoformat()):
                    new = compute_period(start.isoformat(), end.isoformat(), end.day)
                old = _old_roll(start.isoformat(), end.isoformat(), today)
                if end.day <= 28:
                    assert new == old, (end_day, today)
                else:
                    # after a short month the old roll had drifted; the new one stays on the
                    # billing day (or the month's last day) and still contains today
                    last = calendar.monthrange(new[1].year, new[1].month)[1]
                    assert new[1].day == min(end.day, last), (end_day, today)
                    assert new[0] <= today < new[1], (end_day, today)


def test_me_shows_the_real_end_of_a_longer_term():
    """A term the operator set from 20 Oct to 31 Mar: the plan page shows 31 Mar, not "a month after the start"."""
    db = FakeSupabase()
    db.add("tenant_subscriptions", tenant_id=TENANT, status="active", mrr=100,
           period_start="2026-10-20", period_end="2027-03-31", anchor_day=31)
    p1, p2, p3 = _live(db)
    with _at("2026-12-11"), p1, p2, p3, patch.object(subscriptions, "get_supabase", return_value=db):
        out = subscriptions.get_my_subscription({"tenant_id": TENANT})
    assert (out["period_start"], out["period_end"]) == ("2026-10-20", "2027-03-31")


def test_me_rolls_a_lapsed_cycle_onto_the_billing_day():
    db = FakeSupabase()
    db.add("tenant_subscriptions", tenant_id=TENANT, status="active", mrr=100,
           period_start="2026-12-31", period_end="2027-01-31", anchor_day=31)
    p1, p2, p3 = _live(db)
    with _at("2027-02-10"), p1, p2, p3, patch.object(subscriptions, "get_supabase", return_value=db):
        out = subscriptions.get_my_subscription({"tenant_id": TENANT})
    assert (out["period_start"], out["period_end"]) == ("2027-01-31", "2027-02-28")
