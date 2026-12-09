"""Bulk Calls: a customer calls the Bulk Calls number back (services/voice_inbound.py, migration 387).

Example: Ravi missed Astro Tamil's "Pongal offer" call at 10:05 and rings 917948568665 at 13:20. Piopiy asks our
Answer URL what to do: Ravi hears Astro Tamil's call-back greeting, then the Pongal recording, and lands on the
Interested call-back list. Meena, never called, hears Astro Tamil's newest campaign and becomes a new lead.
"""
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.routes import voice_campaign_hooks as hooks  # noqa: E402
from app.services import piopiy_client, voice_campaign_results, voice_inbound  # noqa: E402
from app.services.voice_campaign_common import CALLS, CAMPAIGNS, INBOUND_CALLS, RECORDINGS  # noqa: E402
from tests.fake_supabase import FakeSupabase  # noqa: E402

ASTRO = "aaaaaaaa-0000-0000-0000-000000000001"
KELIR = "bbbbbbbb-0000-0000-0000-000000000002"
NUMBER = "917948568665"
PONGAL = "cccccccc-0000-0000-0000-000000000003"
NEW_YEAR = "cccccccc-0000-0000-0000-000000000004"
RAVI, MEENA = "919840011223", "919876543210"
PONGAL_AUDIO = "https://cdn.example/pongal.mp3"
NEW_YEAR_AUDIO = "https://cdn.example/newyear.mp3"
GREETING_AUDIO = "https://cdn.example/thanks-for-calling.mp3"
SECRET = "test-piopiy-secret-" + "x" * 20
BASE = "https://api.example"


def _answer_payload(caller=RAVI, number=NUMBER):
    """What Piopiy sends the Answer URL for an incoming call."""
    return {"uuid": "6a7b-inbound", "from": caller, "to": number, "status": "ringing", "direction": "inbound",
            "app_id": "a9985993-ae40-4d14-8255-4f7cc3bc938e"}


def _bulk_calls(db, tenant, caller_id=NUMBER, enabled=True):
    db.add("app_settings", key="bulk_calls", tenant_id=tenant, is_secret=False,
           value=json.dumps({"enabled": enabled, "caller_id": caller_id, "monthly_answered_cap": 2000}))


def _campaign(db, cid, tenant=ASTRO, name="Pongal offer", audio=PONGAL_AUDIO, created="2026-12-01T05:00:00+00:00",
              **over):
    row = {"id": cid, "tenant_id": tenant, "name": name, "audio_url": audio, "caller_id": NUMBER,
           "mode": "recording", "on_interested": "callback", "key_actions": None, "deleted_at": None,
           "created_at": created, "interested_assign": "shared"}
    row.update(over)
    return db.add(CAMPAIGNS, **row)


@pytest.fixture
def db(monkeypatch):
    """Astro Tamil owns 917948568665. Pongal (1 Dec) called Ravi today; New year (5 Dec) is newer and called
    Ravi on 2 Dec. Ravi is a lead; Meena is nobody yet. The greeting is one of Astro Tamil's saved recordings."""
    fake = FakeSupabase()
    _bulk_calls(fake, ASTRO)
    _campaign(fake, PONGAL)
    _campaign(fake, NEW_YEAR, name="New year offer", audio=NEW_YEAR_AUDIO, created="2026-12-05T05:00:00+00:00")
    fake.add(CALLS, campaign_id=PONGAL, tenant_id=ASTRO, phone=RAVI, status="done", result="no_answer",
             dialed_at="2026-12-08T04:35:00+00:00")
    fake.add(CALLS, campaign_id=NEW_YEAR, tenant_id=ASTRO, phone=RAVI, status="done", result="no_answer",
             dialed_at="2026-12-02T04:35:00+00:00")
    fake.add("leads", id="lead-ravi", tenant_id=ASTRO, phone=f"+{RAVI}", name="Ravi", deleted_at=None,
             assigned_to=None, do_not_call=False, call_status="new")
    fake.add(RECORDINGS, tenant_id=ASTRO, name="Thanks for calling", audio_url=GREETING_AUDIO,
             callback_greeting=True, deleted_at=None)
    for module in (voice_inbound, voice_campaign_results):
        monkeypatch.setattr(module, "get_supabase", lambda: fake)
    monkeypatch.setattr(voice_campaign_results, "new_lead_score_and_segment", lambda _t: (0, "C"))
    monkeypatch.setattr(settings, "public_base_url", BASE)
    monkeypatch.setattr(settings, "piopiy_webhook_secret", SECRET)
    monkeypatch.setattr(settings, "piopiy_record_calls", False)
    monkeypatch.setattr(piopiy_client, "INBOUND_TAG_STEP", True)  # the design; the 9 Dec test turns it off
    return fake


def _rows(db):
    return db.rows(INBOUND_CALLS)


def _jobs(db):
    return db.rows("follow_up_jobs")


def _prompt(steps):
    return next(s for s in steps if s["action"] == "play_get_input")


# ---- what the caller hears ----

def test_answer_plays_the_campaign_that_called_them(db):
    steps = voice_inbound.answer(_answer_payload())
    (row,) = _rows(db)
    assert (row["tenant_id"], row["campaign_id"], row["phone"], row["status"]) == (ASTRO, PONGAL, RAVI, "answered")
    assert steps[0] == {"action": "param", "data": {"vc_in": row["id"]}}
    prompt = _prompt(steps)
    assert prompt["prompt"]["file_name"] == PONGAL_AUDIO          # not New year, though that campaign is newer
    assert prompt["on_result"]["url"] == f"{BASE}/api/v1/voice-campaigns/hooks/{SECRET}/inbound-keypress?row={row['id']}"


def test_greeting_plays_before_the_campaign_recording(db):
    steps = voice_inbound.answer(_answer_payload())
    actions = [s["action"] for s in steps]
    assert actions == ["param", "play", "play_get_input"]
    assert steps[1] == {"action": "play", "file_name": GREETING_AUDIO}


def test_no_greeting_leaves_the_play_step_out(db):
    db.rows(RECORDINGS)[0]["callback_greeting"] = False
    assert [s["action"] for s in voice_inbound.answer(_answer_payload())] == ["param", "play_get_input"]


def test_deleted_greeting_is_not_played(db):
    db.rows(RECORDINGS)[0]["deleted_at"] = "2026-12-08T06:00:00+00:00"
    assert "play" not in [s["action"] for s in voice_inbound.answer(_answer_payload())]


def test_another_clients_greeting_is_never_played(db):
    db.rows(RECORDINGS)[0]["tenant_id"] = KELIR
    assert "play" not in [s["action"] for s in voice_inbound.answer(_answer_payload())]


def test_record_step_added_when_flag_on(db, monkeypatch):
    monkeypatch.setattr(settings, "piopiy_record_calls", True)
    steps = voice_inbound.answer(_answer_payload())
    assert [s["action"] for s in steps] == ["param", "record", "play", "play_get_input"]
    assert steps[1] == piopiy_client.RECORD_STEP


def test_unknown_caller_hears_the_latest_campaign_and_becomes_a_lead(db):
    steps = voice_inbound.answer(_answer_payload(caller=f"+{MEENA}"))
    assert _prompt(steps)["prompt"]["file_name"] == NEW_YEAR_AUDIO
    meena = [lead for lead in db.rows("leads") if lead["phone"] == f"+{MEENA}"]
    assert len(meena) == 1
    (row,) = _rows(db)
    assert (row["campaign_id"], row["phone"], row["lead_id"]) == (NEW_YEAR, MEENA, meena[0]["id"])


def test_a_deleted_campaign_falls_back_to_the_newest_one(db):
    db.rows(CAMPAIGNS)[0]["deleted_at"] = "2026-12-08T06:00:00+00:00"   # Pongal deleted after it called Ravi
    assert _prompt(voice_inbound.answer(_answer_payload()))["prompt"]["file_name"] == NEW_YEAR_AUDIO


def test_a_queued_row_that_never_rang_does_not_count_as_called(db):
    db.add(CALLS, campaign_id=NEW_YEAR, tenant_id=ASTRO, phone=MEENA, status="queued", dialed_at=None)
    _campaign(db, "cccccccc-0000-0000-0000-000000000009", name="Diwali", audio="https://cdn.example/diwali.mp3",
              created="2026-12-07T05:00:00+00:00")
    assert _prompt(voice_inbound.answer(_answer_payload(caller=MEENA)))["prompt"]["file_name"] == \
        "https://cdn.example/diwali.mp3"


# ---- the call-back list ----

def test_callback_job_is_made_at_answer_time(db):
    voice_inbound.answer(_answer_payload())
    (job,) = _jobs(db)
    assert (job["lead_id"], job["tenant_id"], job["status"], job["cadence"]) == ("lead-ravi", ASTRO, "pending", "callback")
    assert job["voice_campaign_id"] == PONGAL
    assert job["message_preview"].startswith(voice_inbound.CALLED_BACK)
    assert _rows(db)[0]["lead_id"] == "lead-ravi"


def test_second_call_same_day_does_not_duplicate_the_job(db):
    voice_inbound.answer(_answer_payload())
    voice_inbound.answer({**_answer_payload(), "uuid": "second-call"})   # a second real call: its own row
    assert len(_jobs(db)) == 1 and len(_rows(db)) == 2


def test_do_not_call_person_hears_it_but_gets_no_job(db):
    db.rows("leads")[0]["do_not_call"] = True
    steps = voice_inbound.answer(_answer_payload())
    assert _prompt(steps)["prompt"]["file_name"] == PONGAL_AUDIO
    assert _jobs(db) == []


def test_callback_work_can_wait_until_after_the_reply(db):
    later = []
    steps = voice_inbound.answer(_answer_payload(), later=later.append)
    assert steps and _jobs(db) == [] and len(later) == 1
    later[0]()
    assert len(_jobs(db)) == 1


def test_tag_step_switched_off_keeps_the_row_on_the_key_press_address(db, monkeypatch):
    """9 Dec 2026 test: calls to 917948568665 dropped after one ring. Without the tag step the reply is
    [record, play_get_input]; Ravi's key press still finds his row through ?row= on the address."""
    monkeypatch.setattr(piopiy_client, "INBOUND_TAG_STEP", False)
    monkeypatch.setattr(settings, "piopiy_record_calls", True)
    steps = voice_inbound.answer(_answer_payload())
    (row,) = _rows(db)
    assert [s["action"] for s in steps] == ["record", "play", "play_get_input"]
    assert _prompt(steps)["on_result"]["url"].endswith(f"inbound-keypress?row={row['id']}")


def test_a_landline_caller_hears_the_recording_but_no_row_or_job_is_made(db):
    steps = voice_inbound.answer(_answer_payload(caller="04424567890"))
    prompt = _prompt(steps)
    assert prompt["prompt"]["file_name"] == NEW_YEAR_AUDIO
    assert "row=" not in prompt["on_result"]["url"] and steps[0]["action"] != "param"
    assert _rows(db) == [] and _jobs(db) == []


# ---- hang up ----

def test_unowned_number_hangs_up(db):
    assert voice_inbound.answer(_answer_payload(number="918000000000")) is None
    assert _rows(db) == []


def test_bulk_calls_off_hangs_up(db):
    db.rows("app_settings")[0]["value"] = json.dumps({"enabled": False, "caller_id": NUMBER})
    assert voice_inbound.answer(_answer_payload()) is None


def test_no_recording_hangs_up(db):
    for campaign in db.rows(CAMPAIGNS):
        campaign["audio_url"] = None                    # AI campaigns have no recording to play
    assert voice_inbound.answer(_answer_payload()) is None
    assert _rows(db) == [] and _jobs(db) == []


def test_shared_number_picks_the_client_that_called_them(db):
    _bulk_calls(db, KELIR)
    _campaign(db, "cccccccc-0000-0000-0000-000000000005", tenant=KELIR, name="Kelir sale",
              audio="https://cdn.example/kelir.mp3", created="2026-12-07T05:00:00+00:00")
    steps = voice_inbound.answer(_answer_payload())
    assert _prompt(steps)["prompt"]["file_name"] == PONGAL_AUDIO and _rows(db)[0]["tenant_id"] == ASTRO


def test_unknown_caller_on_a_shared_number_hangs_up(db):
    _bulk_calls(db, KELIR)
    _campaign(db, "cccccccc-0000-0000-0000-000000000005", tenant=KELIR, name="Kelir sale",
              audio="https://cdn.example/kelir.mp3")
    assert voice_inbound.answer(_answer_payload(caller=MEENA)) is None


# ---- keys mean what they meant on the campaign ----

def _answered(db):
    voice_inbound.answer(_answer_payload())
    return _rows(db)[0]


def _press(row, digit, caller=RAVI):
    return voice_inbound.handle_keypress(row["id"], {"digits": digit, "from": caller, "to": NUMBER})


def test_press_1_on_callback_campaign_hangs_up(db):
    row = _answered(db)
    assert _press(row, "1") is None
    assert _rows(db)[0]["digits"] == "1" and len(_jobs(db)) == 1


def test_press_1_on_connect_campaign_rings_a_telecaller(db, monkeypatch):
    db.rows(CAMPAIGNS)[0]["on_interested"] = "connect"
    monkeypatch.setattr(voice_inbound, "pick_free_telecaller",
                        lambda _db, tenant, **kw: {"id": "caller-lakshmi", "phone": "919900011122", "user_id": "u1"})
    row = _answered(db)
    (step,) = _press(row, "1")
    assert step["action"] == "connect" and step["endpoints"] == [{"type": "pstn", "number": "919900011122"}]
    assert step["params"]["caller_id"] == NUMBER
    assert step["params"]["metadata"] == {"vc_in": row["id"], "vc_leg": "b"}
    assert _rows(db)[0]["connect_phone"] == "919900011122"


def test_press_1_on_connect_campaign_with_nobody_free_hangs_up(db, monkeypatch):
    db.rows(CAMPAIGNS)[0]["on_interested"] = "connect"
    monkeypatch.setattr(voice_inbound, "pick_free_telecaller", lambda _db, tenant, **kw: None)
    assert _press(_answered(db), "1") is None
    assert len(_jobs(db)) == 1                                   # still on the call-back list


def test_press_1_on_ai_campaign_stays_a_callback(db):
    db.rows(CAMPAIGNS)[0]["on_interested"] = "ai"
    assert _press(_answered(db), "1") is None


def test_stop_key_marks_do_not_call_and_cancels_the_job(db):
    db.rows(CAMPAIGNS)[0]["key_actions"] = {"9": "stop"}
    db.add("follow_up_jobs", tenant_id=ASTRO, lead_id="lead-ravi", cadence="callback", status="pending",
           voice_campaign_id=None, message_preview="Telecaller's own: call after 6 pm")
    row = _answered(db)
    assert _press(row, "9") is None
    assert db.rows("leads")[0]["do_not_call"] is True
    statuses = sorted(job["status"] for job in _jobs(db))
    assert statuses == ["canceled"]          # the one pending job (pulled forward by the call) is cancelled


def test_key_from_a_different_phone_is_ignored(db):
    row = _answered(db)
    assert _press(row, "1", caller="919811122233") is None
    assert _rows(db)[0].get("digits") is None


def test_first_key_wins(db):
    db.rows(CAMPAIGNS)[0]["key_actions"] = {"9": "stop"}
    row = _answered(db)
    _press(row, "1")
    _press(row, "9")
    assert _rows(db)[0]["digits"] == "1" and db.rows("leads")[0]["do_not_call"] is False


# ---- the report: what it cost ----

def _report(row, leg="a", billed="0.39", to=NUMBER, caller=RAVI):
    return {"call_id": "piopiy-77", "leg": leg, "direction": "inbound", "status": "answered", "from": caller, "to": to,
            "billing": {"voice": {"billed_sec": 22, "billed_amount": billed}},
            "timestamps": {"end": {"utc_iso": "2026-12-08T07:51:02Z"}}, "variables": {"vc_in": row["id"]}}


def test_report_tagged_vc_in_saves_cost_once(db):
    row = _answered(db)
    assert voice_inbound.record_report(row["id"], _report(row)) is True
    assert voice_inbound.record_report(row["id"], _report(row, billed="9.99")) is False
    saved = _rows(db)[0]
    assert (saved["status"], saved["billed_seconds"], saved["cost_inr"]) == ("done", 22, 0.39)
    assert saved["ended_at"] == "2026-12-08T07:51:02Z"


def test_telecaller_side_report_saves_the_connect_cost(db, monkeypatch):
    db.rows(CAMPAIGNS)[0]["on_interested"] = "connect"
    monkeypatch.setattr(voice_inbound, "pick_free_telecaller",
                        lambda _db, tenant, **kw: {"id": "caller-lakshmi", "phone": "919900011122"})
    row = _answered(db)
    _press(row, "1")
    report = _report(row, leg="b", billed="0.78", to="919900011122", caller=NUMBER)
    assert voice_inbound.record_report(row["id"], report) is True
    assert voice_inbound.record_report(row["id"], report) is False
    saved = _rows(db)[0]
    assert saved["connect_cost_inr"] == 0.78 and saved["status"] == "answered"


def test_report_for_another_phone_is_dropped(db):
    row = _answered(db)
    assert voice_inbound.record_report(row["id"], _report(row, caller="919811122233")) is False


# ---- the addresses Piopiy calls ----

@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(hooks.router, prefix="/hooks")
    return TestClient(app)


def test_answer_route_needs_the_secret(client):
    assert client.post("/hooks/wrong-secret-" + "y" * 30 + "/answer", json=_answer_payload()).status_code == 404
    assert client.post("/hooks/wrong-secret-" + "y" * 30 + "/inbound-keypress?row=x", json={}).status_code == 404


def test_answer_route_replies_with_the_steps(client, db):
    res = client.post(f"/hooks/{SECRET}/answer", json=_answer_payload())
    assert res.status_code == 200
    assert [s["action"] for s in res.json()] == ["param", "play", "play_get_input"]
    assert len(_jobs(db)) == 1                     # made after the reply, by the background task


def test_answer_route_hangs_up_for_a_stranger_number(client):
    assert client.post(f"/hooks/{SECRET}/answer", json=_answer_payload(number="918000000000")).json() == hooks.HANG_UP


def test_answer_route_hangs_up_when_something_breaks(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("database down")
    monkeypatch.setattr(voice_inbound, "answer", boom)
    assert client.post(f"/hooks/{SECRET}/answer", json=_answer_payload()).json() == hooks.HANG_UP


def test_inbound_keypress_route_without_a_row_hangs_up(client):
    assert client.post(f"/hooks/{SECRET}/inbound-keypress", json={"digits": "1"}).json() == hooks.HANG_UP


def test_cdr_route_sends_vc_in_reports_to_the_inbound_row(client, db):
    row = _answered(db)
    assert client.post(f"/hooks/{SECRET}/cdr", json=_report(row)).json() == {"ok": True}
    assert _rows(db)[0]["cost_inr"] == 0.39


def test_campaign_report_path_unchanged(client, monkeypatch):
    seen = []
    monkeypatch.setattr(voice_campaign_results, "record_report", lambda row_id, _p: seen.append(row_id) or False)
    row_id = "dddddddd-0000-0000-0000-000000000004"
    client.post(f"/hooks/{SECRET}/cdr", json={"status": "answered", "variables": {"vc_row": row_id}})
    assert seen == [row_id]


def test_debug_log_keeps_the_inbound_tag():
    tag = "dddddddd-0000-0000-0000-000000000004"
    line = hooks.debug_summary(json.dumps({"variables": {"vc_in": tag, "name": "Ravi"}}).encode(), "application/json")
    assert tag in line and "Ravi" not in line


# ---- review fixes ----

def test_a_retried_answer_for_the_same_call_makes_one_row_and_one_job(db):
    later = []
    first = voice_inbound.answer(_answer_payload(), later=later.append)
    again = voice_inbound.answer(_answer_payload(), later=later.append)
    assert first == again and len(_rows(db)) == 1 and len(later) == 1


def test_telecaller_side_tagged_only_in_variables_never_closes_the_callers_row(db, monkeypatch):
    db.rows(CAMPAIGNS)[0]["on_interested"] = "connect"
    monkeypatch.setattr(voice_inbound, "pick_free_telecaller",
                        lambda _db, tenant, **kw: {"id": "caller-lakshmi", "phone": "919900011122"})
    row = _answered(db)
    _press(row, "1")
    report = {**_report(row), "leg": None, "variables": {"vc_in": row["id"], "vc_leg": "b"}}
    voice_inbound.record_report(row["id"], report)
    assert _rows(db)[0]["status"] == "answered"


def test_a_silly_bill_is_capped(db):
    row = _answered(db)
    voice_inbound.record_report(row["id"], _report(row, billed="99999999"))
    assert _rows(db)[0]["cost_inr"] == voice_inbound.MAX_CALL_RUPEES
