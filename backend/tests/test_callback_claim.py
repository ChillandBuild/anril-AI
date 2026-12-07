"""Claiming a call-back from the Scheduled calls board (POST /leads/<id>/takeover).

A call-back WITH an owner: others may claim it only 15 minutes after its time (the owner gets first chance).
A call-back with NO owner (e.g. Ravi pressed 1 on a Bulk Calls campaign and nobody was assigned): anyone may
claim it as soon as it is due. Not before: a claim moves the call-back to "now", which would pull a future
booking forward.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import leads  # noqa: E402
from tests.fake_supabase import FakeSupabase  # noqa: E402

TENANT = "t-1"
LEAD = "11111111-1111-4111-8111-111111111111"
LAKSHMI, KUMAR = "c-lakshmi", "c-kumar"


def _world(assigned_to, minutes_since_due):
    db = FakeSupabase()
    db.add("leads", id=LEAD, tenant_id=TENANT, name="Ravi", assigned_to=assigned_to, segment="C", score=10)
    due = datetime.now(timezone.utc) - timedelta(minutes=minutes_since_due)
    db.add("follow_up_jobs", id="j1", tenant_id=TENANT, lead_id=LEAD, cadence="callback", status="pending",
           scheduled_for=due.isoformat())
    for cid, name in ((LAKSHMI, "Lakshmi"), (KUMAR, "Kumar")):
        db.add("callers", id=cid, tenant_id=TENANT, name=name, user_id=f"u-{cid}")
    return db


def _claim(db, caller_id=KUMAR):
    events = []
    with patch.object(leads, "get_supabase", return_value=db), \
         patch.object(leads, "record_assignment_event", side_effect=lambda **kw: events.append(kw)), \
         patch("app.services.notify.notify_user"), \
         patch("app.services.notify.clear_pool_notifications_for_lead"):
        result = asyncio.run(leads.takeover_lead(UUID(LEAD), {"tenant_id": TENANT, "caller_id": caller_id}))
    return result, events


def _owner(db):
    return next(r for r in db.rows("leads") if r["id"] == LEAD)["assigned_to"]


def test_an_unowned_callback_can_be_claimed_the_moment_it_is_due():
    db = _world(assigned_to=None, minutes_since_due=0)
    result, events = _claim(db)
    assert result == {"success": True, "assigned_to": KUMAR}
    assert _owner(db) == KUMAR
    assert events[0]["reason"] == "pool_claim" and events[0]["event_type"] == "assigned"


def test_an_unowned_callback_booked_for_later_cannot_be_claimed_early():
    db = _world(assigned_to=None, minutes_since_due=-120)   # booked for 2 hours from now
    with pytest.raises(HTTPException) as err:
        _claim(db)
    assert err.value.status_code == 400 and _owner(db) is None


def test_an_owned_callback_still_waits_15_minutes():
    db = _world(assigned_to=LAKSHMI, minutes_since_due=5)
    with pytest.raises(HTTPException) as err:
        _claim(db)
    assert err.value.status_code == 400 and _owner(db) == LAKSHMI


def test_an_owned_callback_15_minutes_overdue_can_be_claimed():
    db = _world(assigned_to=LAKSHMI, minutes_since_due=16)
    result, events = _claim(db)
    assert _owner(db) == KUMAR
    assert events[0]["reason"] == "caller_unavailable" and events[0]["event_type"] == "reassigned"


def test_after_one_telecaller_claims_the_pool_one_the_next_cannot_take_it():
    db = _world(assigned_to=None, minutes_since_due=0)
    _claim(db, KUMAR)
    with pytest.raises(HTTPException) as err:     # now Kumar owns it and it is due "now": the 15 minutes apply
        _claim(db, LAKSHMI)
    assert err.value.status_code == 400 and _owner(db) == KUMAR


def test_a_claim_marks_both_alerts_sent_so_the_claimer_gets_no_due_now_push():
    db = _world(assigned_to=None, minutes_since_due=0)
    _claim(db)
    job = db.rows("follow_up_jobs")[0]
    assert job["due_notified_at"] and job["claimable_notified_at"]


def test_the_open_to_claim_alert_carries_the_lead_tag_so_a_claim_clears_it():
    from app.services import notify
    sent = []
    with patch.object(notify, "_enrolled_caller_user_ids", return_value=["u-kumar", "u-lakshmi"]), \
         patch.object(notify, "_owner_user_id", return_value=None), \
         patch.object(notify, "notify_user", side_effect=lambda t, u, ty, title, msg, **k: sent.append(msg)):
        notify.notify_callback_claimable(TENANT, title="Callback open to claim",
                                         message="A callback with 'Ravi' is open to claim.", lead_id=LEAD, db=object())
    assert len(sent) == 2 and all(f"[lead_id:{LEAD}]" in m for m in sent)


def test_a_team_leader_sees_unowned_callbacks_on_the_board():
    from app.routes import follow_ups
    db = _world(assigned_to=None, minutes_since_due=0)
    db.add("leads", id="22222222-2222-4222-8222-222222222222", tenant_id=TENANT, name="Asha",
           assigned_to="c-other-team", segment="A", score=50)
    db.add("follow_up_jobs", id="j2", tenant_id=TENANT, lead_id="22222222-2222-4222-8222-222222222222",
           cadence="callback", status="pending", scheduled_for=datetime.now(timezone.utc).isoformat())
    jobs, leads_by_id = follow_ups._team_callbacks(db, TENANT, {LAKSHMI})
    assert [j["id"] for j in jobs] == ["j1"] and LEAD in leads_by_id      # Ravi (nobody's) yes, Asha (other team) no


def _tagged_world(tagged: bool):
    """Kumar owns Ravi's call-back (slot 10:01), and called him at 10:10. Lakshmi tries to take over at 10:20."""
    db = _world(assigned_to=KUMAR, minutes_since_due=19)
    if tagged:
        db.rows("follow_up_jobs")[0].update(voice_campaign_id="camp1", pressed_one_at=db.rows("follow_up_jobs")[0]["scheduled_for"])
    slot = datetime.fromisoformat(db.rows("follow_up_jobs")[0]["scheduled_for"])
    db.add("call_logs", id="cl1", tenant_id=TENANT, lead_id=LEAD, caller_id=KUMAR, status="completed",
           created_at=(slot + timedelta(minutes=9)).isoformat())
    return db


def test_takeover_refused_while_owner_called_tagged_row():
    db = _tagged_world(tagged=True)
    with pytest.raises(HTTPException) as err:
        _claim(db, LAKSHMI)
    assert err.value.status_code == 409 and err.value.detail == "Kumar already called this person"
    assert _owner(db) == KUMAR


def test_takeover_untagged_row_unchanged():
    db = _tagged_world(tagged=False)
    result, _ = _claim(db, LAKSHMI)
    assert result == {"success": True, "assigned_to": LAKSHMI} and _owner(db) == LAKSHMI


def test_two_takers_in_the_same_second_one_wins_one_hears_already_taken():
    """Both read the lead as nobody's; Kumar's claim lands between Lakshmi's read and her write."""
    db = _world(assigned_to=None, minutes_since_due=0)
    db.rows("follow_up_jobs")[0].update(voice_campaign_id="camp1")
    real_table = db.table

    def racing_table(name):
        query = real_table(name)
        if name == "leads":
            real_update = query.update

            def update(payload):
                _owner_row(db)["assigned_to"] = KUMAR          # Kumar's tap lands first
                return real_update(payload)
            query.update = update
        return query

    with patch.object(db, "table", side_effect=racing_table):
        with pytest.raises(HTTPException) as err:
            _claim(db, LAKSHMI)
    assert err.value.status_code == 409 and err.value.detail == "Already taken by Kumar"
    assert _owner(db) == KUMAR


def _owner_row(db):
    return next(r for r in db.rows("leads") if r["id"] == LEAD)


def test_take_over_rearms_the_bulk_alerts_on_a_tagged_row():
    """Review fix: Kumar didn't call, Lakshmi takes over; if she doesn't call either, others must be told again."""
    db = _world(assigned_to=KUMAR, minutes_since_due=20)
    db.rows("follow_up_jobs")[0].update(voice_campaign_id="camp1", reminder_notified_at="x", late_alerted_at="y")
    _claim(db, LAKSHMI)
    job = db.rows("follow_up_jobs")[0]
    assert job["reminder_notified_at"] is None and job["late_alerted_at"] is None


def test_take_over_leaves_the_ordinary_reminders_alone():
    db = _world(assigned_to=KUMAR, minutes_since_due=20)
    db.rows("follow_up_jobs")[0].update(reminder_notified_at="x", late_alerted_at="y")
    _claim(db, LAKSHMI)
    job = db.rows("follow_up_jobs")[0]
    assert job["reminder_notified_at"] == "x" and job["late_alerted_at"] == "y"
