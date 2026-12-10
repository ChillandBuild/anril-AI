"""WhatsApp users with a username: a message with no phone used to be dropped without a trace. Now it makes
(or finds) a lead by WhatsApp ID, a number change moves the ID, a delivered status links the ID, and only
WhatsApp's "Share my number" reply sets a phone."""
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import BackgroundTasks, Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_supabase import FakeSupabase
from app.routes import webhook

T = "tenant-a"
PNID = "phone-number-a"
LAKSHMI_ID = "IN.13491208655302741918"


def _db() -> FakeSupabase:
    db = FakeSupabase()
    db.add("phone_numbers", meta_phone_number_id=PNID, tenant_id=T)
    return db


def _lead(db, **row) -> str:
    base = {"tenant_id": T, "phone": None, "wa_user_id": None, "wa_username": None, "name": None,
            "deleted_at": None, "score": 5, "segment": "C", "ai_enabled": True, "whatsapp_undeliverable": False}
    base.update(row)
    return db.add("leads", **base)["id"]


def _row(db, lead_id) -> dict:
    return next(r for r in db.rows("leads") if r["id"] == lead_id)


def _payload(value: dict) -> dict:
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": PNID}, **value}
    return {"entry": [{"id": "waba-1", "changes": [{"field": "messages", "value": value}]}]}


async def _post(db, payload):
    request = MagicMock(spec=Request)
    request.body = AsyncMock(return_value=json.dumps(payload).encode("utf-8"))
    request.headers = {"x-hub-signature-256": "sha256=ok"}
    tasks = MagicMock(spec=BackgroundTasks)
    with patch("app.routes.webhook.get_supabase", return_value=db), \
            patch("app.routes.webhook.verify_meta_signature", return_value=True), \
            patch("app.routes.webhook.new_lead_score_and_segment", return_value=(5, "C")), \
            patch("app.routes.webhook.record_stage_event"), \
            patch("app.services.assignment.get_supabase", return_value=db):
        await webhook.whatsapp_webhook(request, tasks)
    return tasks


def _asked(db, lead_id, days_ago: int = 0) -> None:
    """The team pressed Ask for number on this lead (the outbound message routes/leads.py writes)."""
    from datetime import datetime, timedelta, timezone
    from app.services.wa_identity import ASK_NUMBER_TAG
    db.add("messages", lead_id=lead_id, tenant_id=T, direction="outbound", channel="whatsapp",
           content=f"Could you share your phone number? {ASK_NUMBER_TAG}",
           created_at=(datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat())


def _text_from_username_user(with_phone: bool = False) -> dict:
    msg = {"id": "wamid.1", "timestamp": "1765000000", "type": "text", "text": {"body": "Hi, price?"},
           "from_user_id": LAKSHMI_ID}
    contact = {"profile": {"name": "Lakshmi", "username": "lakshmi_23"}, "user_id": LAKSHMI_ID}
    if with_phone:
        msg["from"] = "919876543210"
        contact["wa_id"] = "919876543210"
    return _payload({"contacts": [contact], "messages": [msg]})


@pytest.mark.asyncio
async def test_message_with_no_phone_makes_a_lead_instead_of_being_dropped():
    db = _db()
    tasks = await _post(db, _text_from_username_user())
    leads = db.rows("leads")
    assert len(leads) == 1
    assert leads[0]["phone"] is None
    assert leads[0]["wa_user_id"] == LAKSHMI_ID and leads[0]["wa_username"] == "lakshmi_23"
    # The reply goes to the WhatsApp ID (meta_cloud sends it as `recipient`).
    assert tasks.add_task.call_args.kwargs["phone"] == LAKSHMI_ID
    assert tasks.add_task.call_args.kwargs["lead_id"] == leads[0]["id"]


@pytest.mark.asyncio
async def test_message_with_no_phone_lands_on_the_known_lead_and_replies_to_its_phone():
    db = _db()
    lead_id = _lead(db, phone="+919876543210", wa_user_id=LAKSHMI_ID)
    tasks = await _post(db, _text_from_username_user())
    assert len(db.rows("leads")) == 1
    assert tasks.add_task.call_args.kwargs["lead_id"] == lead_id
    assert tasks.add_task.call_args.kwargs["phone"] == "+919876543210"


@pytest.mark.asyncio
async def test_a_phone_lead_gets_its_whatsapp_id_saved():
    db = _db()
    lead_id = _lead(db, phone="+919876543210")
    await _post(db, _text_from_username_user(with_phone=True))
    assert _row(db, lead_id)["wa_user_id"] == LAKSHMI_ID


@pytest.mark.asyncio
async def test_a_message_with_neither_phone_nor_id_is_still_skipped():
    db = _db()
    tasks = await _post(db, _payload({"messages": [{"id": "wamid.2", "type": "text", "text": {"body": "hi"}}]}))
    assert db.rows("leads") == [] and not tasks.add_task.called


@pytest.mark.asyncio
async def test_whatsapp_id_change_moves_the_lead_to_the_new_id():
    db = _db()
    lead_id = _lead(db, wa_user_id=LAKSHMI_ID)
    await _post(db, _payload({"messages": [{
        "id": "wamid.3", "type": "system",
        "system": {"type": "user_changed_user_id", "user_id": "IN.999", "previous_user_id": LAKSHMI_ID},
    }]}))
    assert _row(db, lead_id)["wa_user_id"] == "IN.999"
    assert len(db.rows("leads")) == 1


@pytest.mark.asyncio
async def test_share_my_number_reply_fills_the_phone_and_shows_in_the_chat():
    db = _db()
    lead_id = _lead(db, wa_user_id=LAKSHMI_ID, wa_username="lakshmi_23")
    _asked(db, lead_id)
    await _post(db, _payload({
        "contacts": [{"profile": {"name": "Lakshmi", "username": "lakshmi_23"}, "user_id": LAKSHMI_ID}],
        "messages": [{"id": "wamid.4", "type": "contacts", "from_user_id": LAKSHMI_ID, "contacts": [{
            "origin": "contact_request", "phones": [{"phone": "+91 98765 43210", "wa_id": "919876543210"}]}]}],
    }))
    assert _row(db, lead_id)["phone"] == "+919876543210"
    shared = [m for m in db.rows("messages") if m["lead_id"] == lead_id and m["direction"] == "inbound"]
    assert len(shared) == 1 and "+919876543210" in shared[0]["content"]


@pytest.mark.asyncio
async def test_a_forwarded_contact_card_never_becomes_the_leads_phone():
    db = _db()
    lead_id = _lead(db, wa_user_id=LAKSHMI_ID)
    await _post(db, _payload({
        "messages": [{"id": "wamid.5", "type": "contacts", "from_user_id": LAKSHMI_ID, "contacts": [{
            "origin": "other", "phones": [{"wa_id": "919000000009"}]}]}],
    }))
    assert _row(db, lead_id)["phone"] is None and db.rows("messages") == []


@pytest.mark.asyncio
async def test_delivered_status_saves_the_whatsapp_id_on_the_lead():
    db = _db()
    lead_id = _lead(db, phone="+919876543210")
    db.add("messages", lead_id=lead_id, tenant_id=T, meta_message_id="wamid.out.1", direction="outbound")
    await _post(db, _payload({"statuses": [{
        "id": "wamid.out.1", "status": "delivered", "recipient_id": "919876543210",
        "recipient_user_id": LAKSHMI_ID,
    }]}))
    assert _row(db, lead_id)["wa_user_id"] == LAKSHMI_ID


@pytest.mark.asyncio
async def test_opt_out_works_for_a_lead_with_no_phone():
    db = _db()
    lead_id = _lead(db, wa_user_id=LAKSHMI_ID)
    payload = _text_from_username_user()
    payload["entry"][0]["changes"][0]["value"]["messages"][0]["text"]["body"] = "STOP"
    with patch("app.routes.webhook._handle_opt_out", new=AsyncMock(return_value=True)) as opt_out:
        await _post(db, payload)
    assert opt_out.await_count == 1
    assert opt_out.await_args.kwargs["lead_id"] == lead_id
    assert opt_out.await_args.args[0] == LAKSHMI_ID


def _share_reply() -> dict:
    return _payload({
        "contacts": [{"profile": {"name": "Lakshmi"}, "user_id": LAKSHMI_ID}],
        "messages": [{"id": "wamid.9", "type": "contacts", "from_user_id": LAKSHMI_ID, "contacts": [{
            "origin": "contact_request", "phones": [{"phone": "+91 98765 43210", "wa_id": "919876543210"}]}]}],
    })


@pytest.mark.asyncio
async def test_a_share_my_number_reply_nobody_asked_for_is_ignored():
    """Only the reply to the team's Ask for number sets a phone: a crafted "contact_request" card on its own
    could otherwise put someone else's number on this lead (and join it into that person's lead)."""
    db = _db()
    lead_id = _lead(db, wa_user_id=LAKSHMI_ID)
    await _post(db, _share_reply())
    assert _row(db, lead_id)["phone"] is None


@pytest.mark.asyncio
async def test_a_share_my_number_reply_to_an_old_ask_still_counts():
    """Any Ask for number counts, however long ago (Prem, 2026-12-10)."""
    db = _db()
    lead_id = _lead(db, wa_user_id=LAKSHMI_ID)
    _asked(db, lead_id, days_ago=200)
    await _post(db, _share_reply())
    assert _row(db, lead_id)["phone"] == "+919876543210"


@pytest.mark.asyncio
async def test_two_quick_first_messages_from_a_new_user_both_land_on_one_lead():
    """Two webhooks for a brand-new username user can both miss the lookup; the second lead insert then hits
    the unique WhatsApp ID index. That message must land on the lead the first one made, not be lost."""
    db = _db()
    winner = _lead(db, wa_user_id=LAKSHMI_ID)  # made by the other webhook a moment ago
    real_resolve = webhook.wa_identity.resolve_lead
    calls = {"n": 0}

    def resolve(*args, **kwargs):
        calls["n"] += 1
        return None if calls["n"] == 1 else real_resolve(*args, **kwargs)  # the first lookup ran too early

    real_table = db.table

    def table(name):
        q = real_table(name)
        if name == "leads":
            def insert(_row):
                raise Exception('duplicate key value violates unique constraint "uq_leads_tenant_wa_user_id"')
            q.insert = insert
        return q

    db.table = table
    with patch.object(webhook.wa_identity, "resolve_lead", side_effect=resolve):
        tasks = await _post(db, _text_from_username_user())
    assert tasks.add_task.call_args.kwargs["lead_id"] == winner
    assert any(m["lead_id"] == winner and m["direction"] == "inbound" for m in db.rows("messages"))
