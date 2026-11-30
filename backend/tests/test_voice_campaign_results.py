"""Bulk Calls: turning Piopiy's messages into a result, and the two addresses Piopiy calls.

The payloads are the ones a real test call produced on 30 Nov 2026 (lead tag swapped for our row id).
"""
import copy
import sys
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
    monkeypatch.setattr(results, "maybe_assign_lead", lambda *a, **k: None)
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


def test_existing_pending_callback_is_not_duplicated(db):
    db.tables["follow_up_jobs"].append(
        {"id": "job-1", "lead_id": LEAD, "tenant_id": TENANT, "cadence": "callback", "status": "pending"})
    results.record_keypress(ROW, KEYPRESS)
    results.record_report(ROW, REPORT_ANSWERED)
    assert len(db.tables["follow_up_jobs"]) == 1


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
