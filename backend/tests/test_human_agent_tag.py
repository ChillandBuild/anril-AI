"""Meta's Human Agent tag: a reply a PERSON typed may still reach an Instagram / Facebook customer up to
7 days after their last message (24 hours without it). Meta forbids it on automated messages, so only the
team's own reply asks for it, and only after Meta says the normal window is closed."""
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from app.services import ai_reply
from tests.fake_supabase import FakeSupabase

T = "11111111-1111-4111-8111-111111111111"
LEAD = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CLOSED = {"instagram": 2534022, "facebook": 2018278}   # Meta's "outside of allowed window" subcodes
TAG = {"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"}
SENDERS = [("instagram", "send_instagram"), ("facebook", "send_facebook")]


def _error(code: int, subcode: int | None, message: str) -> httpx.Response:
    return httpx.Response(400, json={"error": {"code": code, "error_subcode": subcode, "message": message}})


@pytest.fixture
def meta(monkeypatch):
    """A fake Meta. `closed` = the refusal subcode for an untagged send; `tag_ok` = our app may use the tag."""
    class Meta:
        bodies: list = []
        closed: int | None = None
        tag_ok = True
        other_error = False

    m = Meta()
    m.bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        m.bodies.append(body)
        if m.other_error:
            return _error(100, 2534014, "No matching user found")
        if "tag" in body and not m.tag_ok:
            return _error(100, None, "Unsupported message tag")
        if m.closed and "tag" not in body:
            return _error(10, m.closed, "This message is sent outside of allowed window.")
        return httpx.Response(200, json={"message_id": "m.out"})

    real = httpx.AsyncClient
    monkeypatch.setattr(ai_reply.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(ai_reply, "_blocked_recipient", AsyncMock(return_value=False))
    monkeypatch.setattr("app.config_dynamic.get_setting", lambda *a, **k: "token")
    monkeypatch.setattr(ai_reply, "_LAST_SEND_ERROR", "an old WhatsApp error")
    return m


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,sender", SENDERS)
async def test_a_late_team_reply_is_sent_with_the_human_agent_tag(meta, channel, sender):
    meta.closed = CLOSED[channel]
    assert await getattr(ai_reply, sender)("U1", "Sorry for the delay", tenant_id=T, by_person=True) == "m.out"
    assert [("tag" in b) for b in meta.bodies] == [False, True]
    assert meta.bodies[1] == {"recipient": {"id": "U1"}, "message": {"text": "Sorry for the delay"}, **TAG}


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,sender", SENDERS)
async def test_a_reply_inside_the_window_never_carries_the_tag(meta, channel, sender):
    assert await getattr(ai_reply, sender)("U1", "hi", tenant_id=T, by_person=True) == "m.out"
    assert meta.bodies == [{"recipient": {"id": "U1"}, "message": {"text": "hi"}}]


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,sender", SENDERS)
async def test_an_automatic_message_never_carries_the_tag(meta, channel, sender):
    meta.closed = CLOSED[channel]
    assert await getattr(ai_reply, sender)("U1", "Still interested?", tenant_id=T) is None
    assert len(meta.bodies) == 1 and "tag" not in meta.bodies[0]


@pytest.mark.asyncio
async def test_any_other_refusal_is_not_retried_with_the_tag(meta):
    meta.other_error = True
    assert await ai_reply.send_instagram("U1", "hi", tenant_id=T, by_person=True) is None
    assert len(meta.bodies) == 1
    assert ai_reply.get_last_send_error() == "No matching user found"   # not the old WhatsApp error


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,sender", SENDERS)
async def test_when_meta_refuses_the_tag_the_reason_is_plain(meta, channel, sender):
    meta.closed, meta.tag_ok = CLOSED[channel], False   # past 7 days, or the app is not approved yet
    assert await getattr(ai_reply, sender)("U1", "hi", tenant_id=T, by_person=True) is None
    assert ai_reply.get_last_send_error() == ai_reply.DM_WINDOW_CLOSED[channel]


@pytest.mark.asyncio
async def test_a_good_send_clears_the_old_error(meta):
    await ai_reply.send_instagram("U1", "hi", tenant_id=T)
    assert ai_reply.get_last_send_error() is None


def _route(monkeypatch, source: str, sent: AsyncMock):
    from app.routes import leads
    db = FakeSupabase()
    db.add("leads", id=LEAD, tenant_id=T, source=source, ig_user_id="U1", fb_user_id="U1", blocked_at=None)
    monkeypatch.setattr(leads, "get_supabase", lambda: db)
    monkeypatch.setattr(leads, f"send_{source}", sent)
    return leads, db


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["instagram", "facebook"])
async def test_a_reply_typed_in_chats_is_marked_as_a_persons(monkeypatch, source):
    sent = AsyncMock(return_value="m.1")
    leads, _ = _route(monkeypatch, source, sent)
    await leads.send_human_message(LEAD, leads.HumanMessage(content="hello"), {"tenant_id": T})
    assert sent.await_args.kwargs["by_person"] is True


@pytest.mark.asyncio
async def test_a_closed_window_tells_the_team_what_to_do_and_saves_nothing(monkeypatch):
    leads, db = _route(monkeypatch, "instagram", AsyncMock(return_value=None))
    monkeypatch.setattr(ai_reply, "_LAST_SEND_ERROR", ai_reply.DM_WINDOW_CLOSED["instagram"])
    with pytest.raises(HTTPException) as err:
        await leads.send_human_message(LEAD, leads.HumanMessage(content="hello"), {"tenant_id": T})
    assert err.value.status_code == 409
    assert err.value.detail == ai_reply.DM_WINDOW_CLOSED["instagram"]
    assert db.rows("messages") == []


def test_only_the_teams_own_reply_may_use_the_tag():
    """Tripwire: Meta can restrict the account when the tag goes on automated or bulk messages."""
    app = Path(__file__).resolve().parents[1] / "app"
    found = {}
    for path in app.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for hit in re.finditer(r"by_person\s*=\s*(?!by_person|False)\w", text):
            owner = re.findall(r"^(?:async )?def (\w+)", text[:hit.start()], re.M)[-1]
            found.setdefault((path.relative_to(app).as_posix(), owner), 0)
            found[(path.relative_to(app).as_posix(), owner)] += 1
    assert found == {("routes/leads.py", "send_human_message"): 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,sender", SENDERS)
async def test_a_missing_connection_never_shows_the_last_replys_reason(meta, monkeypatch, channel, sender):
    monkeypatch.setattr("app.config_dynamic.get_setting", lambda *a, **k: None)
    monkeypatch.setattr(ai_reply, "_LAST_SEND_ERROR", ai_reply.DM_WINDOW_CLOSED[channel])
    assert await getattr(ai_reply, sender)("U1", "hi", tenant_id=T, by_person=True) is None
    assert ai_reply.get_last_send_error() == f"{channel.capitalize()} is not connected"


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["instagram", "facebook"])
async def test_one_text_to_many_leads_never_asks_for_the_tag(monkeypatch, source):
    # Leads > Send message posts the same text to each picked lead: that is bulk, not a personal answer.
    sent = AsyncMock(return_value="m.1")
    leads, _ = _route(monkeypatch, source, sent)
    await leads.send_human_message(LEAD, leads.HumanMessage(content="Offer", bulk=True), {"tenant_id": T})
    assert sent.await_args.kwargs["by_person"] is False
