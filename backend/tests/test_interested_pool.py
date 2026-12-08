"""The Interested page lists (interested_pool.list_interested), against the in-memory FakeSupabase.

Example (Lakshmi opens the page at 10:06 IST-day): Ravi (nobody's) waiting, Meena hers, Arun Kumar's, Selvi done.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import call_rules, interested_pool  # noqa: E402
from tests.fake_supabase import FakeSupabase  # noqa: E402

TENANT = "t-1"
LAKSHMI, KUMAR = "c-lakshmi", "c-kumar"
T0 = datetime(2026, 12, 3, 4, 36, tzinfo=timezone.utc)      # 10:06 IST
NOW = T0
PHONES = {"ravi": "919876543210", "meena": "919840011223", "arun": "919811122233", "selvi": "919822233344"}


def _iso(minutes_ago: float) -> str:
    return (T0 - timedelta(minutes=minutes_ago)).isoformat()


def _world():
    db = FakeSupabase()
    for cid, name in ((LAKSHMI, "Lakshmi"), (KUMAR, "Kumar")):
        db.add("callers", id=cid, tenant_id=TENANT, name=name)
    db.add("voice_campaigns", id="camp1", tenant_id=TENANT, name="Pongal offer")
    leads = {"ravi": None, "meena": LAKSHMI, "arun": KUMAR, "selvi": KUMAR}
    for key, owner in leads.items():
        db.add("leads", id=f"l-{key}", tenant_id=TENANT, name=key.title(), phone=PHONES[key], assigned_to=owner)
    # J1 Ravi waiting (pressed 4 min ago), J2 Meena mine, J3 Arun taken by Kumar 10:01, J4 Selvi done 9:40
    spec = [("j1", "ravi", "pending", 4, 4), ("j2", "meena", "pending", 8, 8),
            ("j3", "arun", "pending", 20, 5), ("j4", "selvi", "sent", 60, 26)]
    for jid, key, status, pressed, slot in spec:
        db.add("follow_up_jobs", id=jid, tenant_id=TENANT, lead_id=f"l-{key}", cadence="callback", status=status,
               scheduled_for=_iso(slot), pressed_one_at=_iso(pressed), voice_campaign_id="camp1",
               updated_at=_iso(26 if status == "sent" else 0))
    db.add("call_logs", id="cl4", tenant_id=TENANT, lead_id="l-selvi", caller_id=KUMAR, status="completed",
           outcome="connected", follow_up_job_id="j4", created_at=_iso(26))
    return db


def _list(db, ctx=None, now=NOW):
    ctx = ctx or {"tenant_id": TENANT, "role": "caller", "caller_id": LAKSHMI, "permissions": []}
    with patch.object(interested_pool.call_rules, "hides_numbers", return_value=False):
        return interested_pool.list_interested(db, TENANT, ctx, now)


def _ids(items):
    return [i["job_id"] for i in items]


def test_groups_waiting_mine_others_done():
    out = _list(_world())
    assert _ids(out["waiting"]) == ["j1"] and _ids(out["mine"]) == ["j2"]
    assert _ids(out["others"]) == ["j3"] and _ids(out["done_today"]) == ["j4"]
    assert out["waiting"][0]["campaign_name"] == "Pongal offer" and out["others"][0]["owner_name"] == "Kumar"
    assert out["done_today"][0]["called"] and out["done_today"][0]["last_call"]["outcome"] == "connected"


def test_untagged_callbacks_are_not_listed():
    db = _world()
    db.add("leads", id="l-x", tenant_id=TENANT, name="Xavier", phone="919800000000", assigned_to=None)
    db.add("follow_up_jobs", id="jx", tenant_id=TENANT, lead_id="l-x", cadence="callback", status="pending",
           scheduled_for=_iso(1), voice_campaign_id=None, updated_at=_iso(0))
    out = _list(db)
    assert "jx" not in sum((_ids(out[k]) for k in ("waiting", "mine", "others", "done_today")), [])


def test_phone_masked_until_mine():
    out = _list(_world())
    assert out["waiting"][0]["phone"] == call_rules.mask_phone(PHONES["ravi"])
    assert out["others"][0]["phone"] == call_rules.mask_phone(PHONES["arun"])
    assert out["mine"][0]["phone"] == PHONES["meena"]


def test_owner_sees_full_numbers():
    out = _list(_world(), {"tenant_id": TENANT, "role": "owner", "caller_id": None, "permissions": []})
    phones = {i["job_id"]: i["phone"] for k in ("waiting", "others") for i in out[k]}   # no caller id: Meena is "others"
    assert phones == {"j1": PHONES["ravi"], "j2": PHONES["meena"], "j3": PHONES["arun"]}


def test_bulk_calls_manage_sees_full_numbers():
    out = _list(_world(), {"tenant_id": TENANT, "role": "caller", "caller_id": LAKSHMI,
                           "permissions": ["bulk_calls.manage"]})
    assert out["waiting"][0]["phone"] == PHONES["ravi"]


def test_hide_numbers_rule_masks_even_mine():
    ctx = {"tenant_id": TENANT, "role": "caller", "caller_id": LAKSHMI, "permissions": []}
    with patch.object(interested_pool.call_rules, "hides_numbers", return_value=True):
        out = interested_pool.list_interested(_world(), TENANT, ctx, NOW)
    assert out["mine"][0]["phone"] == call_rules.mask_phone(PHONES["meena"])


def test_take_over_at_and_can_take():
    db = _world()
    early = _list(db, now=NOW)["others"][0]
    assert early["can_take"] is False
    assert early["take_over_at"] == (T0 - timedelta(minutes=5) + timedelta(minutes=15)).isoformat()   # 10:16
    late = _list(db, now=T0 + timedelta(minutes=11))["others"][0]                                      # 10:17
    assert late["can_take"] is True


def test_waiting_rows_can_be_taken_and_mine_cannot():
    out = _list(_world())
    assert out["waiting"][0]["can_take"] is True and out["mine"][0]["can_take"] is False
    nobody = _list(_world(), {"tenant_id": TENANT, "role": "owner", "caller_id": None, "permissions": []})
    assert nobody["waiting"][0]["can_take"] is False


def test_called_row_never_offers_take_over():
    db = _world()
    db.add("call_logs", id="cl3", tenant_id=TENANT, lead_id="l-arun", caller_id=KUMAR, status="completed",
           outcome="no_answer", created_at=_iso(-4))     # after the slot
    row = _list(db, now=T0 + timedelta(minutes=24))["others"][0]                                       # 10:30
    assert row["called"] is True and row["can_take"] is False and row["take_over_at"] is None


def test_waiting_oldest_first_and_other_lists_newest_first():
    db = _world()
    db.add("leads", id="l-old", tenant_id=TENANT, name="Old", phone="919855555555", assigned_to=None)
    db.add("follow_up_jobs", id="j0", tenant_id=TENANT, lead_id="l-old", cadence="callback", status="pending",
           scheduled_for=_iso(30), pressed_one_at=_iso(30), voice_campaign_id="camp1", updated_at=_iso(0))
    assert _ids(_list(db)["waiting"]) == ["j0", "j1"]


def test_waiting_count():
    assert interested_pool.waiting_count(_world(), TENANT) == 1


def test_interested_routes_come_before_the_campaign_id_route():
    from app.routes import voice_campaigns
    paths = [r.path for r in voice_campaigns.router.routes if "GET" in getattr(r, "methods", ())]
    assert paths.index("/interested") < paths.index("/{campaign_id}")
    assert paths.index("/interested/count") < paths.index("/{campaign_id}")


def test_blocked_or_deleted_people_are_never_listed_or_counted():
    """Review fix: a blocked or deleted lead is not offered to the team (same rule as the alerts)."""
    db = _world()
    db.add("leads", id="l-b", tenant_id=TENANT, name="Blocked", phone="919800000001", assigned_to=None,
           blocked_at=_iso(100))
    db.add("leads", id="l-d", tenant_id=TENANT, name="Deleted", phone="919800000002", assigned_to=None,
           deleted_at=_iso(100))
    for jid, lid in (("jb", "l-b"), ("jd", "l-d")):
        db.add("follow_up_jobs", id=jid, tenant_id=TENANT, lead_id=lid, cadence="callback", status="pending",
               scheduled_for=_iso(2), pressed_one_at=_iso(2), voice_campaign_id="camp1", updated_at=_iso(0))
    out = _list(db)
    assert _ids(out["waiting"]) == ["j1"]
    assert interested_pool.waiting_count(db, TENANT) == 1


def test_an_old_call_linked_to_a_pulled_forward_row_does_not_count_as_called():
    """Review fix: a call-back pulled forward by a new press keeps its id; the call made before the press is old news."""
    db = _world()
    db.add("call_logs", id="cl-old", tenant_id=TENANT, lead_id="l-arun", caller_id=KUMAR, status="completed",
           follow_up_job_id="j3", created_at=_iso(300))
    arun = _list(db)["others"][0]
    assert arun["called"] is False and arun["take_over_at"] is not None


def test_a_call_back_from_an_incoming_call_is_tagged_called_back():
    """Migration 387: Ravi rang the Bulk Calls number back; his row says so, a press of 1 does not."""
    db = _world()
    db.rows("follow_up_jobs")[0]["message_preview"] = "Called back on the bulk call: Pongal offer"
    db.rows("follow_up_jobs")[1]["message_preview"] = "Pressed 1 on the bulk call: Pongal offer"
    out = _list(db)
    assert out["waiting"][0]["called_back"] is True and out["mine"][0]["called_back"] is False
