"""WhatsApp files are kept on arrival, with the document's real name (WhatsApp deletes them in ~a week)."""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import BackgroundTasks, Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import webhook
from app.services import media_store
from tests.fake_supabase import FakeStorage, FakeSupabase
from tests.test_whatsapp_audio_webhook import _route_db

T = "tenant-1"


def _payload(msg_type, media):
    return {"entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": "phone-number-1"},
        "messages": [{"id": "wamid.doc.1", "from": "919999999999", "type": msg_type, msg_type: media}],
    }}]}]}


@pytest.mark.asyncio
async def test_document_name_is_saved():
    captured: list[dict] = []
    request = MagicMock(spec=Request)
    request.body = AsyncMock(return_value=json.dumps(_payload(
        "document", {"id": "DOC1", "mime_type": "application/pdf", "filename": "Admission form.pdf"})).encode())
    request.headers = {"x-hub-signature-256": "sha256=test"}
    with patch("app.routes.webhook.get_supabase", return_value=_route_db(captured)), \
         patch("app.routes.webhook.verify_meta_signature", return_value=True):
        await webhook.whatsapp_webhook(request, MagicMock(spec=BackgroundTasks))

    rows = [r for r in captured if r.get("media_url")]
    assert rows and rows[0]["media_url"] == "meta:DOC1"
    assert rows[0]["media_filename"] == "Admission form.pdf"
    assert rows[0]["content"] == "[document]"


def test_photo_copy_is_kept_and_size_noted():
    db = FakeSupabase()
    db.storage = FakeStorage()
    db.add("messages", id="m1", tenant_id=T, meta_message_id="wamid.p.1", media_size_bytes=None)
    with patch("app.services.meta_cloud.download_media_from_meta",
               new=AsyncMock(return_value=(b"\xff\xd8photo", "image/jpeg", "u"))):
        kept = asyncio.run(webhook._keep_whatsapp_media(db, T, "P1", "image", "wamid.p.1"))

    assert kept == (b"\xff\xd8photo", "image/jpeg")
    assert db.storage.files[(media_store.BUCKET, f"media/{T}/P1")] == b"\xff\xd8photo"
    assert db.tables["messages"][0]["media_size_bytes"] == 7


def test_failed_copy_still_leaves_the_message():
    db = FakeSupabase()
    db.storage = FakeStorage()
    db.add("messages", id="m1", tenant_id=T, meta_message_id="wamid.p.1", media_size_bytes=None)
    with patch("app.services.meta_cloud.download_media_from_meta", new=AsyncMock(side_effect=RuntimeError("down"))):
        assert asyncio.run(webhook._keep_whatsapp_media(db, T, "P1", "image", "wamid.p.1")) is None
    assert db.tables["messages"][0]["media_size_bytes"] is None
    assert db.storage.files == {}
