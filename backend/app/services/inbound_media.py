"""A photo, video, PDF or other file a customer sends, on WhatsApp, Instagram or Facebook.

handle() returns the line the reply engine should answer ("[Photo: <what the AI saw>]") when the file
is a question the AI can answer, else None after doing what the file needs:
- sticker: nothing.
- video: the fixed video line, and the chat goes to a person.
- anything the AI won't read (media_reader.decide), or a file it read as "for the team": the fixed
  handover line and a person. The photo-handover setting (trigger I) sends every photo to a person
  unread.
Set rule: several photos / PDFs in a row get one reply, from the newest one, sent once every file of
the set still being read has its note (the reply engine sees all the notes). A text, voice note, video
or sticker after a file does not silence it: the text is answered on its own and the file's answer
follows, tagged to the file (generate_reply quotes a message that is no longer the latest).
The fixed lines go out at most once per lead per 6 hours. Auto-Reply off = nothing is sent and nothing
is read; only the photo-handover setting still raises a handover.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from app.services import media_reader
from app.services.social_media_messages import ID_FIELD as SOCIAL_ID_FIELD
from app.services.assignment import get_inbox_config, should_escalate_to_inbox
from app.services.automation_guards import ai_replies_allowed_for_lead
from app.services.handover_triggers import REASONS, first_owner
from app.services.intake import note_lead_message

logger = logging.getLogger(__name__)

LINE_DEDUPE_HOURS = 6
ID_FIELD = {"whatsapp": "meta_message_id", **SOCIAL_ID_FIELD}
_LABEL = {"image": "Photo", "document": "PDF"}
# Files being read right now, per lead (one process: render.yaml runs a single uvicorn). The file that
# answers for a set waits up to READ_WAIT_SECONDS for the others, so its reply knows what they show.
_reading: dict[str, int] = {}
READ_WAIT_SECONDS = 30
_WAIT_STEP_SECONDS = 0.5


def file_handover_allowed(cfg: dict, channel: str) -> bool:
    """A file for the team always reaches a person when the handover inbox is on for the channel:
    no trigger tick needed (the owner asked for every such file to reach someone)."""
    return bool(cfg.get("enabled")) and channel in (cfg.get("channels") or [])


async def handle(db, *, tenant_id: str, lead_id: str, channel: str, message_id: str, media_type: str,
                 mime: str | None, data: bytes | None, caption: str,
                 send_text: Callable[[str], Awaitable[str | None]]) -> str | None:
    note_lead_message(db, tenant_id, lead_id)
    cfg = get_inbox_config(tenant_id)
    photo_on = should_escalate_to_inbox(cfg, "I", channel)
    if not ai_replies_allowed_for_lead(db, tenant_id, channel, lead_id):
        if media_type == "image" and photo_on:
            _hand_over(db, tenant_id, lead_id, cfg, "I")
        return None

    action = media_reader.decide(media_type, mime, data, photo_on)
    if action == "ignore":
        return None
    if action == "video":
        if file_handover_allowed(cfg, channel):
            _hand_over(db, tenant_id, lead_id, cfg, "J")
        await _send_line(db, tenant_id, lead_id, channel, media_reader.VIDEO_TEXT, send_text)
        return None
    if action == "handover":
        if media_type == "image" and photo_on:
            _hand_over(db, tenant_id, lead_id, cfg, "I")
        elif file_handover_allowed(cfg, channel):
            _hand_over(db, tenant_id, lead_id, cfg, "J")
        await _send_line(db, tenant_id, lead_id, channel, media_reader.HANDOVER_TEXT, send_text)
        return None

    _reading[lead_id] = _reading.get(lead_id, 0) + 1
    try:
        seen = await media_reader.read(db, tenant_id, data, mime, caption, _business_name(db, tenant_id))
        row = _row(db, tenant_id, channel, message_id)
        if seen.note and row:
            try:
                db.table("messages").update({"media_note": seen.note}).eq("id", row["id"]) \
                    .eq("tenant_id", tenant_id).execute()
            except Exception:
                logger.warning("Note not saved on message %s", row["id"])
    finally:
        _reading[lead_id] -= 1
        if not _reading[lead_id]:
            del _reading[lead_id]
    if seen.kind == "for_team":
        if file_handover_allowed(cfg, channel):
            _hand_over(db, tenant_id, lead_id, cfg, "J")
        await _send_line(db, tenant_id, lead_id, channel, media_reader.HANDOVER_TEXT, send_text)
        return None
    if row and _newer_file(db, tenant_id, lead_id, row):
        return None  # the newest photo / PDF of the set answers
    await _wait_for_other_reads(lead_id)
    return f"[{_LABEL.get(media_type, 'File')}: {seen.note or 'a file'}]"


def _row(db, tenant_id: str, channel: str, message_id: str) -> dict | None:
    if not message_id:
        return None
    try:
        rows = (db.table("messages").select("id,created_at").eq(ID_FIELD[channel], message_id)
                .eq("tenant_id", tenant_id).limit(1).execute().data) or []
    except Exception:
        return None
    return rows[0] if rows else None


def _newer_file(db, tenant_id: str, lead_id: str, row: dict) -> bool:
    """A later photo / PDF from the customer will answer for this one, as one reply for the set."""
    try:
        newer = (db.table("messages").select("media_type").eq("lead_id", lead_id).eq("tenant_id", tenant_id)
                 .eq("direction", "inbound").gt("created_at", row["created_at"]).limit(20).execute()).data or []
    except Exception:
        return False
    return any(r.get("media_type") in _LABEL for r in newer)


async def _wait_for_other_reads(lead_id: str) -> None:
    waited = 0.0
    while _reading.get(lead_id) and waited < READ_WAIT_SECONDS:
        await asyncio.sleep(_WAIT_STEP_SECONDS)
        waited += _WAIT_STEP_SECONDS


def _business_name(db, tenant_id: str) -> str:
    try:
        rows = db.table("tenants").select("name").eq("id", tenant_id).limit(1).execute().data or []
        return (rows[0].get("name") if rows else "") or "the business"
    except Exception:
        return "the business"


def _hand_over(db, tenant_id: str, lead_id: str, cfg: dict, trigger: str) -> None:
    """The chat goes to its own teammate, else the named person (Replies & handover). Never raises."""
    try:
        from app.services.ai_reply import _trigger_chat_escalation
        lead = (db.table("leads").select("assigned_to").eq("id", lead_id).eq("tenant_id", tenant_id)
                .limit(1).execute().data) or [{}]
        _trigger_chat_escalation(lead_id=lead_id, reason=REASONS[trigger], tenant_id=tenant_id,
                                 assigned_to=first_owner(cfg, lead[0].get("assigned_to")),
                                 db=db)
    except Exception:
        logger.exception("File handover failed for lead %s", lead_id)


async def _send_line(db, tenant_id: str, lead_id: str, channel: str, text: str,
                     send_text: Callable[[str], Awaitable[str | None]]) -> None:
    """A fixed line, at most once per lead per 6 hours (a burst of files gets one). Never raises."""
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=LINE_DEDUPE_HOURS)).isoformat()
        if (db.table("messages").select("id").eq("lead_id", lead_id).eq("tenant_id", tenant_id)
                .eq("direction", "outbound").eq("content", text).gte("created_at", cutoff).limit(1).execute()).data:
            return
        mid = await send_text(text)
        db.table("messages").insert({
            "lead_id": lead_id, "tenant_id": tenant_id, "direction": "outbound", "channel": channel,
            "content": text, "is_ai_generated": False, "reply_source": "automation", ID_FIELD[channel]: mid,
        }).execute()
    except Exception:
        logger.exception("Fixed file line not sent to lead %s", lead_id)
