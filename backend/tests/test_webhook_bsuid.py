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
    await _post(db, _payload({
        "contacts": [{"profile": {"name": "Lakshmi", "username": "lakshmi_23"}, "user_id": LAKSHMI_ID}],
        "messages": [{"id": "wamid.4", "type": "contacts", "from_user_id": LAKSHMI_ID, "contacts": [{
            "origin": "contact_request", "phones": [{"phone": "+91 98765 43210", "wa_id": "919876543210"}]}]}],
    }))
    assert _row(db, lead_id)["phone"] == "+919876543210"
    chat = [m for m in db.rows("messages") if m["lead_id"] == lead_id]
    assert len(chat) == 1 and "+919876543210" in chat[0]["content"]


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
