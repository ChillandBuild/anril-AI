"""P1-9: one grouped reminder per business per IST day while handovers wait, and the first alert
no longer skips handovers that were already past 2 hours."""
from datetime import datetime, timedelta, timezone

import pytest

from app.services import handover_alerts, notification_config
from app.services.after_hours import IST
from fake_supabase import FakeSupabase

T = "t1"
NOW = datetime(2026, 12, 11, 10, 5, tzinfo=IST)  # inside the 10:00 hour, India time


@pytest.fixture(autouse=True)
def _pushes(monkeypatch):
    import app.services.web_push as wp
    monkeypatch.setattr(wp, "send_user_push", lambda *a, **k: None)
    notification_config._policy_cache.clear()


def _owner(db, tenant=T):
    db.add("tenant_users", tenant_id=tenant, user_id=f"owner-{tenant}", role="owner")


def _wait(db, name, hours_old, tenant=T, status="pending", **lead_extra):
    lead = db.add("leads", tenant_id=tenant, name=name, **lead_extra)
    opened = (NOW - timedelta(hours=hours_old)).isoformat()
    h = db.add("chat_handovers", tenant_id=tenant, lead_id=lead["id"], status=status,
               opened_at=opened, stale_alerted_at=None)
    return lead, h


def _reminders(db):
    return [r for r in db.rows("app_notifications") if r["type"] == "handover_unanswered"]


def test_daily_reminder_sent_once_per_tenant_per_day():
    db = FakeSupabase()
    _owner(db)
    _wait(db, "Asha", 5)
    _wait(db, "Ravi", 3)
    assert handover_alerts.send_daily_handover_reminders(NOW, db) == 1
    assert handover_alerts.send_daily_handover_reminders(NOW + timedelta(minutes=5), db) == 0
    assert len(_reminders(db)) == 1
    assert len(db.rows("handover_reminders")) == 1


def test_no_reminder_when_none_waiting():
    db = FakeSupabase()
    _owner(db)
    _wait(db, "Asha", 5, status="resolved")
    _wait(db, "Gone", 5, deleted_at=NOW.isoformat())
    _wait(db, "Blocked", 5, blocked_at=NOW.isoformat())
    assert handover_alerts.send_daily_handover_reminders(NOW, db) == 0
    assert _reminders(db) == [] and db.rows("handover_reminders") == []


def test_reminder_text_counts_and_names_oldest():
    db = FakeSupabase()
    _owner(db)
    _wait(db, "Ravi", 3)
    _wait(db, "Asha", 26)
    _wait(db, "Meena", 1)
    handover_alerts.send_daily_handover_reminders(NOW, db)
    msg = _reminders(db)[0]["message"]
    assert msg.startswith("3 chats are still waiting for a person.")
    assert "Asha" in msg and "1 day" in msg
    # singular
    db2 = FakeSupabase()
    _owner(db2)
    _wait(db2, "Asha", 5)
    handover_alerts.send_daily_handover_reminders(NOW, db2)
    assert _reminders(db2)[0]["message"].startswith("1 chat is still waiting for a person.")


def test_reminder_only_in_the_ten_oclock_hour_and_only_own_tenant_owners():
    db = FakeSupabase()
    _owner(db)
    _owner(db, "t2")
    _wait(db, "Asha", 5)
    assert handover_alerts.send_daily_handover_reminders(NOW.replace(hour=9, minute=59), db) == 0
    assert handover_alerts.send_daily_handover_reminders(NOW.replace(hour=11, minute=0), db) == 0
    assert handover_alerts.send_daily_handover_reminders(NOW, db) == 1
    assert {r["user_id"] for r in _reminders(db)} == {"owner-t1"}


def test_old_never_alerted_handover_now_alerted():
    db = FakeSupabase()
    _owner(db)
    lead, h = _wait(db, "Asha", 5)
    utc_now = NOW.astimezone(timezone.utc)
    assert handover_alerts.sweep_stale_handovers(utc_now, db) == 1
    assert next(r for r in db.rows("chat_handovers") if r["id"] == h["id"])["stale_alerted_at"]
    assert "Asha" in _reminders(db)[0]["message"]


def test_catch_up_sends_one_summary_per_tenant():
    db = FakeSupabase()
    _owner(db)
    for name in ("Asha", "Ravi", "Meena"):
        _wait(db, name, 6)
    assert handover_alerts.sweep_stale_handovers(NOW.astimezone(timezone.utc), db) == 1
    rows = _reminders(db)
    assert len(rows) == 1 and "3 chats" in rows[0]["message"]
    assert all(r["stale_alerted_at"] for r in db.rows("chat_handovers"))


def test_old_handover_caught_up_is_not_passed_to_the_backup(monkeypatch):
    """A chat waiting for days is counted for the owner, but is not moved to the backup person:
    "nobody replied in 15 minutes" would be untrue, and the first run after deploy would burst."""
    from app.services import assignment
    monkeypatch.setattr(assignment, "get_inbox_config", lambda t: {"handover_to": "k1", "backup_to": "r2"})
    db = FakeSupabase()
    _owner(db)
    _, old = _wait(db, "Asha", 30)
    _, fresh = _wait(db, "Ravi", 0.5)
    for h in (old, fresh):
        next(r for r in db.rows("chat_handovers") if r["id"] == h["id"])["assigned_to"] = "k1"
    handover_alerts.sweep_stale_handovers(NOW.astimezone(timezone.utc), db)
    by_id = {r["id"]: r for r in db.rows("chat_handovers")}
    assert by_id[old["id"]]["assigned_to"] == "k1"
    assert by_id[fresh["id"]]["assigned_to"] == "r2"


def test_reminder_reads_every_waiting_chat_page_by_page(monkeypatch):
    """Pages through all pending handovers (the database returns at most 1,000 rows per read), so a
    business whose chats are the newest in the fleet is still told, with the exact count."""
    from app.services import reports_common
    monkeypatch.setattr(reports_common, "PAGE", 2)
    db = FakeSupabase()
    for tenant in ("big", "small"):
        _owner(db, tenant)
    for i in range(5):
        _wait(db, f"Old {i}", 100 + i, tenant="big")
    _wait(db, "Priya", 20, tenant="small")
    _wait(db, "Kavin", 21, tenant="small")
    assert handover_alerts.send_daily_handover_reminders(NOW.astimezone(timezone.utc), db) == 2
    by_tenant = {r["tenant_id"]: r["message"] for r in _reminders(db)}
    assert by_tenant["big"].startswith("5 chats")
    assert by_tenant["small"].startswith("2 chats") and "Kavin" in by_tenant["small"]


# --- Each business picks its reminder hour (Settings › Notifications): 6..23, or None = Off. Default 10. ---

def _hour(db, tenant, hour, **extra):
    import json
    db.add("app_settings", tenant_id=tenant, key="notification_config",
           value=json.dumps({"handover_reminder_hour": hour, **extra}))


def _at_ist(hour, minute=5):
    return datetime(2026, 12, 11, hour, minute, tzinfo=IST).astimezone(timezone.utc)


def test_business_picked_7pm_is_told_at_7pm_not_10am():
    db = FakeSupabase()
    _owner(db)
    _hour(db, T, 19)
    _wait(db, "Asha", 5)
    assert handover_alerts.send_daily_handover_reminders(_at_ist(10), db) == 0
    assert handover_alerts.send_daily_handover_reminders(_at_ist(19), db) == 1
    assert len(_reminders(db)) == 1


def test_reminder_off_sends_nothing():
    db = FakeSupabase()
    _owner(db)
    _hour(db, T, None)
    _wait(db, "Asha", 5)
    assert handover_alerts.send_daily_handover_reminders(_at_ist(10), db) == 0
    assert _reminders(db) == []


def test_default_hour_is_still_10am():
    db = FakeSupabase()
    _owner(db)
    _wait(db, "Asha", 5)
    assert handover_alerts.send_daily_handover_reminders(_at_ist(15), db) == 0
    assert handover_alerts.send_daily_handover_reminders(_at_ist(10), db) == 1


def test_no_business_due_reads_no_handovers():
    db = FakeSupabase()
    _owner(db)
    _wait(db, "Asha", 5)
    read = []
    real_table = db.table
    db.table = lambda name: (read.append(name), real_table(name))[1]
    assert handover_alerts.send_daily_handover_reminders(_at_ist(15), db) == 0
    assert "chat_handovers" not in read


def test_reminder_push_comes_through_in_quiet_hours(monkeypatch):
    import app.services.web_push as wp
    pushes = []
    monkeypatch.setattr(wp, "send_user_push", lambda *a, **k: pushes.append(a))
    monkeypatch.setattr(notification_config, "_in_quiet_hours", lambda q, h: True)
    db = FakeSupabase()
    _owner(db)
    _hour(db, T, 7, quiet_hours={"enabled": True, "start_hour": 21, "end_hour": 9})
    _wait(db, "Asha", 5)
    assert handover_alerts.send_daily_handover_reminders(_at_ist(7), db) == 1
    assert len(pushes) == 1


def test_at_7pm_only_the_business_that_picked_7pm_is_told():
    db = FakeSupabase()
    other = "tenant-default-10"
    _owner(db)
    _owner(db, tenant=other)
    _hour(db, T, 19)
    _wait(db, "Asha", 5)
    _wait(db, "Ravi", 5, tenant=other)
    assert handover_alerts.send_daily_handover_reminders(_at_ist(19), db) == 1
    assert [r["tenant_id"] for r in _reminders(db)] == [T]
