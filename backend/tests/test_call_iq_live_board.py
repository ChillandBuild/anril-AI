"""v9.2 wave 4 P90: the Live board numbers (stat cards, per-person extras, late callbacks, oldest wait,
people not logged in with leads waiting). Read-only; the DB is the in-memory fake."""
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

from app.services import call_iq_reports as svc
from fake_supabase import FakeSupabase

T1, T2 = str(uuid.UUID(int=1)), str(uuid.UUID(int=2))
NOW = datetime(2026, 11, 22, 7, 0, tzinfo=timezone.utc)  # 12:30 PM in India, 22 Nov
TODAY = "2026-11-22T05:00:00+00:00"
YESTERDAY = "2026-11-21T05:00:00+00:00"


def caller(db, tenant, name, **fields):
    return db.add("callers", tenant_id=tenant, name=name, active=True, **fields)["id"]


def ctx(tenant=T1, role="caller", perms=(), caller_id=None):
    return {"tenant_id": tenant, "role": role, "user_id": "u", "caller_id": caller_id, "permissions": list(perms)}


def owner():
    return ctx(role="owner")


def open_lead(db, assigned_to, **extra):
    fields = {"tenant_id": T1, "name": "Lead", "phone": "+919876543210", "assigned_to": assigned_to, "segment": "B",
              "call_status": "new", "do_not_call": False, "opted_out": None, **extra}  # fake or_ reads False as "False"
    return db.add("leads", **fields)["id"]


def test_connected_pct_with_no_calls_is_zero():
    db = FakeSupabase()
    caller(db, T1, "Anitha", status="active")
    stats = svc.live(db, owner(), NOW)["stats"]
    assert stats["calls_today"] == 0 and stats["connected"] == 0 and stats["connected_pct"] == 0
    assert stats["oldest_wait_minutes"] is None


def test_empty_board_still_has_the_new_keys():
    out = svc.live(FakeSupabase(), owner(), NOW)
    assert out["stats"]["calls_today"] == 0 and out["idle_with_leads"] == []
    assert out["waiting"]["oldest_wait_minutes"] is None


def test_stat_numbers_and_per_person_extras():
    db = FakeSupabase()
    a = caller(db, T1, "Anitha", status="active", user_id="ua")
    b = caller(db, T1, "Bala", status="active")
    for status, outcome, secs in (("connected", "interested_booked", 120), ("connected", "maybe_later", 60),
                                  ("not_picked", None, 0), ("connected", "interested_needs_time", 30)):
        db.add("call_logs", tenant_id=T1, caller_id=a, status="completed", manual_status=status, outcome=outcome,
               duration_seconds=secs, provider="telecmi", created_at=TODAY)
    db.add("call_logs", tenant_id=T1, caller_id=b, status="completed", manual_status="connected", provider="sim_basic",
           created_at=TODAY)
    db.add("call_logs", tenant_id=T1, caller_id=a, status="completed", created_at=YESTERDAY)
    db.add("call_logs", tenant_id=T1, caller_id=b, status="completed", created_at=YESTERDAY)
    db.add("call_logs", tenant_id=T1, caller_id=b, status="completed", created_at=YESTERDAY)
    db.add("bookings", tenant_id=T1, source="phone", created_by="ua", status="booked", created_at=TODAY)
    db.add("bookings", tenant_id=T1, source="phone", created_by="ua", status="cancelled", created_at=TODAY)
    open_lead(db, a)
    open_lead(db, a)
    open_lead(db, a, call_status="converted")  # closed: not counted
    open_lead(db, a, converted_at=TODAY)       # won: not counted
    out = svc.live(db, owner(), NOW)
    s = out["stats"]
    assert (s["calls_today"], s["calls_yesterday"], s["connected"], s["connected_pct"]) == (5, 3, 4, 80)
    assert (s["interested"], s["visits_today"]) == (2, 1)
    assert svc.CONNECT_SAFE_PCT == 40
    people = {p["name"]: p for p in out["callers"]}
    assert (people["Anitha"]["connected"], people["Anitha"]["talk_seconds"], people["Anitha"]["provider"]) == (3, 210, "telecmi")
    assert people["Anitha"]["open_leads"] == 2 and people["Anitha"]["on_call_lead"] is None
    assert (people["Bala"]["provider"], people["Bala"]["open_leads"]) == ("sim_basic", 0)


def test_provider_is_none_without_a_call_today():
    db = FakeSupabase()
    caller(db, T1, "Anitha", status="active")
    assert svc.live(db, owner(), NOW)["callers"][0]["provider"] is None


def test_late_flag_both_sides_of_now():
    db = FakeSupabase()
    a = caller(db, T1, "Anitha", status="active")
    lead = open_lead(db, a)
    db.add("follow_up_jobs", tenant_id=T1, lead_id=lead, cadence="callback", status="pending",
           scheduled_for="2026-11-22T06:50:00+00:00")
    db.add("follow_up_jobs", tenant_id=T1, lead_id=lead, cadence="callback", status="pending",
           scheduled_for="2026-11-22T07:10:00+00:00")
    out = svc.live(db, owner(), NOW)
    assert [r["late"] for r in out["callbacks_due"]] == [True, False]
    assert (out["stats"]["callbacks_due"], out["stats"]["callbacks_late"]) == (2, 1)


def test_oldest_wait_uses_assigned_at_then_created_at():
    db = FakeSupabase()
    a = caller(db, T1, "Anitha", status="active")
    open_lead(db, a, call_status="hot", score=90, assigned_at="2026-11-22T06:50:00+00:00", created_at="2026-11-01T00:00:00+00:00")
    open_lead(db, a, call_status="hot", score=10, assigned_at=None, created_at="2026-11-22T06:00:00+00:00")
    out = svc.live(db, owner(), NOW)
    assert out["waiting"]["oldest_wait_minutes"] == 60
    assert (out["stats"]["hot_waiting"], out["stats"]["oldest_wait_minutes"]) == (2, 60)


def test_on_call_lead_carries_name_only():
    db = FakeSupabase()
    a = caller(db, T1, "Anitha", status="active")
    lead = open_lead(db, a, name="Ravi")
    db.add("call_logs", tenant_id=T1, caller_id=a, lead_id=lead, status="in_progress", created_at="2026-11-22T06:55:00+00:00")
    person = svc.live(db, owner(), NOW)["callers"][0]
    assert person["state"] == "on_call"
    assert person["on_call_lead"] == {"lead_id": lead, "name": "Ravi"}


def test_idle_with_leads_only_offline_people_with_open_leads():
    db = FakeSupabase()
    off_busy = caller(db, T1, "Priya", status="logged_out")
    off_empty = caller(db, T1, "Quinn", status="logged_out")
    on_busy = caller(db, T1, "Karthik", status="active")
    open_lead(db, off_busy)
    open_lead(db, off_busy)
    open_lead(db, on_busy)
    out = svc.live(db, owner(), NOW)
    assert out["idle_with_leads"] == [{"caller_id": off_busy, "name": "Priya", "open_leads": 2, "since": None}]
    assert off_empty


def test_logged_out_after_working_today_gets_no_banner():
    db = FakeSupabase()
    # 9:00 AM IST today: worked, then logged out. 11:00 PM IST yesterday: has not logged in today.
    worked = caller(db, T1, "Priya", status="logged_out", status_changed_at="2026-11-22T03:30:00+00:00")
    absent = caller(db, T1, "Ravi", status="logged_out", status_changed_at="2026-11-21T17:30:00+00:00")
    open_lead(db, worked)
    open_lead(db, absent)
    out = svc.live(db, owner(), NOW)
    assert [p["caller_id"] for p in out["idle_with_leads"]] == [absent]


def test_not_logged_in_today_rule():
    day_start = "2026-11-21T18:30:00+00:00"  # midnight IST, 22 Nov
    assert svc.not_logged_in_today("off", None, day_start)
    assert svc.not_logged_in_today("off", "2026-11-21T18:29:00+00:00", day_start)
    assert not svc.not_logged_in_today("off", "2026-11-21T18:30:00+00:00", day_start)
    assert not svc.not_logged_in_today("idle", None, day_start)


def test_calls_yesterday_counts_only_up_to_this_time():
    db = FakeSupabase()
    a = caller(db, T1, "Anitha", status="active")
    db.add("call_logs", tenant_id=T1, caller_id=a, status="completed", created_at="2026-11-21T06:59:00+00:00")
    db.add("call_logs", tenant_id=T1, caller_id=a, status="completed", created_at="2026-11-21T07:01:00+00:00")
    assert svc.live(db, owner(), NOW)["stats"]["calls_yesterday"] == 1


def test_telecaller_sees_only_self_in_every_key_with_masked_phones():
    db = FakeSupabase()
    me = caller(db, T1, "Anitha", status="active")
    other = caller(db, T1, "Bala", status="logged_out")
    mine = open_lead(db, me, call_status="hot", phone="+919876543210")
    theirs = open_lead(db, other, call_status="hot", phone="+919000000001")
    for lead in (mine, theirs):
        db.add("follow_up_jobs", tenant_id=T1, lead_id=lead, cadence="callback", status="pending",
               scheduled_for="2026-11-22T06:50:00+00:00")
    db.add("call_logs", tenant_id=T1, caller_id=other, status="completed", manual_status="connected", created_at=TODAY)
    with patch("app.services.call_rules.hides_numbers", return_value=True):
        out = svc.live(db, ctx(perms=["telecalling.view"], caller_id=me), NOW)
    assert [p["name"] for p in out["callers"]] == ["Anitha"]
    assert [r["lead_id"] for r in out["callbacks_due"]] == [mine]
    assert [r["lead_id"] for r in out["waiting"]["rows"]] == [mine]
    assert out["idle_with_leads"] == []
    assert out["stats"]["calls_today"] == 0 and out["stats"]["hot_waiting"] == 1
    assert out["callbacks_due"][0]["phone"] == "98•••••210"
    assert out["waiting"]["rows"][0]["phone"] == "98•••••210"


def test_other_tenant_leads_do_not_count():
    db = FakeSupabase()
    a = caller(db, T1, "Anitha", status="logged_out")
    db.add("leads", tenant_id=T2, name="X", assigned_to=a, segment="B", call_status="new", do_not_call=False, opted_out=None)
    out = svc.live(db, owner(), NOW)
    assert out["callers"][0]["open_leads"] == 0 and out["idle_with_leads"] == []
