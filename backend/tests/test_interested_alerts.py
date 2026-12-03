"""Bulk Calls "pressed 1" alerts (interested pool). They run whether or not the telecalling switch is on,
and stamp each row before sending so a re-run never repeats an alert."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import interested_alerts as ia  # noqa: E402
from tests.fake_supabase import FakeSupabase  # noqa: E402

TENANT = "t-1"
CAMPAIGN = "camp-1"
NOW = datetime(2026, 12, 3, 10, 3, tzinfo=timezone.utc)


def _iso(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def _world(telecalling_enabled=True):
    db = FakeSupabase()
    db.add("app_settings", tenant_id=TENANT, key="telecalling_config", value='{"enabled": %s}' % str(telecalling_enabled).lower())
    db.add("tenant_users", tenant_id=TENANT, user_id="u-owner", role="owner")
    for cid, uid in (("c-kumar", "u-kumar"), ("c-lakshmi", "u-lakshmi"), ("c-anu", "u-anu")):
        db.add("callers", id=cid, tenant_id=TENANT, user_id=uid, active=True, status="active")
    return db


def _press(db, lead_id, name, *, minutes_ago, assigned_to=None, blocked=False, campaign=CAMPAIGN):
    db.add("leads", id=lead_id, tenant_id=TENANT, name=name, assigned_to=assigned_to,
           blocked_at=_iso(1) if blocked else None, deleted_at=None)
    return db.add("follow_up_jobs", id=f"j-{lead_id}", tenant_id=TENANT, lead_id=lead_id, cadence="callback",
                  status="pending", voice_campaign_id=campaign, scheduled_for=_iso(minutes_ago),
                  pressed_one_at=_iso(minutes_ago), claimable_notified_at=None, late_alerted_at=None,
                  reminder_notified_at=None)


def _run(db, now=NOW):
    sent = []
    with patch.object(ia, "notify_user", side_effect=lambda tid, uid, ty, title, msg, **k: sent.append((uid, ty, msg, k.get("push_url")))):
        res = ia.process_interested_alerts(now=now, db=db)
    return res, sent


def _job(db, lead_id):
    return next(r for r in db.rows("follow_up_jobs") if r["lead_id"] == lead_id)


def test_one_batched_alert_per_person_for_many_presses():
    db = _world()
    _press(db, "l-ravi", "Ravi", minutes_ago=1)
    _press(db, "l-meena", "Meena", minutes_ago=1)
    res, sent = _run(db)
    pool = [s for s in sent if s[1] == "bulk_interested_pool"]
    assert len(pool) == 4  # 3 telecallers + the owner
    assert {s[0] for s in pool} == {"u-kumar", "u-lakshmi", "u-anu", "u-owner"}
    assert all(s[2] == "2 people pressed 1 on Bulk Calls. Tap to take." for s in pool)
    assert all(s[3] == "/dashboard/call-iq/bulk-calls/interested" for s in pool)
    assert _job(db, "l-ravi")["claimable_notified_at"] and _job(db, "l-meena")["claimable_notified_at"]
    assert res["pool"] == 2


def test_a_single_press_names_the_person():
    db = _world()
    _press(db, "l-ravi", "Ravi", minutes_ago=1)
    _, sent = _run(db)
    assert {s[2] for s in sent if s[1] == "bulk_interested_pool"} == {"Ravi pressed 1 on Bulk Calls. Tap to take."}


def test_runs_when_telecalling_switch_is_off():
    db = _world(telecalling_enabled=False)
    _press(db, "l-ravi", "Ravi", minutes_ago=1)
    _, sent = _run(db)
    assert len([s for s in sent if s[1] == "bulk_interested_pool"]) == 4


def test_second_run_sends_nothing():
    db = _world()
    _press(db, "l-ravi", "Ravi", minutes_ago=1)
    _run(db)
    res, sent = _run(db)
    assert sent == []
    assert res == {"pool": 0, "nudges": 0, "takeovers": 0}


def test_owner_nudge_after_10_minutes_once():
    db = _world()
    _press(db, "l-ravi", "Ravi", minutes_ago=5)
    _, sent = _run(db)
    assert [s for s in sent if s[1] == "bulk_interested_nudge"] == []  # too early

    later = NOW + timedelta(minutes=6)  # pressed 11 minutes ago, still untaken
    res, sent = _run(db, now=later)
    nudges = [s for s in sent if s[1] == "bulk_interested_nudge"]
    assert [(s[0], s[2]) for s in nudges] == [("u-owner", "Ravi pressed 1 10 min ago and nobody has taken them.")]
    assert nudges[0][3] == "/dashboard/call-iq/bulk-calls/interested"
    assert res["nudges"] == 1 and _job(db, "l-ravi")["late_alerted_at"]

    _, sent = _run(db, now=later + timedelta(minutes=1))
    assert [s for s in sent if s[1] == "bulk_interested_nudge"] == []


def test_takeover_alert_excludes_owner_and_skips_called_rows():
    db = _world()
    _press(db, "l-meena", "Meena", minutes_ago=16, assigned_to="c-kumar")
    _press(db, "l-asha", "Asha", minutes_ago=16, assigned_to="c-kumar")
    db.add("call_logs", tenant_id=TENANT, lead_id="l-asha", created_at=_iso(10))  # Kumar did call Asha
    res, sent = _run(db)
    take = [s for s in sent if s[1] == "bulk_interested_takeover"]
    assert {s[0] for s in take} == {"u-lakshmi", "u-anu"}
    assert all(s[2] == "Meena is free to take over." for s in take)
    assert res["takeovers"] == 1
    assert _job(db, "l-meena")["reminder_notified_at"] and not _job(db, "l-asha")["reminder_notified_at"]

    _, sent = _run(db)
    assert [s for s in sent if s[1] == "bulk_interested_takeover"] == []


def test_takeover_waits_for_the_15_minute_owner_window():
    db = _world()
    _press(db, "l-meena", "Meena", minutes_ago=14, assigned_to="c-kumar")
    _, sent = _run(db)
    assert [s for s in sent if s[1] == "bulk_interested_takeover"] == []


def test_auto_given_row_gets_no_pool_alert():
    db = _world()
    _press(db, "l-ravi", "Ravi", minutes_ago=1)
    _press(db, "l-meena", "Meena", minutes_ago=1, assigned_to="c-kumar")
    _, sent = _run(db)
    pool = [s for s in sent if s[1] == "bulk_interested_pool"]
    assert all(s[2] == "Ravi pressed 1 on Bulk Calls. Tap to take." for s in pool)
    assert not _job(db, "l-meena")["claimable_notified_at"]


def test_blocked_lead_never_alerts():
    db = _world()
    _press(db, "l-ravi", "Ravi", minutes_ago=30, blocked=True)
    _press(db, "l-meena", "Meena", minutes_ago=30, assigned_to="c-kumar", blocked=True)
    res, sent = _run(db)
    assert sent == []
    assert res == {"pool": 0, "nudges": 0, "takeovers": 0}


def test_ordinary_callbacks_are_ignored():
    db = _world()
    _press(db, "l-ravi", "Ravi", minutes_ago=30, campaign=None)
    _, sent = _run(db)
    assert sent == []


def test_a_backlog_of_500_old_rows_never_hides_a_new_press():
    """Review fix: the scan reads the newest 500 pending rows, so a pile of old unworked presses can't starve new ones."""
    db = _world()
    for i in range(500):
        _press(db, f"l-old{i}", f"Old {i}", minutes_ago=600 + i)
        _job(db, f"l-old{i}").update(claimable_notified_at="x", late_alerted_at="x", reminder_notified_at="x")
    _press(db, "l-ravi", "Ravi", minutes_ago=1)
    res, sent = _run(db)
    assert res["pool"] == 1 and any(s[2] == "Ravi pressed 1 on Bulk Calls. Tap to take." for s in sent)
