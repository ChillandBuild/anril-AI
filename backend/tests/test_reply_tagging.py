"""A reply that no longer follows the message it answers is tagged (quoted) to it, on every channel:
WhatsApp `context`, Instagram / Facebook `reply_to.mid`, Telegram `reply_parameters` (ai_reply)."""
import json

import httpx
import pytest

from app.services import ai_reply
from tests.fake_supabase import FakeSupabase

T, LEAD = "t1", "lead-1"


@pytest.fixture
def sent(monkeypatch):
    """Every request body the senders post; Meta answers 400 to a reply_to while `fail_reply_to` is set."""
    class Bodies(list):
        state = {"fail_reply_to": False}

    bodies = Bodies()
    state = bodies.state

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if state["fail_reply_to"] and "reply_to" in body:
            return httpx.Response(400, json={"error": {"message": "reply_to message not found"}})
        if "telegram" in str(request.url):
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})
        return httpx.Response(200, json={"message_id": "m.out"})

    real = httpx.AsyncClient
    monkeypatch.setattr(ai_reply.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def not_blocked(*a, **k):
        return False

    monkeypatch.setattr(ai_reply, "_blocked_recipient", not_blocked)
    monkeypatch.setattr("app.config_dynamic.get_setting", lambda *a, **k: "token")
    return bodies


@pytest.mark.asyncio
async def test_instagram_reply_is_tagged(sent):
    assert await ai_reply.send_instagram("IGU", "Yes, in red too", tenant_id=T, reply_to="MID1") == "m.out"
    assert sent[0]["reply_to"] == {"mid": "MID1"}


@pytest.mark.asyncio
async def test_facebook_reply_is_tagged(sent):
    await ai_reply.send_facebook("FBU", "Yes", tenant_id=T, reply_to="FB1")
    assert sent[0]["reply_to"] == {"mid": "FB1"}


@pytest.mark.asyncio
async def test_untagged_sends_are_unchanged(sent):
    await ai_reply.send_instagram("IGU", "hi", tenant_id=T)
    await ai_reply.send_telegram("TGU", "hi", tenant_id=T)
    assert "reply_to" not in sent[0] and "reply_parameters" not in sent[1]


@pytest.mark.asyncio
async def test_a_refused_tag_still_sends_the_reply(sent):
    # e.g. the customer deleted the message: the answer matters more than the tag
    sent.state["fail_reply_to"] = True
    assert await ai_reply.send_instagram("IGU", "Yes", tenant_id=T, reply_to="GONE") == "m.out"
    assert ["reply_to" in b for b in sent] == [True, False]


@pytest.mark.asyncio
async def test_telegram_reply_is_tagged(sent):
    assert await ai_reply.send_telegram("TGU", "Yes", tenant_id=T, reply_to="41") == "77"
    assert sent[0]["reply_parameters"] == {"message_id": 41, "allow_sending_without_reply": True}


def _thread(*ids, field="meta_message_id"):
    db = FakeSupabase()
    for mid in ids:
        db.add("messages", lead_id=LEAD, tenant_id=T, direction="inbound", **{field: mid})
    return db


def test_tag_only_when_a_newer_message_came_in():
    assert ai_reply._tag_target(_thread("A"), LEAD, T, "meta_message_id", "A") is None
    assert ai_reply._tag_target(_thread("A", "B"), LEAD, T, "meta_message_id", "A") == "A"
    assert ai_reply._tag_target(_thread("1", "2", field="tg_message_id"), LEAD, T, "tg_message_id", "1") == "1"
    assert ai_reply._tag_target(_thread("A"), LEAD, T, "meta_message_id", None) is None


def test_files_of_one_message_count_as_that_message():
    # Instagram / Facebook rows for a message's 2nd, 3rd file are "<mid>#1", "<mid>#2"
    assert ai_reply._tag_target(_thread("A", "A#1"), LEAD, T, "meta_message_id", "A") is None
    assert ai_reply._tag_target(_thread("A", "A#1", "B"), LEAD, T, "meta_message_id", "A#1") == "A"
