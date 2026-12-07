"""Bulk Calls AI agent, slice A4: placing AI calls, the four "if the AI is down" choices, the AI caps,
the longer wait for AI calls in the stuck sweep, and press 1 -> the AI.
Reuses the dispatcher tests' fake world (one fake database + a recorder for every Piopiy request).
"""
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.services import piopiy_client  # noqa: E402
from app.services import voice_campaign_dispatcher as disp  # noqa: E402
from app.services.voice_campaign_common import CALLS, CAMPAIGNS, BulkCallsConfig  # noqa: E402
from tests.test_voice_campaign_dispatcher import (  # noqa: E402
    CAMP_A, CAMP_B, INSIDE, World, _call, _campaign, _piopiy_error,
)

AGENT = "7c1e0000-0000-4000-8000-000000000001"
SECOND = "7c1e0000-0000-4000-8000-000000000002"
AI = {"goal": "Pongal offer", "interested_rule": "wants it", "handover": "warm", "max_seconds": 300}


def _ai_campaign(cid=CAMP_A, on_ai_down="pause", **over):
    return _campaign(cid, **{"mode": "ai", "on_interested": "callback", "ai_settings": {**AI, "on_ai_down": on_ai_down},
                             **over})


class AiWorld(World):
    """World plus the AI side: which agents are running, the telecaller claim, and the AI minutes used."""

    def __init__(self, monkeypatch, campaigns, calls, running=(AGENT,), ai_enabled=True, minutes=0, free=True):
        super().__init__(monkeypatch, campaigns, calls)
        self.config = BulkCallsConfig(enabled=True, caller_id="917948568665", monthly_answered_cap=2000,
                                      ai_enabled=ai_enabled, ai_monthly_minutes_cap=600)
        self.running, self.agent_calls, self.telecaller_calls = set(running), [], []
        self.free, self.minutes, self.telecaller_fail = free, minutes, None
        monkeypatch.setattr(settings, "piopiy_ai_agent_id", AGENT)
        monkeypatch.setattr(settings, "piopiy_ai_second_agent_id", SECOND)
        monkeypatch.setattr(piopiy_client, "start_agent_call", self._agent_call)
        monkeypatch.setattr(piopiy_client, "start_telecaller_call", self._telecaller_call)
        monkeypatch.setattr(disp, "claim_free_telecaller", self._claim)
        monkeypatch.setattr(disp, "ai_minutes_used", lambda _db, _t, _since: self.minutes)

    async def _agent_call(self, *, caller_id, to_number, agent_id, call_row_id, max_seconds, **extra):
        if agent_id not in self.running:
            raise _piopiy_error(400, piopiy_client.AI_AGENT_DOWN)
        self.agent_calls.append((call_row_id, agent_id, max_seconds))
        return f"ai-{call_row_id}"

    async def _telecaller_call(self, *, caller_id, to_number, telecaller_number, call_row_id, **extra):
        if self.telecaller_fail:
            raise self.telecaller_fail
        self.telecaller_calls.append((call_row_id, telecaller_number))
        return f"tc-{call_row_id}"

    def _claim(self, db, row, later):
        if not self.free:
            return None
        db.table(CALLS).update({"connect_status": "ringing", "connect_caller_id": "tc-1"}).eq("id", row["id"]).execute()
        return {"id": "tc-1", "phone": "919840011223"}

    def row(self, rid):
        return next(r for r in self.db.tables[CALLS] if r["id"] == rid)

    def campaign(self, cid=CAMP_A):
        return next(c for c in self.db.tables[CAMPAIGNS] if c["id"] == cid)


def test_an_ai_campaign_places_an_agent_call_with_its_max_length(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign()], [_call("a1", n=1)])
    assert w.run() == 1
    assert w.agent_calls == [("a1", AGENT, 300)] and w.started == []
    assert w.row("a1")["call_kind"] == "ai" and w.row("a1")["piopiy_request_id"] == "ai-a1"


def test_ai_down_and_pause_puts_the_person_back_and_skips_only_that_campaign(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(), _campaign(CAMP_B)],
                [_call("a1", n=1), _call("a2", n=2), _call("b1", CAMP_B, n=3)], running=())
    assert w.run() == 1
    assert w.started == ["b1"]                                     # the recording campaign still goes out
    assert w.row("a1")["status"] == "queued" and w.row("a2")["status"] == "queued"
    assert w.campaign()["stop_reason"] == "ai_paused" and w.campaign()["status"] == "running"


def test_the_paused_banner_goes_when_the_ai_takes_a_call_again(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(stop_reason="ai_paused")], [_call("a1", n=1)])
    assert w.run() == 1
    assert w.campaign()["stop_reason"] is None


def test_ai_down_and_recording_plays_the_recording_instead(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(on_ai_down="recording")], [_call("a1", n=1)], running=())
    assert w.run() == 1
    assert w.started == ["a1"] and w.row("a1")["call_kind"] == "recording"


def test_the_recording_instead_keeps_a_15_minute_line_when_1_rings_a_telecaller(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(on_ai_down="recording", on_interested="connect")], [_call("a1", n=1)],
                running=())
    w.run()
    assert w.extra["a1"]["max_seconds"] == 900


def test_ai_down_and_second_agent_tries_the_second_agent(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(on_ai_down="second_agent")], [_call("a1", n=1)], running=(SECOND,))
    assert w.run() == 1
    assert w.agent_calls == [("a1", SECOND, 300)]


def test_both_agents_down_pauses(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(on_ai_down="second_agent")], [_call("a1", n=1)], running=())
    assert w.run() == 0
    assert w.row("a1")["status"] == "queued" and w.campaign()["stop_reason"] == "ai_paused"


def test_ai_down_and_telecaller_rings_a_free_telecaller(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(on_ai_down="telecaller")], [_call("a1", n=1)], running=())
    assert w.run() == 1
    assert w.telecaller_calls == [("a1", "919840011223")] and w.row("a1")["call_kind"] == "telecaller"


def test_ai_down_telecaller_and_nobody_free_goes_to_the_call_back_list(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(on_ai_down="telecaller")], [_call("a1", n=1)], running=(), free=False)
    assert w.run() == 0
    assert w.row("a1")["status"] == "done" and w.row("a1")["hangup_reason"] == "ai_down_none_free"
    assert w.callbacks == ["a1"]


def test_a_telecaller_call_piopiy_refused_frees_the_telecaller(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign(on_ai_down="telecaller")], [_call("a1", n=1)], running=())
    w.telecaller_fail = _piopiy_error(429, "busy")
    assert w.run() == 0
    assert w.row("a1")["status"] == "queued" and w.row("a1")["connect_status"] is None


def test_ai_switched_off_stops_an_ai_campaign(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign()], [_call("a1", n=1)], ai_enabled=False)
    assert w.run() == 0
    assert w.campaign()["status"] == "stopped" and w.campaign()["stop_reason"] == "ai_switched_off"


def test_ai_minutes_used_up_stops_an_ai_campaign(monkeypatch):
    w = AiWorld(monkeypatch, [_ai_campaign()], [_call("a1", n=1)], minutes=600)
    assert w.run() == 0
    assert w.campaign()["stop_reason"] == "ai_monthly_cap"


def test_a_recording_campaign_whose_1_goes_to_the_ai_is_not_stopped_by_the_ai_cap(monkeypatch):
    camp = _campaign(on_interested="ai", ai_settings={**AI, "on_ai_down": "pause"})
    w = AiWorld(monkeypatch, [camp], [_call("a1", n=1)], ai_enabled=False, minutes=9999)
    assert w.run() == 1
    assert w.extra["a1"] == {"max_seconds": 480}   # 3 min recording + 5 min with the AI


@pytest.mark.parametrize("minutes_ago,kind,swept", [(7, "ai", False), (21, "ai", True), (7, "recording", True)])
def test_the_sweep_waits_longer_for_an_ai_conversation(monkeypatch, minutes_ago, kind, swept):
    dialed = (INSIDE - timedelta(minutes=minutes_ago)).isoformat()
    w = AiWorld(monkeypatch, [_ai_campaign()], [_call("a1", n=1, status="dialing", dialed_at=dialed, call_kind=kind)])
    w.run()
    assert (w.row("a1")["status"] == "done") is swept


def test_a_swept_ai_call_keeps_the_ais_interested_verdict(monkeypatch):
    dialed = (INSIDE - timedelta(minutes=21)).isoformat()
    w = AiWorld(monkeypatch, [_ai_campaign()],
                [_call("a1", n=1, status="dialing", dialed_at=dialed, call_kind="ai", ai_verdict="interested")])
    w.run()
    assert w.row("a1")["result"] == "interested" and w.callbacks == ["a1"]


# ---- press 1 -> the AI ----

def test_press_1_on_a_press_1_to_ai_campaign_joins_the_agent(monkeypatch):
    from tests.test_voice_campaign_results import KEYPRESS, ROW
    from tests import test_voice_campaign_results as rt
    from app.services import voice_campaign_results as results, voice_ai_meter

    db = rt.FakeDB(**{CALLS: [rt._row()], CAMPAIGNS: [{"id": rt.CAMPAIGN, "tenant_id": rt.TENANT,
                                                         "on_interested": "ai", "caller_id": "917948568665"}]})
    monkeypatch.setattr(results, "get_supabase", lambda: db)
    monkeypatch.setattr(settings, "piopiy_ai_agent_id", AGENT)
    state = {"ai": True, "minutes": 0}
    monkeypatch.setattr(results, "get_bulk_calls_config", lambda _t: BulkCallsConfig(
        enabled=True, caller_id="917948568665", monthly_answered_cap=1000, ai_enabled=state["ai"],
        ai_monthly_minutes_cap=600))
    monkeypatch.setattr(voice_ai_meter, "minutes_used", lambda *_a: state["minutes"])

    steps = results.handle_keypress(ROW, KEYPRESS)
    assert steps == [{"action": "connect", "params": {"metadata": {"vc_row": ROW, "vc_leg": "ai"}},
                      "endpoints": [{"type": "agent", "id": AGENT}]}]
    assert results.classify("answered", "1", {"on_interested": "ai"}) == "interested"  # AI down later: still a call-back

    for change in ({"ai": False}, {"ai": True, "minutes": 600}):
        state.update(change)
        db.tables[CALLS][0]["digits"] = None
        assert results.handle_keypress(ROW, KEYPRESS) is None          # hang up -> the report makes the call-back
