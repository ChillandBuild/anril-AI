"""Our own copy of customers' WhatsApp voice notes (migration 353, private bucket chat-media).

WhatsApp keeps received media only about a week, and a chat message stores just "meta:<media id>".
The webhook already downloads every voice note to transcribe it, so it saves those bytes here; Play
reads this copy first. Path: voice/<tenant_id>/<media id>, so a business can only ever reach its own.
Both calls are best effort: a storage problem never stops a reply or a transcript.
"""
import logging
import re

logger = logging.getLogger(__name__)

BUCKET = "chat-media"
_MEDIA_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _path(tenant_id: str, media_id: str) -> str | None:
    if not tenant_id or not _MEDIA_ID.match(media_id or "") or not _MEDIA_ID.match(str(tenant_id)):
        return None
    return f"voice/{tenant_id}/{media_id}"


def save(db, tenant_id: str, media_id: str, data: bytes, mime_type: str | None) -> bool:
    """Keep a copy of a voice note. False (and a log line) when it couldn't be kept."""
    path = _path(tenant_id, media_id)
    if not path or not data:
        return False
    content_type = (mime_type or "audio/ogg").split(";")[0].strip() or "audio/ogg"
    try:
        db.storage.from_(BUCKET).upload(path, data, {"content-type": content_type, "upsert": "true"})
        return True
    except Exception as e:
        logger.warning("Voice note copy not saved tenant=%s media=%s: %s", tenant_id, media_id, type(e).__name__)
        return False


def load(db, tenant_id: str, media_id: str) -> bytes | None:
    """The kept copy, or None when there is none (older notes, or a save that failed)."""
    path = _path(tenant_id, media_id)
    if not path:
        return None
    try:
        data = db.storage.from_(BUCKET).download(path)
        return bytes(data) if isinstance(data, (bytes, bytearray)) and data else None
    except Exception:
        return None
