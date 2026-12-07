"""Bulk Calls AI agent (migration 362): the campaign choices and the Call AI page, on the client's screen routes.

Example: AstroTamil (AI switched on by the Anril team, own Gemini key saved) creates "Pongal offer" with the AI
talking from the first second and no recording; Kelir (AI off) is refused; a recording campaign can send a
press of 1 to the AI. The Call AI page saves its own facts, separate from the WhatsApp setup.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import voice_campaigns as vc  # noqa: E402
from app.services import voice_campaign_common as common  # noqa: E402
from app.services.voice_campaign_common import BulkCallsConfig, CALLS, CAMPAIGNS  # noqa: E402
from tests.test_voice_campaigns_routes import GOOD_AUDIO, _Result, _campaign, _create, env  # noqa: E402,F401

AI_ON = BulkCallsConfig(enabled=True, caller_id="917948568665", monthly_answered_cap=2000,
                        ai_enabled=True, ai_monthly_minutes_cap=600)
GOAL = {"goal": "Pongal offer: 20% off reports till 15 Jan", "interested_rule": "wants the offer or a call back"}


@pytest.fixture
def ai(env, monkeypatch):
    """env with the AI switched on, a Gemini key saved, and the AI month-usage function answering."""
    env.config = AI_ON
    env.gemini_key = True
    monkeypatch.setattr(vc, "_has_gemini_key", lambda _tenant: env.gemini_key)
    env.ai_usage = {"calls": 0, "seconds": 0, "provider_inr": 0, "line_inr": 0}
    plain_rpc = env.db.rpc

    def rpc(fn, params):
        if fn == "voice_ai_month_usage":
            return type("_Rpc", (), {"execute": lambda _self: _Result([dict(env.ai_usage)])})()
        return plain_rpc(fn, params)

    env.db.rpc = rpc
    env.settings_rows = {}

    def fake_get_setting(key, fallback=None, tenant_id=None):
        return env.settings_rows.get((tenant_id, key), fallback)

    monkeypatch.setattr(common, "get_setting", fake_get_setting)
    monkeypatch.setattr(vc, "get_setting", fake_get_setting)
    env.saved = []

    def fake_save(tenant_id, key, value):
        env.saved.append((tenant_id, key, value))
        env.settings_rows[(tenant_id, key)] = value

    monkeypatch.setattr(vc, "_save_tenant_setting", fake_save)
    return env


def _ai_create(env, **over):
    body = {"name": "Pongal offer", "mode": "ai", "contacts": [{"phone": "9840011223"}], "ai_settings": dict(GOAL)}
    body.update(over)
    return env.client.post("/vc/", json=body)


# ── creating campaigns that use the AI ────────────────────────────────────────

def test_ai_campaign_needs_no_recording_and_saves_its_settings(ai):
    res = _ai_create(ai)
    assert res.status_code == 200, res.text
    row = ai.db.tables[CAMPAIGNS][0]
    assert row["mode"] == "ai" and row.get("audio_url") is None
    assert row["ai_settings"] == {**GOAL, "handover": "warm", "on_ai_down": "pause", "max_seconds": 300}


def test_ai_settings_are_trimmed_and_choices_kept(ai):
    res = _ai_create(ai, ai_settings={"goal": "  Pongal offer  ", "interested_rule": " wants it ",
                                      "handover": "blind", "on_ai_down": "telecaller", "max_seconds": 120})
    assert res.status_code == 200, res.text
    assert ai.db.tables[CAMPAIGNS][0]["ai_settings"] == {
        "goal": "Pongal offer", "interested_rule": "wants it", "handover": "blind",
        "on_ai_down": "telecaller", "max_seconds": 120}


def test_ai_refused_when_the_ai_is_not_switched_on(ai):
    ai.config = BulkCallsConfig(enabled=True, caller_id="917948568665", monthly_answered_cap=2000)
    res = _ai_create(ai)
    assert res.status_code == 403 and "Anril AI is not switched on" in res.json()["detail"]
    assert ai.db.tables[CAMPAIGNS] == []


def test_ai_refused_without_the_clients_gemini_key(ai):
    ai.gemini_key = False
    res = _ai_create(ai)
    assert res.status_code == 400 and "Gemini key" in res.json()["detail"]


@pytest.mark.parametrize("settings", [None, {"goal": "   ", "interested_rule": "x"}, {"goal": "x", "interested_rule": " "}])
def test_ai_needs_a_goal_and_an_interested_rule(ai, settings):
    res = _ai_create(ai, ai_settings=settings)
    assert res.status_code == 400 and "goal" in res.json()["detail"]
    assert ai.db.tables[CAMPAIGNS] == []


def test_ai_down_play_the_recording_needs_a_recording(ai):
    res = _ai_create(ai, ai_settings={**GOAL, "on_ai_down": "recording"})
    assert res.status_code == 400 and "recording to play" in res.json()["detail"]
    ok = _ai_create(ai, ai_settings={**GOAL, "on_ai_down": "recording"}, audio_url=GOOD_AUDIO)
    assert ok.status_code == 200, ok.text
    assert ai.db.tables[CAMPAIGNS][0]["audio_url"] == GOOD_AUDIO


def test_ai_down_ring_a_telecaller_needs_a_telecaller_mobile(ai):
    ai.telecallers = {"with_mobile": 0, "free_now": 0, "free_names": []}
    res = _ai_create(ai, ai_settings={**GOAL, "on_ai_down": "telecaller"})
    assert res.status_code == 400 and "mobile number" in res.json()["detail"]


def test_ai_down_second_agent_needs_one_set_up(ai, monkeypatch):
    monkeypatch.setattr(vc.settings, "piopiy_ai_second_agent_id", None)
    res = _ai_create(ai, ai_settings={**GOAL, "on_ai_down": "second_agent"})
    assert res.status_code == 400 and "backup Anril AI" in res.json()["detail"]
    monkeypatch.setattr(vc.settings, "piopiy_ai_second_agent_id", "11111111-2222-3333-4444-555555555555")
    assert _ai_create(ai, ai_settings={**GOAL, "on_ai_down": "second_agent"}).status_code == 200


def test_ai_campaign_cannot_send_press_1_to_the_ai(ai):
    res = _ai_create(ai, on_interested="ai")
    assert res.status_code == 400


def test_recording_campaign_can_send_press_1_to_the_ai(ai):
    res = _create(ai, [{"phone": "9840011223"}], on_interested="ai", ai_settings=dict(GOAL))
    assert res.status_code == 200, res.text
    row = ai.db.tables[CAMPAIGNS][0]
    assert row.get("mode", "recording") == "recording" and row["on_interested"] == "ai" and row["ai_settings"]["goal"] == GOAL["goal"]


def test_recording_campaign_without_the_ai_stores_no_ai_settings(ai):
    res = _create(ai, [{"phone": "9840011223"}], ai_settings=dict(GOAL))
    assert res.status_code == 200
    assert ai.db.tables[CAMPAIGNS][0].get("ai_settings") is None


def test_recording_mode_still_needs_a_recording(ai):
    res = ai.client.post("/vc/", json={"name": "x", "contacts": [{"phone": "9840011223"}]})
    assert res.status_code == 400 and res.json()["detail"] == "Pick a saved recording or upload one."


def test_press_1_means_ai_on_an_ai_press_campaign():
    assert common.key_action({"on_interested": "ai"}, "1") == "ai"
    assert common.key_action({"on_interested": "connect"}, "1") == "connect"
    assert common.key_action({"on_interested": "callback"}, "1") == "callback"


def test_call_again_keeps_the_ai_choice(ai):
    old = _campaign(status="done", mode="ai", audio_url=None, ai_settings={**GOAL, "handover": "warm",
                    "on_ai_down": "pause", "max_seconds": 300}, on_interested="callback")
    ai.db.tables[CAMPAIGNS] = [old]
    ai.db.tables[CALLS] = [{"id": "c1", "campaign_id": old["id"], "tenant_id": ai.tenant, "phone": "919840011223",
                            "name": None, "lead_id": None, "status": "done", "result": "no_answer"}]
    res = ai.client.post(f"/vc/{old['id']}/call-no-answers-again")
    assert res.status_code == 200, res.text
    new = [c for c in ai.db.tables[CAMPAIGNS] if c["id"] != old["id"]][0]
    assert new["mode"] == "ai" and new["ai_settings"] == old["ai_settings"]


def test_call_again_on_an_ai_campaign_refused_once_the_ai_is_off(ai):
    old = _campaign(status="done", mode="ai", audio_url=None, ai_settings=dict(GOAL))
    ai.db.tables[CAMPAIGNS] = [old]
    ai.db.tables[CALLS] = [{"id": "c1", "campaign_id": old["id"], "tenant_id": ai.tenant, "phone": "919840011223",
                            "name": None, "lead_id": None, "status": "done", "result": "no_answer"}]
    ai.config = BulkCallsConfig(enabled=True, caller_id="917948568665", monthly_answered_cap=2000)
    assert ai.client.post(f"/vc/{old['id']}/call-no-answers-again").status_code == 403


def test_summary_and_calls_carry_the_ai_columns(ai):
    camp = _campaign(status="done", mode="ai", audio_url=None, ai_settings=dict(GOAL))
    ai.db.tables[CAMPAIGNS] = [camp]
    ai.db.tables[CALLS] = [{"id": "c1", "campaign_id": camp["id"], "tenant_id": ai.tenant, "phone": "919840011223",
                            "name": "Ravi", "lead_id": None, "status": "done", "result": "interested",
                            "created_at": "2026-12-02T10:00:00+00:00", "call_kind": "ai",
                            "ai_reason": "wants it for his son", "ai_note": None, "ai_handover": "warm"}]
    body = ai.client.get(f"/vc/{camp['id']}").json()
    assert body["campaign"]["mode"] == "ai" and body["campaign"]["ai_settings"] == GOAL
    call = body["calls"][0]
    assert (call["call_kind"], call["ai_reason"], call["ai_handover"]) == ("ai", "wants it for his son", "warm")


# ── config: the AI part ───────────────────────────────────────────────────────

def test_config_shows_the_ai_switch_and_this_months_ai_use(ai):
    ai.ai_usage = {"calls": 140, "seconds": 21300, "provider_inr": 196.4, "line_inr": 136.5}
    body = ai.client.get("/vc/config").json()
    assert body["ai"] == {"enabled": True, "has_gemini_key": True, "second_agent": bool(vc.settings.piopiy_ai_second_agent_id),
                          "usage": {"calls": 140, "minutes": 355, "minutes_cap": 600,
                                    "provider_rupees": 196.4, "line_rupees": 136.5}}


def test_config_ai_off_skips_the_usage_read(ai):
    ai.config = BulkCallsConfig(enabled=True, caller_id="917948568665", monthly_answered_cap=2000)
    body = ai.client.get("/vc/config").json()
    assert body["ai"]["enabled"] is False and body["ai"]["usage"] is None


# ── the Call AI page ──────────────────────────────────────────────────────────

def test_call_ai_page_starts_empty_with_every_voice(ai):
    body = ai.client.get("/vc/call-ai").json()
    assert body["profile"] == {"about": "", "products": "", "questions": "", "tone": "", "never": "",
                               "voice": "Kore", "transcript": "summary"}
    assert "Kore" in body["voices"] and "Puck" in body["voices"] and len(body["voices"]) == 30
    assert body["has_whatsapp_setup"] is False and body["has_gemini_key"] is True


def test_call_ai_page_saves_cleaned_values_for_this_client_only(ai):
    res = ai.client.put("/vc/call-ai", json={"about": "  AstroTamil horoscope reports ", "products": "Match Rs 499",
                                             "voice": "Puck", "transcript": "full"})
    assert res.status_code == 200, res.text
    tenant, key, value = ai.saved[0]
    assert (tenant, key) == (ai.tenant, "call_ai_profile")
    saved = json.loads(value)
    assert saved["about"] == "AstroTamil horoscope reports" and saved["voice"] == "Puck" and saved["transcript"] == "full"
    assert ai.client.get("/vc/call-ai").json()["profile"]["products"] == "Match Rs 499"


def test_call_ai_page_refuses_an_unknown_voice_or_transcript_choice(ai):
    assert ai.client.put("/vc/call-ai", json={"voice": "Bogus"}).status_code == 422
    assert ai.client.put("/vc/call-ai", json={"transcript": "everything"}).status_code == 422
    assert ai.saved == []


def test_copy_from_whatsapp_fills_from_the_business_profile_without_saving(ai):
    ai.settings_rows[(ai.tenant, "business_description")] = (
        "ABOUT US\nAstroTamil: Tamil horoscope reports.\n\nHOW CUSTOMERS BUY\nMarriage match Rs 499 on WhatsApp.\n\n"
        "HOW TO SOUND\nWarm and respectful.\n\nWHAT YOU MUST NEVER DO\nNever promise results.")
    body = ai.client.get("/vc/call-ai/from-whatsapp").json()
    assert body["profile"]["about"] == "AstroTamil: Tamil horoscope reports."
    assert body["profile"]["products"] == "Marriage match Rs 499 on WhatsApp."
    assert body["profile"]["tone"] == "Warm and respectful."
    assert body["profile"]["never"] == "Never promise results."
    assert ai.saved == []


def test_copy_from_whatsapp_404_when_there_is_no_whatsapp_setup(ai):
    assert ai.client.get("/vc/call-ai/from-whatsapp").status_code == 404


# ── the operator's switch, read from app_settings 'bulk_calls' ────────────────

@pytest.mark.parametrize("raw, want", [
    ({"enabled": True, "caller_id": "917948568665", "ai_enabled": True, "ai_monthly_minutes_cap": 600}, (True, 600)),
    ({"enabled": True, "caller_id": "917948568665", "ai_enabled": True}, (True, 500)),          # default cap
    ({"enabled": True, "caller_id": "917948568665", "ai_enabled": "yes"}, (False, 500)),        # only a real true
    ({"enabled": False, "caller_id": "917948568665", "ai_enabled": True}, (False, 500)),        # Bulk Calls off
    ({"enabled": True, "caller_id": "917948568665", "ai_monthly_minutes_cap": "lots"}, (False, 500)),
])
def test_ai_switch_and_cap_are_read_safely(monkeypatch, raw, want):
    monkeypatch.setattr(common, "get_setting", lambda *_a, **_k: json.dumps(raw))
    config = common.get_bulk_calls_config("t")
    assert (config.ai_enabled, config.ai_monthly_minutes_cap) == want


def test_call_ai_profile_cleaning_keeps_known_values_only():
    clean = common.clean_call_ai_profile({"about": "  AstroTamil  ", "voice": "Bogus", "transcript": "x",
                                          "products": "p" * 5000, "extra": "dropped"})
    assert clean["about"] == "AstroTamil" and clean["voice"] == "Kore" and clean["transcript"] == "summary"
    assert len(clean["products"]) == 3000 and "extra" not in clean


# ── results: the AI meter and one person's conversation ───────────────────────

CALL_ID = "11111111-1111-4111-8111-111111111111"
METER = {"calls": 40, "minutes": 62, "provider_rupees": 49.5, "line_rupees": 31.2,
         "outcomes": {"interested": 9, "not_interested": 20, "handed_over": 5, "order_notes": 2, "failed": 1},
         "quality": {"reply_ms_avg": 900, "reply_ms_max": 2400, "interruptions": 3, "cut_off": 1}}


def _ai_campaign_with_call(ai, **over):
    camp = _campaign(status="done", **over)
    ai.db.tables[CAMPAIGNS] = [camp]
    ai.db.tables[CALLS] = [{"id": CALL_ID, "campaign_id": camp["id"], "tenant_id": ai.tenant, "phone": "919840011223",
                            "name": "Ravi", "status": "done", "result": "interested",
                            "created_at": "2026-12-02T10:00:00+00:00", "call_kind": "ai"}]
    return camp


def test_detail_carries_the_ai_meter_for_an_ai_campaign(ai, monkeypatch):
    asked = []
    monkeypatch.setattr(vc, "campaign_meter", lambda _db, tenant, cid: asked.append((tenant, cid)) or METER)
    camp = _ai_campaign_with_call(ai, mode="ai", audio_url=None, ai_settings=dict(GOAL))
    body = ai.client.get(f"/vc/{camp['id']}").json()
    assert body["ai_meter"] == METER and asked == [(ai.tenant, camp["id"])]


def test_detail_carries_the_ai_meter_when_press_1_goes_to_the_ai(ai, monkeypatch):
    monkeypatch.setattr(vc, "campaign_meter", lambda *_a: METER)
    camp = _ai_campaign_with_call(ai, mode="recording", on_interested="ai")
    assert ai.client.get(f"/vc/{camp['id']}").json()["ai_meter"] == METER


def test_detail_has_no_ai_meter_for_a_plain_recording_campaign(ai, monkeypatch):
    monkeypatch.setattr(vc, "campaign_meter", lambda *_a: pytest.fail("meter must not be read"))
    camp = _ai_campaign_with_call(ai, mode="recording", on_interested="callback")
    assert ai.client.get(f"/vc/{camp['id']}").json()["ai_meter"] is None


def test_detail_shows_why_a_running_ai_campaign_waits(ai):
    camp = _ai_campaign_with_call(ai, mode="ai", audio_url=None, ai_settings=dict(GOAL))
    camp.update(status="running", stop_reason="ai_paused")
    body = ai.client.get(f"/vc/{camp['id']}").json()
    assert (body["campaign"]["status"], body["campaign"]["stop_reason"]) == ("running", "ai_paused")


def _conversation(ai, camp, tenant=None, call_id=CALL_ID):
    ai.db.tables[vc.AI_CALLS] = [{"id": "a1", "tenant_id": tenant or ai.tenant, "call_row_id": call_id,
                                  "summary": "Ravi wants the offer for his son.",
                                  "transcript": [{"role": "ai", "text": "Hello Ravi"},
                                                 {"role": "person", "text": "Yes, tell me"}]}]


def test_conversation_returns_summary_and_transcript(ai):
    camp = _ai_campaign_with_call(ai, mode="ai", audio_url=None, ai_settings=dict(GOAL))
    _conversation(ai, camp)
    res = ai.client.get(f"/vc/{camp['id']}/calls/{CALL_ID}/ai")
    assert res.status_code == 200, res.text
    assert res.json() == {"summary": "Ravi wants the offer for his son.",
                          "transcript": [{"role": "ai", "text": "Hello Ravi"}, {"role": "person", "text": "Yes, tell me"}]}


def test_conversation_404_when_the_call_had_no_ai(ai):
    camp = _ai_campaign_with_call(ai, mode="ai", audio_url=None, ai_settings=dict(GOAL))
    assert ai.client.get(f"/vc/{camp['id']}/calls/{CALL_ID}/ai").status_code == 404


def test_conversation_404_for_another_clients_campaign_and_call(ai):
    camp = _ai_campaign_with_call(ai, mode="ai", audio_url=None, ai_settings=dict(GOAL))
    _conversation(ai, camp)
    ai.tenant = "99999999-9999-4999-8999-999999999999"
    assert ai.client.get(f"/vc/{camp['id']}/calls/{CALL_ID}/ai").status_code == 404


def test_conversation_404_when_the_call_is_in_a_different_campaign(ai):
    camp = _ai_campaign_with_call(ai, mode="ai", audio_url=None, ai_settings=dict(GOAL))
    other = _campaign(status="done", mode="ai")
    ai.db.tables[CAMPAIGNS].append(other)
    _conversation(ai, camp)
    assert ai.client.get(f"/vc/{other['id']}/calls/{CALL_ID}/ai").status_code == 404


def test_conversation_404_for_a_made_up_id(ai):
    camp = _ai_campaign_with_call(ai, mode="ai", audio_url=None, ai_settings=dict(GOAL))
    assert ai.client.get(f"/vc/{camp['id']}/calls/not-an-id/ai").status_code == 404
