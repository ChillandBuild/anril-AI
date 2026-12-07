"""Free slots on the day board = the distinct start times the public booking link would list for the shortest
service it offers: same notice, days-ahead, open-hours and closed-day rules, not scoped to the viewer.
0 (never an error) with no service set up or on a day that is over."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services import open_hours
from test_bookings_api import MANAGER, RAVI, T1, add_booking, as_, env  # noqa: F401  (env is a fixture)

READING = "5e000000-0000-4000-8000-000000000001"


def count(env, ctx, date):
    return as_(env, ctx).get(f"/api/v1/bookings/day?date={date}").json()["free_slots"]


def test_count_equals_what_the_public_link_lists(env):
    # Ravi 10:00-13:00 + 16:00-20:00 and Chair 2 10:00-13:00 at the same times: 11 + 15 distinct 30-minute starts
    assert count(env, MANAGER, "2026-11-24") == 26


def test_a_booking_takes_slots_away(env):
    add_booking(env.db)  # Ravi 10:00-10:30; Chair 2 still has 10:00
    assert count(env, MANAGER, "2026-11-24") == 26
    add_booking(env.db, id="b0000000-0000-4000-8000-000000000002", number=2,
                resource_id="2e000000-0000-4000-8000-000000000002")
    assert count(env, MANAGER, "2026-11-24") == 24  # 10:00 and 10:15 gone in both columns


def test_min_notice_hides_the_next_slots(env):
    # it is 09:30 IST on the 23rd and the link needs 60 minutes notice: nothing before 10:30 today
    # 10:30..12:30 (9) + 16:00..19:30 (15)
    assert count(env, MANAGER, "2026-11-23") == 24


def test_closed_shop_day_is_zero(env, monkeypatch):
    shop = {"set": True, "national_holidays": False, "hours": {"0": [["10:00", "20:00"]]}}  # Mondays only
    monkeypatch.setattr(open_hours, "read", lambda db, tid: open_hours.clean(shop))
    assert count(env, MANAGER, "2026-11-24") == 0  # a Tuesday


def test_shop_open_hours_limit_the_count(env, monkeypatch):
    shop = {"hours": {str(d): [["10:00", "12:00"]] for d in range(7)}, "national_holidays": False}
    monkeypatch.setattr(open_hours, "read", lambda db, tid: open_hours.clean(shop))
    assert count(env, MANAGER, "2026-11-24") == 7  # 10:00..11:30 on the 15-minute grid


def test_three_free_chairs_at_the_same_time_count_once(env):
    for n in (3, 4):
        rid = f"2e000000-0000-4000-8000-00000000000{n}"
        env.db.add("booking_resources", id=rid, tenant_id=T1, name=f"Chair {n}", kind="chair", user_id=None,
                   hours={str(i): [["10:00", "10:30"]] for i in range(7)}, active=True, sort=n)
        env.db.add("booking_service_resources", service_id=READING, resource_id=rid, tenant_id=T1)
    assert count(env, MANAGER, "2026-11-24") == 26  # still the same distinct start times


def test_day_beyond_days_ahead_is_zero(env):
    assert count(env, MANAGER, "2026-12-30") == 0


def test_past_day_is_zero(env):
    assert count(env, MANAGER, "2026-11-22") == 0


def test_no_active_service_is_zero(env):
    for s in env.db.rows("booking_services"):
        s["active"] = False
    assert count(env, MANAGER, "2026-11-24") == 0


def test_a_service_nobody_does_is_not_counted(env):
    env.db.rows("booking_service_resources").clear()
    assert count(env, MANAGER, "2026-11-24") == 0


def test_same_count_for_staff_who_only_see_their_own_column(env):
    assert count(env, RAVI, "2026-11-24") == count(env, MANAGER, "2026-11-24") == 26


def test_a_failure_in_the_count_still_returns_the_day(env, monkeypatch):
    from app.services import bookings as bk

    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(bk, "times_for_day", boom)
    res = as_(env, MANAGER).get("/api/v1/bookings/day?date=2026-11-24")
    assert res.status_code == 200 and res.json()["free_slots"] is None
