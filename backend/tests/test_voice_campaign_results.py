"""Bulk Calls: turning Piopiy's messages into a result, and the two addresses Piopiy calls.

The payloads are the ones a real test call produced on 30 Nov 2026 (lead tag swapped for our row id).
"""
import copy
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.services import voice_campaign_results as results  # noqa: E402
from app.services.voice_campaign_common import (  # noqa: E402
    CALLS, CAMPAIGNS, DIALING, CALL_DONE, QUEUED, INTERESTED, NOT_INTERESTED, NO_ANSWER,
)

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER_TENANT = "bbbbbbbb-0000-0000-0000-000000000002"
CAMPAIGN = "cccccccc-0000-0000-0000-000000000003"
ROW = "dddddddd-0000-0000-0000-000000000004"
LEAD = "eeeeeeee-0000-0000-0000-000000000005"
PHONE = "919345679286"
SECRET = "test-piopiy-secret-" + "x" * 20  # the hooks refuse a secret under 32 characters

KEYPRESS = {
    "app_id": "a9985993-ae40-4d14-8255-4f7cc3bc938e", "org_id": "ddd8bcca-b592-49c3-a114-54c0982d4986",
    "dtmf": "1", "to": PHONE, "from": "917948568665",
    "call_id": "8f18b124-3e00-489b-946c-842d98bc86e0", "digits": "1",
}
REPORT_ANSWERED = {
    "version": "1.3.2", "call_id": "8f18b124-3e00-489b-946c-842d98bc86e0", "leg": "a", "direction": "outbound",
    "timestamps": {
        "start": {"utc_iso": "2026-11-30T15:20:22.181Z"},
        "answer": {"utc_iso": "2026-11-30T15:20:31.061Z"},
        "end": {"utc_iso": "2026-11-30T15:20:40.181Z"},
    },
    "duration": 18, "status": "answered",
    "disconnect_info": {"answered": True, "reason_code": "SYSTEM_HANGUP_NORMAL"},
    "billing": {"currency": "INR", "interval_sec": 60,
                "voice": {"billed_sec": 9, "call_rate": "0.39", "billed_amount": "0.39"}, "balance": "282.55"},
    "caller_id": "917948568665", "to": PHONE, "api_init": True,
    "request_id": "2286a39f-e716-4856-9b09-ce5070884318",
    "variables": {"vc_row": ROW},
}
REPORT_UNANSWERED = {
    **{k: v for k, v in REPORT_ANSWERED.items() if k not in ("timestamps", "billing", "disconnect_info")},
    "timestamps": {"start": {"utc_iso": "2026-11-30T15:22:26.601Z"}, "end": {"utc_iso": "2026-11-30T15:22:51.001Z"}},
    "duration": 25, "status": "unanswered",
    "disconnect_info": {"answered": False, "reason_code": "LEG_A_NO_ANSWER"},
    "billing": {"currency": "INR", "interval_sec": 60, "voice": {"billed_sec": 0, "call_rate": 0}},
}


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    """The few supabase query-builder calls the code under test makes, over plain lists of dicts."""

    def __init__(self, db, table):
        self.db, self.table = db, table
        self.filters, self.op, self.payload, self.single, self.cap = [], "select", None, False, None

    def select(self, *_a, **_k):
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def in_(self, col, vals):
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def is_(self, col, _null):
        self.filters.append(lambda r: r.get(col) is None)
        return self

    def limit(self, n):
        self.cap = n
        return self

    def maybe_single(self):
        self.single = True
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        if self.op == "insert":
            new = [dict(p) for p in (self.payload if isinstance(self.payload, list) else [self.payload])]
            for i, row in enumerate(new):
                row.setdefault("id", f"new-{self.table}-{len(rows) + i}")
            rows.extend(new)
            return _Result(new)
        hit = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == "update":
            for r in hit:
                r.update(self.payload)
            return _Result([dict(r) for r in hit])
        if self.cap is not None:
            hit = hit[: self.cap]
        if self.single:
            return _Result(dict(hit[0]) if hit else None)
        return _Result([dict(r) for r in hit])


class FakeDB:
    def __init__(self, **tables):
        self.tables = {k: copy.deepcopy(v) for k, v in tables.items()}

    def table(self, name):
        return _Query(self, name)


def _row(**over):
    row = {"id": ROW, "campaign_id": CAMPAIGN, "tenant_id": TENANT, "lead_id": LEAD, "phone": PHONE,
           "name": "Lakshmi", "status": DIALING, "result": None, "digits": None, "hangup_reason": None}
    row.update(over)
    return row


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB(**{
        CALLS: [_row()],
        CAMPAIGNS: [{"id": CAMPAIGN, "tenant_id": TENANT, "name": "New year offer"}],
        "leads": [{"id": LEAD, "tenant_id": TENANT, "phone": PHONE, "assigned_to": "caller-1", "segment": "B"}],
        "follow_up_jobs": [],
    })
    monkeypatch.setattr(results, "get_supabase", lambda: fake)
    monkeypatch.setattr(results, "new_lead_score_and_segment", lambda _t: (0, "C"))
    return fake


def _call(db):
    return db.tables[CALLS][0]


# ---- the one rule ----

@pytest.mark.parametrize("status,digits,expected", [
    ("answered", "1", INTERESTED),
    ("answered", " 1 ", INTERESTED),
    ("answered", None, NOT_INTERESTED),
    ("answered", "2", NOT_INTERESTED),
    ("answered", "", NOT_INTERESTED),
    ("unanswered", None, NO_ANSWER),
    ("unanswered", "1", NO_ANSWER),      # a key press without an answered call cannot be real
    ("busy", None, NO_ANSWER),
    ("failed", None, NO_ANSWER),
    (None, None, NO_ANSWER),
])
def test_classify(status, digits, expected):
    assert results.classify(status, digits) == expected


# ---- key press, then report ----

def test_pressed_1_then_answered_report_is_interested_and_reaches_telecallers(db):
    assert results.record_keypress(ROW, KEYPRESS) is True
    assert _call(db)["digits"] == "1" and _call(db)["status"] == DIALING

    assert results.record_report(ROW, REPORT_ANSWERED) is True
    call = _call(db)
    assert (call["status"], call["result"]) == (CALL_DONE, INTERESTED)
    assert call["billed_seconds"] == 9 and call["cost_inr"] == 0.39
    assert call["piopiy_call_id"] == REPORT_ANSWERED["call_id"]
    assert call["hangup_reason"] == "SYSTEM_HANGUP_NORMAL"
    assert call["answered_at"] == "2026-11-30T15:20:31.061Z" and call["ended_at"] == "2026-11-30T15:20:40.181Z"

    jobs = db.tables["follow_up_jobs"]
    assert len(jobs) == 1
    assert jobs[0]["lead_id"] == LEAD and jobs[0]["tenant_id"] == TENANT
    assert (jobs[0]["channel"], jobs[0]["cadence"], jobs[0]["status"]) == ("phone", "callback", "pending")
    assert "New year offer" in jobs[0]["message_preview"]


def test_answered_without_a_key_is_not_interested_and_makes_no_callback(db):
    assert results.record_report(ROW, REPORT_ANSWERED) is True
    assert _call(db)["result"] == NOT_INTERESTED
    assert db.tables["follow_up_jobs"] == []


def test_unanswered_report_is_no_answer_and_costs_nothing(db):
    assert results.record_report(ROW, REPORT_UNANSWERED) is True
    call = _call(db)
    assert (call["status"], call["result"]) == (CALL_DONE, NO_ANSWER)
    assert call["billed_seconds"] == 0 and call["cost_inr"] == 0
    assert call["hangup_reason"] == "LEG_A_NO_ANSWER"
    assert db.tables["follow_up_jobs"] == []


# ---- Piopiy itself dropped the call (3 Dec 2026: a record step on an account without recording) ----

# Measured 3 Dec 2026: answered at :37.201, ended at :37.241, reason UNKNOWN, a new application_error key.
REPORT_DROPPED = {
    **REPORT_ANSWERED,
    "application_error": {"message": "Recording not enabled"},
    "disconnect_info": {"answered": True, "reason_code": "UNKNOWN"},
}


def test_a_call_piopiy_dropped_before_any_key_is_no_answer_so_it_can_be_called_again(db, caplog):
    with caplog.at_level("WARNING", logger="app.services.voice_campaign_results"):
        assert results.record_report(ROW, REPORT_DROPPED) is True
    call = _call(db)
    assert (call["status"], call["result"]) == (CALL_DONE, NO_ANSWER)
    assert call["hangup_reason"] == results.PIOPIY_ERROR
    assert db.tables["follow_up_jobs"] == []
    assert "Recording not enabled" in caplog.text


def test_a_key_press_before_piopiy_dropped_the_call_still_counts(db):
    results.record_keypress(ROW, KEYPRESS)
    assert results.record_report(ROW, REPORT_DROPPED) is True
    assert _call(db)["result"] == INTERESTED
    assert len(db.tables["follow_up_jobs"]) == 1


@pytest.mark.parametrize("empty", [None, "", {}, []])
def test_an_empty_application_error_is_an_ordinary_answered_call(db, empty):
    assert results.record_report(ROW, {**REPORT_ANSWERED, "application_error": empty}) is True
    call = _call(db)
    assert call["result"] == NOT_INTERESTED and call["hangup_reason"] == "SYSTEM_HANGUP_NORMAL"


def test_piopiy_error_text_in_the_log_is_cut_short(caplog):
    with caplog.at_level("WARNING", logger="app.services.voice_campaign_results"):
        assert results.dropped_by_piopiy({"application_error": "x" * 900}, row_id=ROW) is True
    assert "x" * 200 in caplog.text and "x" * 201 not in caplog.text


# ---- repeats, wrong order, forgeries ----

def test_same_report_twice_changes_nothing_and_makes_one_callback(db):
    results.record_keypress(ROW, KEYPRESS)
    assert results.record_report(ROW, REPORT_ANSWERED) is True
    assert results.record_report(ROW, REPORT_ANSWERED) is False
    assert len(db.tables["follow_up_jobs"]) == 1


def test_a_later_unanswered_report_cannot_downgrade_an_interested_lead(db):
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    assert results.record_report(ROW, REPORT_UNANSWERED) is False
    assert _call(db)["result"] == INTERESTED


def test_key_press_arriving_after_the_report_upgrades_to_interested(db):
    results.record_report(ROW, REPORT_ANSWERED)
    assert _call(db)["result"] == NOT_INTERESTED
    assert results.record_keypress(ROW, KEYPRESS) is True
    assert _call(db)["result"] == INTERESTED
    assert len(db.tables["follow_up_jobs"]) == 1


def test_real_report_replaces_the_stuck_call_placeholder(db):
    _call(db).update({"status": CALL_DONE, "result": NO_ANSWER, "hangup_reason": "no_report"})
    results.record_keypress(ROW, KEYPRESS)
    assert results.record_report(ROW, REPORT_ANSWERED) is True
    assert _call(db)["result"] == INTERESTED


def test_message_for_a_different_phone_number_is_ignored(db):
    forged_key = {**KEYPRESS, "to": "919999999999"}
    forged_report = {**REPORT_ANSWERED, "to": "919999999999"}
    assert results.record_keypress(ROW, forged_key) is False
    assert results.record_report(ROW, forged_report) is False
    assert _call(db)["status"] == DIALING and _call(db)["digits"] is None


def test_unknown_row_and_queued_row_are_ignored(db):
    assert results.record_report("ffffffff-0000-0000-0000-00000000000f", REPORT_ANSWERED) is False
    _call(db)["status"] = QUEUED
    assert results.record_report(ROW, REPORT_ANSWERED) is False
    assert _call(db)["status"] == QUEUED


def test_first_key_wins(db):
    results.record_keypress(ROW, {**KEYPRESS, "digits": "2", "dtmf": "2"})
    results.record_keypress(ROW, KEYPRESS)
    assert _call(db)["digits"] == "2"


def _press_one_and_report(db):
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)


def test_pressed_one_row_is_tagged(db):
    _press_one_and_report(db)
    job = db.tables["follow_up_jobs"][0]
    assert job["voice_campaign_id"] == CAMPAIGN and job["pressed_one_at"]
    assert job["scheduled_for"] == job["pressed_one_at"]


def test_existing_pending_callback_is_pulled_forward_and_tagged(db):
    """Review focus 1: Ravi already had a call-back for tomorrow and now presses 1. The old press was swallowed."""
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    db.tables["follow_up_jobs"].append({
        "id": "job-1", "lead_id": LEAD, "tenant_id": TENANT, "cadence": "callback", "status": "pending",
        "scheduled_for": tomorrow, "message_preview": "Call back tomorrow",
        "due_notified_at": "x", "claimable_notified_at": "y", "late_alerted_at": "z"})
    _press_one_and_report(db)
    jobs = db.tables["follow_up_jobs"]
    assert len(jobs) == 1
    job = jobs[0]
    assert job["id"] == "job-1" and job["voice_campaign_id"] == CAMPAIGN
    assert job["scheduled_for"] == job["pressed_one_at"] != tomorrow
    assert job["message_preview"].startswith("Pressed 1 on the bulk call")
    assert job["message_preview"].endswith(" · Call back tomorrow")  # the telecaller's own note is kept
    assert job["due_notified_at"] is None and job["claimable_notified_at"] is None and job["late_alerted_at"] is None


@pytest.fixture
def auto_db(db, monkeypatch):
    """Campaign set to give interested people to a free telecaller; Ravi has no owner yet."""
    db.tables[CAMPAIGNS][0]["interested_assign"] = "auto"
    db.tables["leads"][0]["assigned_to"] = None
    db.free, db.notified, db.picked = LAKSHMI, [], []

    def fake_pick(_db, tenant_id, **kwargs):
        db.picked.append(tenant_id)
        return dict(db.free) if db.free else None

    def fake_assign(_db, lead_id, tenant_id, caller, **kwargs):
        assert kwargs.get("notify") is False
        db.tables["leads"][0]["assigned_to"] = caller["id"]
        return caller["id"]

    monkeypatch.setattr(results, "pick_free_telecaller", fake_pick)
    monkeypatch.setattr(results, "_assign_to", fake_assign)
    monkeypatch.setattr(results, "notify_user", lambda *a, **k: db.notified.append((a, k)))
    return db


def test_auto_gives_to_free_telecaller(auto_db):
    _press_one_and_report(auto_db)
    assert auto_db.tables["leads"][0]["assigned_to"] == LAKSHMI["id"]
    assert len(auto_db.notified) == 1
    args, kwargs = auto_db.notified[0]
    assert args[:3] == (TENANT, "user-lakshmi", "bulk_interested_assigned")
    assert f"[lead_id:{LEAD}]" in args[4] and kwargs["push_url"] == "/dashboard/call-iq/bulk-calls/interested"


def test_auto_with_nobody_free_leaves_unowned(auto_db):
    auto_db.free = None
    _press_one_and_report(auto_db)
    assert auto_db.tables["leads"][0]["assigned_to"] is None and auto_db.notified == []
    assert auto_db.tables["follow_up_jobs"][0]["voice_campaign_id"] == CAMPAIGN


def test_auto_keeps_existing_owner_and_tells_them(auto_db):
    auto_db.tables["leads"][0]["assigned_to"] = "kumar"
    auto_db.tables["callers"] = [{"id": "kumar", "tenant_id": TENANT, "user_id": "user-kumar"}]
    _press_one_and_report(auto_db)
    assert auto_db.picked == [] and auto_db.tables["leads"][0]["assigned_to"] == "kumar"
    assert [a[:3] for a, _ in auto_db.notified] == [(TENANT, "user-kumar", "bulk_interested_assigned")]


def test_shared_owned_lead_tells_the_owner(auto_db):
    auto_db.tables[CAMPAIGNS][0]["interested_assign"] = "shared"
    auto_db.tables["leads"][0]["assigned_to"] = "kumar"
    auto_db.tables["callers"] = [{"id": "kumar", "tenant_id": TENANT, "user_id": "user-kumar"}]
    _press_one_and_report(auto_db)
    assert [a[1] for a, _ in auto_db.notified] == ["user-kumar"]


def test_auto_blocked_lead_is_assigned_but_nobody_is_notified(auto_db):
    auto_db.tables["leads"][0]["blocked_at"] = "2026-12-01T00:00:00+00:00"
    _press_one_and_report(auto_db)
    assert auto_db.tables["leads"][0]["assigned_to"] == LAKSHMI["id"] and auto_db.notified == []


def test_auto_failure_never_raises_and_still_labels_callback(auto_db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db blip")
    monkeypatch.setattr(results, "pick_free_telecaller", boom)
    auto_db.tables["leads"][0]["call_status"] = "new"
    _press_one_and_report(auto_db)
    assert len(auto_db.tables["follow_up_jobs"]) == 1 and auto_db.tables["leads"][0]["call_status"] == "callback"


def test_shared_never_assigns_even_with_switch_on(auto_db, monkeypatch):
    """Review focus 5: the client's general auto-assign switch is on, the campaign says shared: campaign wins."""
    auto_db.tables[CAMPAIGNS][0]["interested_assign"] = "shared"
    monkeypatch.setattr(results, "pick_free_telecaller", lambda *a, **k: pytest.fail("must not pick"))
    _press_one_and_report(auto_db)
    assert auto_db.tables["leads"][0]["assigned_to"] is None and auto_db.notified == []
    assert not hasattr(results, "maybe_assign_lead")


def test_interested_person_who_is_not_a_lead_yet_becomes_one_in_the_same_tenant(db):
    _call(db)["lead_id"] = None
    db.tables["leads"].clear()
    db.tables["leads"].append({"id": "other", "tenant_id": OTHER_TENANT, "phone": PHONE})  # must NOT be reused
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    mine = [l for l in db.tables["leads"] if l["tenant_id"] == TENANT]
    assert len(mine) == 1 and mine[0]["phone"] == f"+{PHONE}"  # the way every other lead is stored
    assert _call(db)["lead_id"] == mine[0]["id"]
    assert db.tables["follow_up_jobs"][0]["lead_id"] == mine[0]["id"]
    assert db.tables["follow_up_jobs"][0]["tenant_id"] == TENANT


def test_a_lead_stored_with_a_plus_sign_is_reused_not_duplicated(db):
    """Regression: leads are saved as '+919…' (routes/upload.py) but a call row holds '919…'.
    Looking for the bare digits only missed the lead and made a second one."""
    _call(db)["lead_id"] = None
    db.tables["leads"][0]["phone"] = f"+{PHONE}"
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    assert len(db.tables["leads"]) == 1
    assert _call(db)["lead_id"] == LEAD
    assert db.tables["follow_up_jobs"][0]["lead_id"] == LEAD


# ---- the lead's "callback" label matches reality ----

def _lead(db):
    return [l for l in db.tables["leads"] if l["tenant_id"] == TENANT][0]


def test_a_brand_new_lead_who_gets_a_call_back_is_labelled_callback(db):
    _call(db)["lead_id"] = None
    db.tables["leads"].clear()
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    assert len(db.tables["follow_up_jobs"]) == 1 and _lead(db)["call_status"] == "callback"


def test_a_lead_already_in_the_crm_who_gets_a_call_back_is_labelled_callback(db):
    """The same thing a telecaller's own "call back later" button does (routes/follow_ups.py)."""
    _lead(db)["call_status"] = "new"
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    assert len(db.tables["follow_up_jobs"]) == 1 and _lead(db)["call_status"] == "callback"


@pytest.mark.parametrize("closed", [
    {"call_status": "converted"}, {"call_status": "dnc"}, {"call_status": "unreachable"},
    {"call_status": "disqualified"}, {"call_status": "wrong_number"},
    {"call_status": "new", "converted_at": "2026-11-20T10:00:00+00:00"},
])
def test_a_closed_or_converted_customer_keeps_their_label_when_a_call_back_is_made(db, closed):
    _lead(db).update(closed)
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    assert len(db.tables["follow_up_jobs"]) == 1          # the telecaller still gets the call-back
    assert _lead(db)["call_status"] == closed["call_status"]


def test_an_interested_lead_with_a_call_back_already_waiting_keeps_their_label(db):
    _lead(db)["call_status"] = "new"
    db.tables["follow_up_jobs"].append(
        {"id": "job-1", "tenant_id": TENANT, "lead_id": LEAD, "cadence": "callback", "status": "pending"})
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    assert len(db.tables["follow_up_jobs"]) == 1 and _lead(db)["call_status"] == "new"


# ---- the two addresses Piopiy calls ----

@pytest.fixture
def client(db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routes import voice_campaign_hooks as hooks

    kicked = []

    async def fake_kick():
        kicked.append(1)

    monkeypatch.setattr(settings, "piopiy_webhook_secret", SECRET)
    monkeypatch.setattr(hooks, "_kick_dispatcher", fake_kick)
    app = FastAPI()
    app.include_router(hooks.router, prefix="/api/v1/voice-campaigns/hooks")
    test_client = TestClient(app)
    test_client.kicked = kicked
    return test_client


BASE = "/api/v1/voice-campaigns/hooks"


def test_wrong_secret_is_refused_and_writes_nothing(client, db):
    assert client.post(f"{BASE}/nope/keypress?row={ROW}", json=KEYPRESS).status_code == 404
    assert client.post(f"{BASE}/nope/cdr", json=REPORT_ANSWERED).status_code == 404
    assert _call(db)["status"] == DIALING and _call(db)["digits"] is None


def test_unset_secret_refuses_everything(client, monkeypatch):
    monkeypatch.setattr(settings, "piopiy_webhook_secret", None)
    assert client.post(f"{BASE}/{SECRET}/cdr", json=REPORT_ANSWERED).status_code == 404
    assert client.post(f"{BASE}/None/cdr", json=REPORT_ANSWERED).status_code == 404


def test_keypress_address_saves_the_digit_and_tells_piopiy_to_hang_up(client, db):
    res = client.post(f"{BASE}/{SECRET}/keypress?row={ROW}", json=KEYPRESS)
    assert res.status_code == 200 and res.json() == [{"action": "hangup"}]
    assert _call(db)["digits"] == "1"


def test_keypress_with_a_bad_row_id_still_ends_the_call_cleanly(client, db):
    res = client.post(f"{BASE}/{SECRET}/keypress?row=not-a-uuid", json=KEYPRESS)
    assert res.status_code == 200 and res.json() == [{"action": "hangup"}]
    assert _call(db)["digits"] is None


def test_report_address_sets_the_result_and_starts_the_next_call(client, db):
    client.post(f"{BASE}/{SECRET}/keypress?row={ROW}", json=KEYPRESS)
    res = client.post(f"{BASE}/{SECRET}/cdr", json=REPORT_ANSWERED)
    assert res.status_code == 200 and res.json() == {"ok": True}
    assert _call(db)["result"] == INTERESTED
    assert client.kicked == [1]


def test_report_for_a_call_that_is_not_ours_is_accepted_and_ignored(client, db):
    not_ours = {**REPORT_ANSWERED, "variables": {"lead_id": "TEST_3"}}
    assert client.post(f"{BASE}/{SECRET}/cdr", json=not_ours).status_code == 200
    assert _call(db)["status"] == DIALING
    assert client.kicked == []


def test_bodies_that_are_not_a_json_object_are_refused(client):
    assert client.post(f"{BASE}/{SECRET}/cdr", content=b"not json",
                       headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post(f"{BASE}/{SECRET}/cdr", json=[1, 2]).status_code == 400


def test_oversized_body_is_refused(client):
    big = {**REPORT_ANSWERED, "pad": "x" * 70_000}
    assert client.post(f"{BASE}/{SECRET}/cdr", json=big).status_code == 413


def test_notify_address_is_a_quiet_ok(client):
    assert client.post(f"{BASE}/{SECRET}/notify", json={"status": "ringing"}).json() == {"ok": True}


# ---- review fixes ----

def test_a_real_report_wins_over_a_start_we_wrongly_closed_as_failed(db):
    """Our request to Piopiy timed out, so the dispatcher closed the row, but Piopiy HAD placed the
    call. Lakshmi answered and pressed 1: that must not be thrown away."""
    _call(db).update(status="done", result="no_answer", hangup_reason="start_failed:0")
    assert results.record_keypress(ROW, KEYPRESS) is True
    assert results.record_report(ROW, REPORT_ANSWERED) is True
    assert (_call(db)["status"], _call(db)["result"]) == ("done", "interested")
    assert len(db.tables["follow_up_jobs"]) == 1
    assert results.record_report(ROW, REPORT_ANSWERED) is False  # a repeat changes nothing


def test_key_press_and_report_landing_at_the_same_instant_still_ends_interested(db, monkeypatch):
    """The report closes the row as not_interested between the key press handler's read and its write."""
    real_table = db.table

    def table(name):
        q = real_table(name)
        real_execute = q.execute

        def execute():
            if q.op == "update" and q.payload == {"digits": "1"}:
                _call(db).update(status="done", result="not_interested", hangup_reason="NORMAL_CLEARING")
            return real_execute()
        q.execute = execute
        return q

    monkeypatch.setattr(db, "table", table)
    assert results.record_keypress(ROW, KEYPRESS) is True
    assert (_call(db)["result"], _call(db)["digits"]) == ("interested", "1")
    assert len(db.tables["follow_up_jobs"]) == 1


def test_the_secret_word_never_reaches_a_log_line():
    import logging
    from app.routes import voice_campaign_hooks as hooks

    path = "/api/v1/voice-campaigns/hooks/TOPSECRETWORD/keypress?row=abc"
    assert hooks.hide_secret(path) == "/api/v1/voice-campaigns/hooks/***/keypress?row=abc"
    assert hooks.hide_secret("/api/v1/voice-campaigns/123/start") == "/api/v1/voice-campaigns/123/start"
    for page in ("check/TOKEN", "check/TOKEN/place", "leave/TOKEN", "me/open/TOKEN", "screen/TOKEN"):
        assert hooks.hide_secret(f"/api/v1/public/attendance/{page}") == f"/api/v1/public/attendance/{page.replace('TOKEN', '***')}"
    assert hooks.hide_secret("/api/v1/public/attendance/me/selfie/12") == "/api/v1/public/attendance/me/selfie/12"

    # uvicorn's access line: ('1.2.3.4:5', 'POST', <path>, '1.1', 200)
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "POST", path, "1.1", 200), None)
    access = logging.getLogger("uvicorn.access")
    assert all(f.filter(record) for f in access.filters)
    assert "TOPSECRETWORD" not in record.getMessage() and "hooks/***/keypress" in record.getMessage()


def test_a_short_configured_secret_opens_nothing(db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.config import settings
    from app.routes import voice_campaign_hooks as hooks

    monkeypatch.setattr(settings, "piopiy_webhook_secret", "short")
    app = FastAPI()
    app.include_router(hooks.router, prefix="/hooks")
    assert TestClient(app).post("/hooks/short/cdr", json={}).status_code == 404


# ---- live connect (migration 360): a press of 1 rings a telecaller instead of ending the call ----
# Payload shapes are from 7 real calls on 1 Dec 2026. Piopiy treats the telecaller's side as a second
# call, "leg b", with its own report; its `variables` are the metadata we put on the connect step.
CALLER = "ffffffff-0000-0000-0000-000000000006"       # Lakshmi, the telecaller
OTHER_ROW = "dddddddd-0000-0000-0000-000000000099"
TELECALLER_PHONE = "919840011223"
LAKSHMI = {"id": CALLER, "name": "Lakshmi", "phone": TELECALLER_PHONE, "user_id": "user-lakshmi"}

REPORT_LEG_B_ANSWERED = {
    "version": "1.3.2", "conversation_id": KEYPRESS["call_id"], "call_id": "893f8300-2f78-4980-b30c-e63027fb5643",
    "leg": "b", "direction": "outbound", "duration": 22, "status": "answered",
    "timestamps": {"start": {"utc_iso": "2026-12-01T04:12:36.481Z"}, "answer": {"utc_iso": "2026-12-01T04:12:42.861Z"},
                   "bridge": {"utc_iso": "2026-12-01T04:12:42.901Z"}, "end": {"utc_iso": "2026-12-01T04:12:58.581Z"}},
    "disconnect_info": {"leg": "b", "answered": True, "bridged": True, "reason_code": "REMOTE_PARTY_HANGUP"},
    "billing": {"interval_sec": 60, "voice": {"billed_sec": 16, "call_rate": "0.39", "billed_amount": "0.39"}},
    "caller_id": "917948568665", "to": TELECALLER_PHONE,
    "variables": {"vc_row": ROW, "vc_leg": "b"},
}
REPORT_LEG_B_MISSED = {
    **{k: v for k, v in REPORT_LEG_B_ANSWERED.items() if k not in ("timestamps", "billing", "disconnect_info")},
    "duration": 20, "status": "unanswered",
    "timestamps": {"start": {"utc_iso": "2026-12-01T04:18:38.000Z"}, "end": {"utc_iso": "2026-12-01T04:18:58.000Z"}},
    "disconnect_info": {"leg": "b", "answered": False, "bridged": False, "reason_code": "LEG_B_NO_ANSWER"},
    "billing": {"interval_sec": 60, "voice": {"billed_sec": 0, "call_rate": "0.39"}},
}
REPORT_LEG_A_BRIDGED = {
    **REPORT_ANSWERED,
    "disconnect_info": {"leg": "a", "answered": True, "bridged": True, "reason_code": "LOCAL_PARTY_HANGUP"},
    "billing": {"interval_sec": 60, "voice": {"billed_sec": 31, "call_rate": "0.39", "billed_amount": "0.39"}},
}
REPORT_LEG_A_NOT_BRIDGED = {
    **REPORT_ANSWERED,
    "disconnect_info": {"leg": "a", "answered": True, "bridged": False, "other_leg_raw_cause": "NO_ANSWER",
                        "reason_code": "REMOTE_PARTY_HANGUP"},
    "billing": {"interval_sec": 60, "voice": {"billed_sec": 25, "call_rate": "0.39", "billed_amount": "0.39"}},
}


@pytest.fixture
def connect_db(db, monkeypatch):
    """The same call, on a campaign set to ring a telecaller, with Lakshmi free and the lead unassigned."""
    db.tables[CAMPAIGNS][0].update({"on_interested": "connect", "caller_id": "917948568665"})
    db.tables["leads"][0]["assigned_to"] = None
    db.picked, db.assigned = [], []

    def fake_pick(_db, tenant_id, *, prefer_caller_id=None, exclude=(), now=None):
        db.picked.append((tenant_id, prefer_caller_id))
        free = [t for t in db.free if t["id"] not in exclude]
        return dict(free[0]) if free else None

    db.free = [LAKSHMI]

    def fake_assign(_db, lead_id, tenant_id, caller, **kwargs):
        db.assigned.append((lead_id, tenant_id, caller["id"], kwargs.get("reason")))
        return caller["id"]

    monkeypatch.setattr(results, "pick_free_telecaller", fake_pick)
    monkeypatch.setattr(results, "_assign_to", fake_assign)
    return db


def _jobs(db):
    return db.tables["follow_up_jobs"]


def test_press_1_on_a_connect_campaign_rings_the_free_telecaller(connect_db):
    reply = results.handle_keypress(ROW, KEYPRESS)

    assert reply == [{
        "action": "connect",
        "params": {"caller_id": "917948568665", "strategy": "sequential",
                   "options": {"ring_timeout_sec": 20}, "metadata": {"vc_row": ROW, "vc_leg": "b"}},
        "endpoints": [{"type": "pstn", "number": TELECALLER_PHONE}],
    }]
    call = _call(connect_db)
    assert call["status"] == DIALING and call["digits"] == "1"       # the call is still up
    assert (call["connect_status"], call["connect_caller_id"], call["connect_phone"]) == ("ringing", CALLER, TELECALLER_PHONE)
    assert call["connect_started_at"]
    assert connect_db.picked == [(TENANT, None)]
    assert connect_db.assigned == [(LEAD, TENANT, CALLER, "bulk_call_connect")]   # Lakshmi sees Ravi as her lead at once
    assert _jobs(connect_db) == []                                    # no call-back yet: they may talk now


def test_press_1_on_a_callback_campaign_still_just_hangs_up(db, monkeypatch):
    monkeypatch.setattr(results, "pick_free_telecaller", lambda *a, **k: pytest.fail("must not pick anyone"))
    assert results.handle_keypress(ROW, KEYPRESS) is None
    assert _call(db)["digits"] == "1" and not _call(db).get("connect_status")


def test_a_lead_who_already_has_a_telecaller_asks_for_that_one_and_is_not_reassigned(connect_db):
    connect_db.tables["leads"][0]["assigned_to"] = "caller-priya"
    assert results.handle_keypress(ROW, KEYPRESS)
    assert connect_db.picked == [(TENANT, "caller-priya")] and connect_db.assigned == []


def test_nobody_free_means_hang_up_and_the_usual_call_back(connect_db, monkeypatch):
    monkeypatch.setattr(results, "pick_free_telecaller", lambda *a, **k: None)
    assert results.handle_keypress(ROW, KEYPRESS) is None
    assert _call(connect_db)["connect_status"] == "none_free" and not _call(connect_db).get("connect_caller_id")

    assert results.record_report(ROW, REPORT_LEG_A_NOT_BRIDGED) is True
    assert _call(connect_db)["result"] == INTERESTED and len(_jobs(connect_db)) == 1


@pytest.mark.parametrize("digit", ["2", "9", "#"])
def test_any_other_key_never_rings_a_telecaller(connect_db, digit):
    assert results.handle_keypress(ROW, {**KEYPRESS, "digits": digit, "dtmf": digit}) is None
    assert not _call(connect_db).get("connect_status") and connect_db.picked == []


def test_a_repeated_key_press_does_not_ring_a_second_telecaller(connect_db):
    assert results.handle_keypress(ROW, KEYPRESS)
    assert results.handle_keypress(ROW, KEYPRESS) is None
    assert len(connect_db.picked) == 1


def test_a_call_that_already_ended_is_never_joined(connect_db):
    connect_db.tables[CALLS][0].update({"status": CALL_DONE, "result": NOT_INTERESTED, "hangup_reason": "X"})
    assert results.handle_keypress(ROW, KEYPRESS) is None
    assert not _call(connect_db).get("connect_status")


def test_a_failing_telecaller_lookup_ends_the_call_cleanly(connect_db, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("database hiccup")
    monkeypatch.setattr(results, "pick_free_telecaller", boom)
    assert results.handle_keypress(ROW, KEYPRESS) is None
    assert _call(connect_db)["digits"] == "1" and _call(connect_db).get("connect_status") != "ringing"


def test_two_people_pressing_1_at_once_do_not_both_get_the_same_telecaller(connect_db, monkeypatch):
    # Meena's call claimed Lakshmi a moment earlier. The database allows one live call per telecaller
    # (unique index, migration 360), so Ravi's claim is refused and he gets the usual call-back.
    connect_db.tables[CALLS].append(_row(
        id=OTHER_ROW, phone="919840011226", digits="1", connect_status="ringing", connect_caller_id=CALLER,
        connect_phone=TELECALLER_PHONE, connect_started_at="2026-12-01T04:12:00+00:00"))

    class Refusing(_Query):
        def execute(self):
            if self.op == "update" and self.payload.get("connect_status") == "ringing":
                raise RuntimeError("duplicate key value violates unique constraint")
            return super().execute()

    monkeypatch.setattr(connect_db, "table", lambda name: Refusing(connect_db, name))
    assert results.handle_keypress(ROW, KEYPRESS) is None
    call = _call(connect_db)
    assert call["connect_status"] == "none_free" and not call.get("connect_caller_id") and not call.get("connect_phone")
    assert connect_db.assigned == []                                      # Ravi was not handed to Lakshmi
    assert connect_db.tables[CALLS][1]["connect_status"] == "ringing"     # Meena keeps Lakshmi

    assert results.record_report(ROW, REPORT_LEG_A_NOT_BRIDGED) is True
    assert len(_jobs(connect_db)) == 1


def test_when_the_first_telecaller_was_just_taken_the_next_free_one_is_rung(connect_db, monkeypatch):
    # Four calls play the same recording, so presses come in the same second. Meena's call took Lakshmi
    # an instant ago and the database refuses ours: Ravi must get Priya, not a call-back.
    priya = {"id": "caller-priya", "name": "Priya", "phone": "919840011224", "user_id": "user-priya"}
    connect_db.free = [LAKSHMI, priya]

    class LakshmiTaken(_Query):
        def execute(self):
            if self.op == "update" and self.payload.get("connect_caller_id") == CALLER:
                raise RuntimeError("duplicate key value violates unique constraint")
            return super().execute()

    monkeypatch.setattr(connect_db, "table", lambda name: LakshmiTaken(connect_db, name))
    reply = results.handle_keypress(ROW, KEYPRESS)
    assert reply and reply[0]["endpoints"] == [{"type": "pstn", "number": "919840011224"}]
    call = _call(connect_db)
    assert (call["connect_status"], call["connect_caller_id"], call["connect_phone"]) == ("ringing", "caller-priya", "919840011224")
    assert len(connect_db.picked) == 2 and connect_db.assigned == [(LEAD, TENANT, "caller-priya", "bulk_call_connect")]


def test_a_telecaller_claimed_while_the_lead_report_is_being_saved_is_not_left_ringing_forever(connect_db, monkeypatch):
    # Ravi presses 1 and hangs up at once. His report reads the row (nobody rung yet); a blink later the
    # key-press handler claims Lakshmi; then the report writes. The row must not end as done + "ringing".
    _call(connect_db)["digits"] = "1"
    real_load, loads = results._load_row, []

    def racing_load(db, row_id):
        row = real_load(db, row_id)
        if not loads:
            _call(connect_db).update({"connect_status": "ringing", "connect_caller_id": CALLER, "connect_phone": TELECALLER_PHONE})
        loads.append(1)
        return row

    monkeypatch.setattr(results, "_load_row", racing_load)
    assert results.record_report(ROW, REPORT_LEG_A_NOT_BRIDGED) is True
    call = _call(connect_db)
    assert (call["status"], call["result"], call["connect_status"]) == (CALL_DONE, INTERESTED, "missed")
    assert len(_jobs(connect_db)) == 1


# ---- the two reports of a joined call ----
def _ringing(db):
    assert results.handle_keypress(ROW, KEYPRESS)
    return db


def test_talked_telecaller_report_then_lead_report_and_no_call_back(connect_db):
    _ringing(connect_db)
    assert results.record_connect_report(ROW, REPORT_LEG_B_ANSWERED) is True
    call = _call(connect_db)
    assert call["status"] == DIALING                                   # only the lead's report closes the call
    assert (call["connect_status"], call["connect_seconds"], call["connect_cost_inr"]) == ("answered", 16, 0.39)
    assert call["connect_call_id"] == REPORT_LEG_B_ANSWERED["call_id"]

    assert results.record_report(ROW, REPORT_LEG_A_BRIDGED) is True
    call = _call(connect_db)
    assert (call["status"], call["result"], call["connect_status"]) == (CALL_DONE, INTERESTED, "answered")
    assert (call["billed_seconds"], call["cost_inr"]) == (31, 0.39)    # the lead's side only
    assert _jobs(connect_db) == []                                     # they already talked


def test_a_brand_new_lead_who_talked_to_a_telecaller_is_not_labelled_callback(connect_db):
    """Regression (trial calls, 1 Dec 2026): the lead was created as "callback" the moment 1 was pressed,
    talked to the telecaller, got no call-back job, and still said "callback"."""
    _call(connect_db)["lead_id"] = None
    connect_db.tables["leads"].clear()
    _ringing(connect_db)
    assert results.record_connect_report(ROW, REPORT_LEG_B_ANSWERED) is True
    assert results.record_report(ROW, REPORT_LEG_A_BRIDGED) is True
    assert _jobs(connect_db) == [] and _lead(connect_db)["call_status"] == "new"


def test_a_brand_new_lead_whose_telecaller_did_not_pick_up_is_labelled_callback(connect_db):
    _call(connect_db)["lead_id"] = None
    connect_db.tables["leads"].clear()
    _ringing(connect_db)
    assert _lead(connect_db)["call_status"] == "new"                   # nothing is known yet while it rings
    assert results.record_connect_report(ROW, REPORT_LEG_B_MISSED) is True
    assert results.record_report(ROW, REPORT_LEG_A_NOT_BRIDGED) is True
    assert len(_jobs(connect_db)) == 1 and _lead(connect_db)["call_status"] == "callback"


def test_missed_telecaller_report_then_lead_report_makes_one_call_back(connect_db):
    _ringing(connect_db)
    assert results.record_connect_report(ROW, REPORT_LEG_B_MISSED) is True
    assert _call(connect_db)["connect_status"] == "missed" and _jobs(connect_db) == []

    assert results.record_report(ROW, REPORT_LEG_A_NOT_BRIDGED) is True
    assert _call(connect_db)["result"] == INTERESTED and len(_jobs(connect_db)) == 1


@pytest.mark.parametrize("lead_report,status,callbacks", [
    (REPORT_LEG_A_BRIDGED, "answered", 0),
    (REPORT_LEG_A_NOT_BRIDGED, "missed", 1),
])
def test_the_lead_report_alone_decides_when_the_telecaller_report_is_lost(connect_db, lead_report, status, callbacks):
    _ringing(connect_db)
    assert results.record_report(ROW, lead_report) is True
    assert _call(connect_db)["connect_status"] == status and len(_jobs(connect_db)) == callbacks


def test_telecaller_report_arriving_after_the_lead_report_only_adds_the_bill(connect_db):
    _ringing(connect_db)
    results.record_report(ROW, REPORT_LEG_A_BRIDGED)
    assert results.record_connect_report(ROW, REPORT_LEG_B_ANSWERED) is True
    call = _call(connect_db)
    assert (call["status"], call["connect_status"], call["connect_seconds"]) == (CALL_DONE, "answered", 16)
    assert _jobs(connect_db) == []


def test_same_telecaller_report_twice_changes_nothing(connect_db):
    _ringing(connect_db)
    assert results.record_connect_report(ROW, REPORT_LEG_B_ANSWERED) is True
    assert results.record_connect_report(ROW, {**REPORT_LEG_B_ANSWERED, "status": "unanswered"}) is False
    assert _call(connect_db)["connect_status"] == "answered"


def test_telecaller_report_for_a_different_phone_or_an_unjoined_call_is_ignored(connect_db):
    assert results.record_connect_report(ROW, REPORT_LEG_B_ANSWERED) is False      # nobody was rung on this call
    _ringing(connect_db)
    assert results.record_connect_report(ROW, {**REPORT_LEG_B_ANSWERED, "to": "919000000001"}) is False
    assert _call(connect_db)["connect_status"] == "ringing"


def test_a_telecaller_report_can_never_be_read_as_the_lead_report(connect_db):
    # Its `to` is the telecaller's number, not the lead's: the lead's result must stay undecided.
    _ringing(connect_db)
    assert results.record_report(ROW, REPORT_LEG_B_ANSWERED) is False
    assert _call(connect_db)["status"] == DIALING and _call(connect_db)["result"] is None


# ---- the addresses Piopiy calls ----
def test_keypress_address_replies_with_the_connect_step(client, connect_db):
    res = client.post(f"{BASE}/{SECRET}/keypress?row={ROW}", json=KEYPRESS)
    assert res.status_code == 200
    assert res.json()[0]["action"] == "connect" and res.json()[0]["endpoints"] == [{"type": "pstn", "number": TELECALLER_PHONE}]


def test_report_address_sends_each_side_of_a_joined_call_to_the_right_place(client, connect_db):
    client.post(f"{BASE}/{SECRET}/keypress?row={ROW}", json=KEYPRESS)
    assert client.post(f"{BASE}/{SECRET}/cdr", json=REPORT_LEG_B_ANSWERED).json() == {"ok": True}
    assert _call(connect_db)["status"] == DIALING and _call(connect_db)["connect_status"] == "answered"
    assert client.kicked == [1]                                        # the telecaller's line is free again
    assert client.post(f"{BASE}/{SECRET}/cdr", json=REPORT_LEG_A_BRIDGED).json() == {"ok": True}
    assert _call(connect_db)["result"] == INTERESTED and client.kicked == [1, 1]


# ---- more keys than 1 (migration 361: voice_campaigns.key_actions) ----

def _press(digit):
    return {**KEYPRESS, "dtmf": digit, "digits": digit}


@pytest.fixture
def menu_db(db):
    """"Press 1 for the offer, 2 to be called later, 9 to stop these calls.\""""
    db.tables[CAMPAIGNS][0]["key_actions"] = {"2": "callback", "9": "stop"}
    return db


def test_a_key_mapped_to_call_back_counts_as_interested_and_reaches_telecallers(menu_db):
    results.handle_keypress(ROW, _press("2"))
    results.record_report(ROW, REPORT_ANSWERED)
    assert _call(menu_db)["result"] == INTERESTED and len(menu_db.tables["follow_up_jobs"]) == 1


def test_key_1_still_means_interested_when_other_keys_are_set(menu_db):
    results.handle_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    assert _call(menu_db)["result"] == INTERESTED and len(menu_db.tables["follow_up_jobs"]) == 1


def test_a_key_with_no_meaning_is_not_interested(menu_db):
    results.handle_keypress(ROW, _press("5"))
    results.record_report(ROW, REPORT_ANSWERED)
    assert _call(menu_db)["result"] == NOT_INTERESTED and menu_db.tables["follow_up_jobs"] == []


def test_the_same_key_means_nothing_on_a_campaign_that_did_not_set_it(db):
    results.handle_keypress(ROW, _press("2"))
    results.record_report(ROW, REPORT_ANSWERED)
    assert _call(db)["result"] == NOT_INTERESTED and db.tables["follow_up_jobs"] == []


def test_the_stop_key_marks_the_lead_do_not_call_and_makes_no_call_back(menu_db):
    assert results.handle_keypress(ROW, _press("9")) is None            # hang up
    results.record_report(ROW, REPORT_ANSWERED)
    assert _call(menu_db)["result"] == NOT_INTERESTED and menu_db.tables["follow_up_jobs"] == []
    assert menu_db.tables["leads"][0]["do_not_call"] is True


def test_the_stop_key_from_someone_who_is_not_a_lead_yet_still_blocks_the_number(menu_db):
    _call(menu_db)["lead_id"] = None
    menu_db.tables["leads"].clear()
    results.handle_keypress(ROW, _press("9"))
    mine = [l for l in menu_db.tables["leads"] if l["tenant_id"] == TENANT]
    assert len(mine) == 1 and mine[0]["phone"] == f"+{PHONE}" and mine[0]["do_not_call"] is True


def test_the_stop_key_only_blocks_on_a_campaign_that_set_it(db):
    results.handle_keypress(ROW, _press("9"))
    assert not db.tables["leads"][0].get("do_not_call")


def test_a_call_back_key_arriving_after_the_report_upgrades_to_interested(menu_db):
    results.record_report(ROW, REPORT_ANSWERED)
    assert _call(menu_db)["result"] == NOT_INTERESTED
    results.handle_keypress(ROW, _press("2"))
    assert _call(menu_db)["result"] == INTERESTED and len(menu_db.tables["follow_up_jobs"]) == 1


def test_a_key_mapped_to_connect_rings_a_free_telecaller(connect_db):
    connect_db.tables[CAMPAIGNS][0].update({"on_interested": "callback", "key_actions": {"3": "connect"}})
    steps = results.handle_keypress(ROW, _press("3"))
    assert steps and steps[0]["action"] == "connect" and _call(connect_db)["connect_status"] == "ringing"


def test_key_1_on_a_call_back_campaign_never_rings_a_telecaller_even_if_another_key_does(connect_db):
    connect_db.tables[CAMPAIGNS][0].update({"on_interested": "callback", "key_actions": {"3": "connect"}})
    assert results.handle_keypress(ROW, KEYPRESS) is None and _call(connect_db).get("connect_status") is None


# ---- live events: ringing, answered, ended (the "Notify" messages) ----

EVENT = {"org_id": "ddd8bcca-b592-49c3-a114-54c0982d4986", "timestamp_utc_ms": 1796120422181, "leg": "a",
         "direction": "outbound", "call_id": "8f18b124-3e00-489b-946c-842d98bc86e0", "caller_id": "917948568665",
         "to": PHONE, "api_init": True, "request_id": "2286a39f-e716-4856-9b09-ce5070884318",
         "variables": {"vc_row": ROW}}


def _event(status, **over):
    return {**EVENT, "status": status, **over}


def test_ringing_event_is_saved_with_piopiys_call_id(db):
    rang = datetime.now(timezone.utc) - timedelta(seconds=4)       # Piopiy's own clock, a few seconds back
    assert results.record_live_event(ROW, _event("ringing", timestamp_utc_ms=int(rang.timestamp() * 1000))) is True
    call = _call(db)
    assert call["live_status"] == "ringing"
    assert abs((datetime.fromisoformat(call["ringing_at"]) - rang).total_seconds()) < 1   # their time is kept
    assert call["piopiy_call_id"] == EVENT["call_id"] and call["status"] == DIALING   # an event never closes a call


def test_live_events_only_move_forward(db):
    for status, saved in (("answered", True), ("ringing", False), ("answered", False), ("ended", True), ("answered", False)):
        assert results.record_live_event(ROW, _event(status)) is saved
    assert _call(db)["live_status"] == "ended" and _call(db)["live_ended_at"] and _call(db)["status"] == DIALING


@pytest.mark.parametrize("event", [
    _event("ringing", to="919999999999"),      # a different phone number
    _event("ringing", leg="b"),                # the telecaller's side
    _event("exploded"),                        # a state we do not know
    _event(None),
])
def test_live_events_that_are_not_ours_are_ignored(db, event):
    assert results.record_live_event(ROW, event) is False and _call(db).get("live_status") is None


def test_a_live_event_for_a_closed_or_unknown_call_is_ignored(db):
    results.record_report(ROW, REPORT_ANSWERED)
    assert results.record_live_event(ROW, _event("ended")) is False
    assert results.record_live_event(str(uuid.uuid4()), _event("ringing")) is False


def test_notify_address_saves_the_event(client, db):
    assert client.post(f"{BASE}/{SECRET}/notify", json=_event("ringing")).json() == {"ok": True}
    assert _call(db)["live_status"] == "ringing"


def test_notify_address_ignores_the_telecaller_side_and_other_peoples_calls(client, db):
    side_b = _event("ringing", variables={"vc_row": ROW, "vc_leg": "b"})
    for body in (side_b, _event("ringing", variables={}), _event("ringing", variables={"vc_row": "not-a-row"})):
        assert client.post(f"{BASE}/{SECRET}/notify", json=body).json() == {"ok": True}
    assert _call(db).get("live_status") is None


def test_notify_address_stays_ok_when_saving_fails(client, db, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("database is down, phone 919345679286")

    monkeypatch.setattr(results, "record_live_event", boom)
    assert client.post(f"{BASE}/{SECRET}/notify", json=_event("ringing")).status_code == 200


# ---- security review, 1 Dec 2026 ----

@pytest.mark.parametrize("stamp", [0, -5, 4102444800000, "soon"])   # 1970, negative, the year 2100, not a number
def test_a_live_event_with_a_time_far_from_now_is_stamped_now(db, stamp):
    """A forged "ended" dated 1970 would make the stuck sweep close a call that is still going on (it closes
    2 minutes after live_ended_at). Piopiy's stamp is kept only when it is within 10 minutes of our clock."""
    assert results.record_live_event(ROW, _event("ended", timestamp_utc_ms=stamp)) is True
    saved = datetime.fromisoformat(_call(db)["live_ended_at"])
    assert abs((datetime.now(timezone.utc) - saved).total_seconds()) < 60


def test_a_stop_key_whose_do_not_call_write_was_lost_is_applied_by_the_report(menu_db):
    """Meena presses 9. The digit is saved, but the do-not-call write is lost (a database blip, a restart).
    The report is the second chance: without it the next campaign dials her again."""
    _call(menu_db)["digits"] = "9"                       # what the key press left behind
    assert not menu_db.tables["leads"][0].get("do_not_call")
    results.record_report(ROW, REPORT_ANSWERED)
    assert menu_db.tables["leads"][0]["do_not_call"] is True
    assert _call(menu_db)["result"] == NOT_INTERESTED and menu_db.tables["follow_up_jobs"] == []


def test_the_report_blocks_nobody_when_the_key_is_not_a_stop_key(menu_db):
    _call(menu_db)["digits"] = "2"                       # "call me later", not "stop"
    results.record_report(ROW, REPORT_ANSWERED)
    assert not menu_db.tables["leads"][0].get("do_not_call")


@pytest.mark.parametrize("path", ["notify", "keypress"])
def test_a_row_id_with_a_line_break_is_not_a_row_id(client, db, monkeypatch, caplog, path):
    """"<uuid>" plus a line break passed the old check ($ also matches before a last line break), then went
    into a log line and a database filter. Only an exact id may get past the door."""
    seen = []
    monkeypatch.setattr(results, "record_live_event", lambda *a, **k: seen.append(a))
    monkeypatch.setattr(results, "handle_keypress", lambda *a, **k: seen.append(a))
    forged = ROW + "\n"
    if path == "notify":
        res = client.post(f"{BASE}/{SECRET}/notify", json=_event("ringing", variables={"vc_row": forged}))
    else:
        res = client.post(f"{BASE}/{SECRET}/keypress", params={"row": forged}, json=KEYPRESS)
    assert res.status_code == 200 and seen == [] and ROW not in caplog.text


# ---- Anril AI's verdict (migration 362) ----

@pytest.mark.parametrize("status,digits,verdict,campaign,expected", [
    ("answered", "1", NOT_INTERESTED, None, NOT_INTERESTED),           # pressed 1, then told the AI "no"
    ("answered", None, INTERESTED, None, INTERESTED),                  # AI call: no key, the AI judged yes
    ("unanswered", None, INTERESTED, None, NO_ANSWER),                 # no answered call: no verdict is real
    ("answered", "1", None, {"on_interested": "ai"}, INTERESTED),      # handed to the AI, which never judged
    ("answered", "1", "maybe", None, INTERESTED),                      # an unknown verdict is ignored
])
def test_the_ai_verdict_decides_an_answered_call(status, digits, verdict, campaign, expected):
    assert results.classify(status, digits, campaign, verdict) == expected


def test_a_report_on_an_ai_call_uses_the_ai_verdict(db):
    _call(db).update(call_kind="ai", ai_verdict=INTERESTED)
    assert results.record_report(ROW, REPORT_ANSWERED)
    assert _call(db)["result"] == INTERESTED


def test_the_ai_agents_own_side_of_a_join_never_closes_the_persons_row(client, db):
    ai_side = {**REPORT_ANSWERED, "variables": {**REPORT_ANSWERED["variables"], "vc_leg": "ai"}}
    assert client.post(f"{BASE}/{SECRET}/cdr", json=ai_side).json() == {"ok": True}
    assert client.post(f"{BASE}/{SECRET}/notify", json=ai_side).json() == {"ok": True}
    assert _call(db)["status"] == DIALING and _call(db).get("live_status") is None


# ---- recording every bulk call: learn the report's recording field (plan Task 1) ----
def test_recording_hint_lists_every_key_and_only_record_or_file_values():
    from app.routes.voice_campaign_hooks import report_recording_hint
    payload = {"call_id": "c-1", "to": "919840011223", "record_url": "https://p.example/1.mp3",
               "recording": {"file": "a.mp3"}, "filename": "x" * 300}
    hint = report_recording_hint(payload)
    assert hint["keys"] == ["call_id", "filename", "record_url", "recording", "to"]
    assert hint["record_url"] == "https://p.example/1.mp3"
    assert hint["recording"] == '{"file": "a.mp3"}'
    assert hint["filename"] == "x" * 200          # cut: a log line, not a dump
    assert "to" not in hint and "call_id" not in hint  # phone numbers never reach the log


def test_every_report_logs_the_recording_hint(client, db, caplog):
    """Recording is the Piopiy app's own setting, so any report may carry a link: the hint is always logged."""
    import logging
    caplog.set_level(logging.INFO, logger="app.routes.voice_campaign_hooks")
    client.post(f"{BASE}/{SECRET}/cdr", json={**REPORT_ANSWERED, "record_url": "https://p.example/1.mp3"})
    assert "recording hint" in caplog.text and "https://p.example/1.mp3" in caplog.text
