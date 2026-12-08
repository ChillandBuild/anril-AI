"""Bulk Calls: the request Anril sends Piopiy to place one call.

The body shape is the one Piopiy accepted in real test calls on 30 Nov 2026.
"""
import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.services import piopiy_client  # noqa: E402
from app.services.outbound_guard import install_outbound_guard, uninstall_outbound_guard  # noqa: E402

ROW = "dddddddd-0000-0000-0000-000000000004"
SECRET = "s3cret-" + "x" * 30  # the hooks refuse a secret under 32 characters
AUDIO = "https://x.supabase.co/storage/v1/object/public/voice-campaign-audio/tenant-1/abc.wav"
ARGS = dict(caller_id="917948568665", to_number="919345679286", audio_url=AUDIO, call_row_id=ROW)


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(settings, "piopiy_token", "tok-123")
    monkeypatch.setattr(settings, "piopiy_app_id", "app-1")
    monkeypatch.setattr(settings, "piopiy_webhook_secret", SECRET)
    monkeypatch.setattr(settings, "public_base_url", "https://api.anril.example/")


def _answer(monkeypatch, status, body):
    """Make Piopiy 'answer' without touching the network, and capture what we sent."""
    sent = {}

    async def fake_send(self, request, **_kwargs):
        sent["url"] = str(request.url)
        sent["auth"] = request.headers.get("authorization")
        sent["body"] = json.loads(request.content)
        content = body if isinstance(body, (bytes, str)) else json.dumps(body)
        return httpx.Response(status, content=content, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    return sent


def test_body_is_the_shape_piopiy_accepted():
    body = piopiy_client.build_call_body(**ARGS)
    assert body["caller_id"] == "917948568665" and body["to_number"] == "919345679286"
    assert body["app_id"] == "app-1"
    assert body["variables"] == {"vc_row": ROW}
    assert body["options"]["record"] is False
    assert len(body["pipeline"]) == 1
    step = body["pipeline"][0]
    assert step["action"] == "play_get_input"
    assert step["prompt"] == {"type": "file", "file_name": AUDIO}
    assert step["input"] == ["dtmf"] and step["dtmf"]["max_digits"] == 1
    assert step["on_result"] == {
        "type": "url",
        "url": f"https://api.anril.example/api/v1/voice-campaigns/hooks/{SECRET}/keypress?row={ROW}",
    }


def test_start_call_returns_piopiys_request_id(monkeypatch):
    sent = _answer(monkeypatch, 200, {"request": "2286a39f", "message": "call_queued"})
    assert asyncio.run(piopiy_client.start_call(**ARGS)) == "2286a39f"
    assert sent["url"] == "https://rest.piopiy.com/v3/voice/pcmo/call"
    assert sent["auth"] == "Bearer tok-123"
    assert sent["body"]["variables"] == {"vc_row": ROW}


def test_piopiy_refusal_raises_with_status_and_short_reason(monkeypatch):
    _answer(monkeypatch, 400, {"error": "invalid_request_body", "details": [{"message": "x" * 500}]})
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS))
    assert err.value.status == 400 and err.value.detail == "invalid_request_body"
    assert "tok-123" not in str(err.value)


def test_ok_reply_without_a_request_id_is_an_error(monkeypatch):
    _answer(monkeypatch, 200, {"message": "call_queued"})
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS))
    assert err.value.detail == "no_request_id"


def test_reply_that_is_not_json_is_an_error(monkeypatch):
    _answer(monkeypatch, 502, "<html>bad gateway</html>")
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS))
    assert err.value.status == 502


def test_never_reaching_piopiy_is_told_apart_from_no_reply(monkeypatch):
    """'unreachable' = no call was placed, safe to try this person again.
    'network' = sent but no reply, the call may have been placed, never retry."""
    # conftest refuses every real connection: exactly "we never reached Piopiy"
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS))
    assert err.value.status == 0 and err.value.detail == "unreachable"

    async def no_reply(self, request, **_kwargs):
        raise httpx.ReadTimeout("sent, then silence", request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", no_reply)
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS))
    assert err.value.status == 0 and err.value.detail == "network"


@pytest.mark.parametrize("error", [
    httpx.LocalProtocolError("Illegal header value b'Bearer tok-123\\n'"),  # the 1 Dec 2026 trial: a line break in the token
    httpx.UnsupportedProtocol("Request URL has an unsupported protocol"),
    httpx.InvalidURL("Invalid non-printable ASCII character in URL"),
])
def test_a_request_that_could_not_even_be_built_counts_as_never_sent(monkeypatch, error):
    """Regression: these were filed under 'network' (sent, maybe placed), so the person was closed as
    'no answer' and never tried again although nothing left the server. They are a broken setting:
    the same label as a missing one, which hands the person back and stops the pass."""
    async def cannot_send(self, request, **_kwargs):
        raise error

    monkeypatch.setattr(httpx.AsyncClient, "send", cannot_send)
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS))
    assert err.value.status == 0 and err.value.detail == "not_configured"


@pytest.mark.parametrize("missing", ["piopiy_token", "piopiy_app_id", "piopiy_webhook_secret", "public_base_url"])
def test_missing_setting_refuses_before_any_request(monkeypatch, missing):
    monkeypatch.setattr(settings, missing, None)
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS))
    assert err.value.status == 0 and err.value.detail == "not_configured"


@pytest.mark.parametrize("field,value", [
    ("to_number", "98400"), ("to_number", "+919345679286"), ("caller_id", ""),
    ("audio_url", "http://insecure.example/a.wav"), ("call_row_id", "not-a-uuid"),
])
def test_bad_input_refuses_before_any_request(field, value):
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**{**ARGS, field: value}))
    assert err.value.detail == "bad_input"


def test_dry_run_on_a_laptop_places_no_call(monkeypatch):
    """`make dev-backend` sets OUTBOUND_MODE=dry_run: the guard answers instead of Piopiy."""
    monkeypatch.setattr(settings, "outbound_mode", "dry_run")
    monkeypatch.setattr(settings, "outbound_allow_to", "")
    install_outbound_guard()
    try:
        request_id = asyncio.run(piopiy_client.start_call(**ARGS))
    finally:
        uninstall_outbound_guard()
    assert request_id.startswith("DRYRUN-")


def test_a_short_webhook_secret_counts_as_not_configured(monkeypatch):
    """The secret word in the path is the only lock on the webhook addresses."""
    monkeypatch.setattr(settings, "piopiy_webhook_secret", "short")
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS))
    assert err.value.detail == "not_configured"


# ---- live connect (migration 360) ----
def test_connect_step_is_the_shape_that_rang_the_second_phone():
    # The exact step a real call accepted on 1 Dec 2026 (second phone rang about 1.5 s later).
    step = piopiy_client.build_connect_step(caller_id="917948568665", to_number="919840011223", call_row_id=ROW)
    assert step == {
        "action": "connect",
        "params": {"caller_id": "917948568665", "strategy": "sequential",
                   "options": {"ring_timeout_sec": 20},
                   "metadata": {"vc_row": ROW, "vc_leg": "b"}},   # comes back as the telecaller report's `variables`
        "endpoints": [{"type": "pstn", "number": "919840011223"}],
    }


def test_a_plain_campaign_call_is_capped_at_three_minutes_and_a_connect_one_at_fifteen(monkeypatch):
    assert piopiy_client.build_call_body(**ARGS)["options"]["max_duration_sec"] == 180
    sent = _answer(monkeypatch, 200, {"request": "2286a39f", "message": "call_queued"})
    asyncio.run(piopiy_client.start_call(**ARGS, max_seconds=900))
    assert sent["body"]["options"]["max_duration_sec"] == 900     # room for the talk with the telecaller


@pytest.mark.parametrize("seconds", [0, 60, 901, 86400])
def test_a_call_length_outside_3_to_15_minutes_refuses_before_any_request(seconds):
    # One shared account pays per minute: nothing may ask Piopiy for an hours-long call.
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_call(**ARGS, max_seconds=seconds))
    assert err.value.detail == "bad_input"


def test_a_persons_values_travel_with_the_call_and_vc_row_always_wins():
    """Madurai's Ravi: {"city": "Madurai"} rides along; a file column named vc_row cannot replace our tag."""
    body = piopiy_client.build_call_body(**ARGS, values={"city": "Madurai", "vc_row": "evil", "bad key": "x"})
    assert body["variables"] == {"city": "Madurai", "vc_row": ROW}
    assert piopiy_client.build_call_body(**ARGS, values=None)["variables"] == {"vc_row": ROW}
    assert piopiy_client.build_call_body(**ARGS, values={})["variables"] == {"vc_row": ROW}


def test_start_call_sends_the_values_and_nothing_else_changes(monkeypatch):
    sent = _answer(monkeypatch, 200, {"request": "2286a39f", "message": "call_queued"})
    asyncio.run(piopiy_client.start_call(**ARGS, values={"city": "Madurai"}))
    assert sent["body"]["variables"] == {"city": "Madurai", "vc_row": ROW}
    plain = piopiy_client.build_call_body(**ARGS)
    with_values = piopiy_client.build_call_body(**ARGS, values={"city": "Madurai"})
    assert {k: v for k, v in with_values.items() if k != "variables"} == {k: v for k, v in plain.items() if k != "variables"}


# ---- the AI agent (migration 362) ----
AGENT = "7c1e0000-0000-4000-8000-000000000001"
AI_ARGS = dict(caller_id="917948568665", to_number="919345679286", agent_id=AGENT, call_row_id=ROW, max_seconds=300)


def test_an_agent_call_sends_only_the_fields_piopiy_accepts(monkeypatch):
    sent = _answer(monkeypatch, 200, {"request": "req-ai", "message": "call_queued"})
    assert asyncio.run(piopiy_client.start_agent_call(**AI_ARGS, values={"city": "Madurai"})) == "req-ai"
    assert sent["url"] == piopiy_client.AGENT_CALL_URL
    assert set(sent["body"]) == {"caller_id", "to_number", "agent_id", "variables", "options"}
    assert sent["body"]["variables"] == {"city": "Madurai", "vc_row": ROW}
    assert sent["body"]["options"]["max_duration_sec"] == 300


def test_agent_not_running_is_told_apart(monkeypatch):
    _answer(monkeypatch, 400, {"error": "ai_agent_not_running"})
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_agent_call(**AI_ARGS))
    assert err.value.detail == piopiy_client.AI_AGENT_DOWN


@pytest.mark.parametrize("agent_id", [None, "", "not-a-uuid"])
def test_no_agent_set_up_counts_as_the_ai_being_down_and_sends_nothing(monkeypatch, agent_id):
    sent = _answer(monkeypatch, 200, {"request": "x"})
    with pytest.raises(piopiy_client.PiopiyError) as err:
        asyncio.run(piopiy_client.start_agent_call(**{**AI_ARGS, "agent_id": agent_id}))
    assert err.value.detail == piopiy_client.AI_AGENT_DOWN and sent == {}


def test_a_telecaller_call_joins_the_person_straight_to_the_telecaller(monkeypatch):
    sent = _answer(monkeypatch, 200, {"request": "req-tc"})
    asyncio.run(piopiy_client.start_telecaller_call(caller_id="917948568665", to_number="919345679286",
                                                     telecaller_number="919840011223", call_row_id=ROW))
    [step] = sent["body"]["pipeline"]
    assert step["action"] == "connect" and step["endpoints"] == [{"type": "pstn", "number": "919840011223"}]
    assert sent["body"]["options"]["max_duration_sec"] == 900


def test_the_join_the_ai_step_names_the_agent_and_our_row():
    step = piopiy_client.build_agent_join_step(agent_id=AGENT, call_row_id=ROW)
    assert step["endpoints"] == [{"type": "agent", "id": AGENT}]
    assert step["params"]["metadata"] == {"vc_row": ROW, "vc_leg": "ai"}


# ---- recording every bulk call (plan 2026-12-03-record-every-bulk-call, Task 1) ----
def test_record_off_keeps_the_body_exactly_as_before(monkeypatch):
    monkeypatch.setattr(settings, "piopiy_record_calls", False)
    body = piopiy_client.build_call_body(**ARGS)
    assert [s["action"] for s in body["pipeline"]] == ["play_get_input"]
    assert body["options"]["record"] is False


def test_record_on_puts_the_record_step_first(monkeypatch):
    # Piopiy's docs (pcmo-actions/record): recording starts at the record step and runs until hang-up, so as
    # the FIRST step ONE file holds the message, the key press and any live talk after a press of 1.
    # options.record = true (8 Dec 2026) was accepted but recorded nothing: it is not a documented field.
    monkeypatch.setattr(settings, "piopiy_record_calls", True)
    body = piopiy_client.build_call_body(**ARGS)
    assert body["pipeline"][0] == piopiy_client.RECORD_STEP == {"action": "record", "format": "mp3", "channels": "dual"}
    assert body["pipeline"][1]["action"] == "play_get_input"
    assert "record" not in body["options"]  # the step alone, so a test shows what the step does


def test_telecaller_call_records_too_when_on(monkeypatch):
    kwargs = dict(caller_id="917948568665", to_number="919345679286", telecaller_number="919840011223", call_row_id=ROW)
    monkeypatch.setattr(settings, "piopiy_record_calls", False)
    off = piopiy_client.build_telecaller_call_body(**kwargs)
    assert [s["action"] for s in off["pipeline"]] == ["connect"] and off["options"]["record"] is False
    monkeypatch.setattr(settings, "piopiy_record_calls", True)
    on = piopiy_client.build_telecaller_call_body(**kwargs)
    assert [s["action"] for s in on["pipeline"]] == ["record", "connect"] and "record" not in on["options"]
