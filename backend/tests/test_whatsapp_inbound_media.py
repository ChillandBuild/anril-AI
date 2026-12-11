"""WhatsApp files go through services/inbound_media.py, captioned or not, and only a file the AI read
as a question reaches the reply engine (routes/webhook.py::_process_inbound_message_background)."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.routes import webhook


async def _inbound(msg_type, body, handle, reply, supplier=None, kept=(b"\xff\xd8", "image/jpeg")):
    with patch("app.db.supabase.get_supabase", return_value=MagicMock()), \
         patch.object(webhook, "_keep_whatsapp_media", new=AsyncMock(return_value=kept)), \
         patch("app.services.conversation_state.get_or_create_state", return_value={"message_count": 0}), \
         patch("app.services.purchases.supplier_by_phone", return_value=supplier), \
         patch("app.services.purchases.note_supplier_message") as noted, \
         patch("app.services.inbound_media.handle", handle), \
         patch("app.services.automation_guards.ai_replies_allowed_for_lead", return_value=False), \
         patch("app.services.ai_reply.record_tamil_lock_request"), \
         patch("app.services.context_builder.build_scorer_context", return_value=""), \
         patch("app.services.reply_debounce.wait_for_quiet", AsyncMock(return_value=True)), \
         patch("app.services.ai_reply.generate_reply", reply):
        await webhook._process_inbound_message_background(
            lead_id="lead-1", tenant_id="t1", phone="+919999999999", body=body, msg_type=msg_type,
            meta_phone_number_id="pn-1", meta_message_id="wamid.1", meta_media_id="MEDIA1",
        )
    return noted


@pytest.mark.asyncio
async def test_wa_captioned_photo_is_read_not_sent_as_text():
    handle, reply = AsyncMock(return_value="[Photo: A blue kurti]"), AsyncMock()
    await _inbound("image", "do you have it in red?", handle, reply)
    kw = handle.await_args.kwargs
    assert (kw["channel"], kw["message_id"], kw["media_type"], kw["data"], kw["mime"], kw["caption"]) == \
        ("whatsapp", "wamid.1", "image", b"\xff\xd8", "image/jpeg", "do you have it in red?")
    assert reply.await_args.kwargs["message"] == "do you have it in red?\n[Photo: A blue kurti]"
    assert reply.await_args.kwargs["inbound_media_type"] == "image"


@pytest.mark.asyncio
async def test_wa_video_gets_no_ai_reply():
    handle, reply = AsyncMock(return_value=None), AsyncMock()  # the video line is inbound_media's
    await _inbound("video", "", handle, reply, kept=(b"v", "video/mp4"))
    assert handle.await_args.kwargs["media_type"] == "video"
    reply.assert_not_awaited()


@pytest.mark.asyncio
async def test_wa_file_not_kept_still_handled_without_bytes():
    handle, reply = AsyncMock(return_value=None), AsyncMock()
    await _inbound("document", "", handle, reply, kept=None)
    assert (handle.await_args.kwargs["data"], handle.await_args.kwargs["mime"]) == (None, None)


@pytest.mark.asyncio
async def test_wa_supplier_photo_is_never_read():
    handle, reply = AsyncMock(), AsyncMock()
    noted = await _inbound("image", "", handle, reply, supplier={"id": "s1"})
    handle.assert_not_awaited()
    reply.assert_not_awaited()
    noted.assert_called_once()
