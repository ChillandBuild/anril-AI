"""Instagram and Facebook chats: files the customer sends, and messages the business sends from the
Instagram app or the Facebook Page inbox ("echoes"). Used by routes/instagram.py and routes/facebook.py.

Attachment links from Meta are short-lived CDN URLs, so each file is downloaded on arrival into
chat-media (services/media_store.py) and the row points at it as "store:<key>".
"""
import asyncio
import logging

from app.services import media_store

logger = logging.getLogger(__name__)

ID_FIELD = {"instagram": "meta_message_id", "facebook": "fb_message_id"}
USER_FIELD = {"instagram": "ig_user_id", "facebook": "fb_user_id"}
# Meta sends the echo of Anril's own sends too, sometimes before Anril has saved its row: wait this
# long, then skip the echo when the message id is already in the chat.
ECHO_SETTLE_SECONDS = 5
_TYPES = {"image": "image", "video": "video", "audio": "audio", "file": "document"}


def parse_attachments(message: dict) -> list[dict]:
    """The files in a Meta message: [{"media_type", "url", "filename"}]. Shares, reels, story
    mentions, templates, locations and other link-only cards are left out (nothing to keep)."""
    out = []
    for att in message.get("attachments") or []:
        kind = _TYPES.get(str(att.get("type") or ""))
        payload = att.get("payload") or {}
        url = str(payload.get("url") or "")
        if not kind or not url:
            continue
        if kind == "image" and (payload.get("sticker_id") or message.get("sticker_id")):
            kind = "sticker"
        name = str(payload.get("name") or payload.get("title") or "").strip()[:255] if kind == "document" else ""
        out.append({"media_type": kind, "url": url, "filename": name})
    return out


def message_rows(*, tenant_id: str, lead_id: str, channel: str, mid: str, text: str,
                 attachments: list[dict], direction: str, via_ad_referral: bool = False) -> list[dict]:
    """The chat rows for one message: one per file (the n-th file's id is "<mid>#<n>", the text on the
    first), or a single text row. via_ad_referral goes on the message, not just the lead: the lead's
    ad link is deliberately left alone on repeat contacts, and /analytics/overview reads this column
    to count returning leads an ad brought back."""
    base = {"lead_id": lead_id, "tenant_id": tenant_id, "channel": channel, "direction": direction,
            "is_ai_generated": False, "via_ad_referral": via_ad_referral}
    if not attachments:
        return [{**base, "content": text, ID_FIELD[channel]: mid}]
    rows = []
    for n, att in enumerate(attachments):
        row = {
            **base,
            ID_FIELD[channel]: mid if n == 0 else f"{mid}#{n}",
            "content": (text if n == 0 else "") or f"[{att['media_type']}]",
            "media_url": f"store:{media_store.store_key(mid, n)}",
            "media_type": att["media_type"],
        }
        if att.get("filename"):
            row["media_filename"] = att["filename"]
        rows.append(row)
    return rows


async def keep_rows(db, tenant_id: str, channel: str, rows: list[dict],
                    attachments: list[dict]) -> list[tuple[dict, bytes | None, str]]:
    """Download every file now, all at once (Meta's links expire), and note its type and size on its row."""
    async def keep(row: dict, att: dict) -> tuple[dict, bytes | None, str]:
        key = row["media_url"].split(":", 1)[1]
        got = await media_store.keep_from_url(db, tenant_id, att["url"], key, att["media_type"])
        if not got:
            return row, None, ""
        data, mime = got
        try:
            db.table("messages").update({"media_mime_type": mime, "media_size_bytes": len(data)}) \
                .eq(ID_FIELD[channel], row[ID_FIELD[channel]]).eq("tenant_id", tenant_id).execute()
        except Exception:
            logger.warning("File details not noted on a %s message", channel)
        return row, data, mime

    return list(await asyncio.gather(*(keep(row, att) for row, att in zip(rows, attachments))))


async def record_echo(db, tenant_id: str, channel: str, recipient_id: str, message: dict) -> None:
    """A message the business sent from the Instagram app / Facebook inbox: save it as outbound.
    Never replies and never counts as the customer writing."""
    mid = str(message.get("mid") or "")
    if not mid or not recipient_id:
        return
    await asyncio.sleep(ECHO_SETTLE_SECONDS)
    try:
        field = ID_FIELD[channel]
        if (db.table("messages").select("id").eq(field, mid).eq("tenant_id", tenant_id).limit(1).execute()).data:
            return  # Anril sent it
        lead = (db.table("leads").select("id").eq(USER_FIELD[channel], recipient_id).eq("tenant_id", tenant_id)
                .limit(1).execute()).data
        if not lead:
            logger.info("%s echo for a person with no lead on tenant %s, dropped", channel, tenant_id)
            return
        text = str(message.get("text") or "").strip()
        attachments = parse_attachments(message)
        if not text and not attachments:
            return
        rows = message_rows(tenant_id=tenant_id, lead_id=lead[0]["id"], channel=channel, mid=mid, text=text,
                            attachments=attachments, direction="outbound")
        db.table("messages").insert(rows).execute()
        if attachments:
            await keep_rows(db, tenant_id, channel, rows, attachments)
        logger.info("%s echo recorded for lead %s", channel, lead[0]["id"])
    except Exception:
        logger.exception("%s echo not recorded for tenant %s", channel, tenant_id)


async def handle_inbound_attachments(db, tenant_id: str, channel: str, lead_id: str, sender_id: str,
                                     rows: list[dict], attachments: list[dict], text: str = "") -> None:
    """Keep the customer's files, then answer as on WhatsApp: a voice note is turned into text and
    answered; a photo / PDF / video goes through services/inbound_media.py. The files of one message
    get one reply: its text plus a "[Photo: ...]" line for each file the AI read as a question."""
    try:
        kept = await keep_rows(db, tenant_id, channel, rows, attachments)
    except Exception:
        logger.exception("%s files not kept for lead %s", channel, lead_id)
        return
    from app.services import ai_reply, inbound_media
    from app.services.context_builder import build_scorer_context

    async def reply(message: str) -> None:
        # The message id lets the reply be tagged to it when the customer has written since.
        await ai_reply.generate_reply(lead_id=lead_id, message=message, channel=channel,
                                      context_block=build_scorer_context(lead_id, db),
                                      meta_message_id=rows[0][ID_FIELD[channel]],
                                      **{USER_FIELD[channel]: sender_id})

    async def send_text(line: str) -> str | None:
        return await getattr(ai_reply, f"send_{channel}")(sender_id, line, tenant_id=tenant_id)

    lines = []
    for row, data, mime in kept:
        if row["media_type"] == "audio":
            transcript = await _transcribe(db, tenant_id, channel, lead_id, row, data, mime)
            if transcript:
                await reply(transcript)
            continue
        line = await inbound_media.handle(
            db, tenant_id=tenant_id, lead_id=lead_id, channel=channel, message_id=row[ID_FIELD[channel]],
            media_type=row["media_type"], mime=mime or None, data=data, caption=text, send_text=send_text,
        )
        if line:
            lines.append(line)
    # A sticker gets nothing of its own, but the words sent with it still get their answer.
    if lines or (text and all(r["media_type"] == "sticker" for r in rows)):
        await reply("\n".join(([text] if text else []) + lines))


async def _transcribe(db, tenant_id: str, channel: str, lead_id: str, row: dict, data: bytes | None,
                      mime: str) -> str:
    """A voice note's words, saved as the message content. "" when it couldn't be heard."""
    if not data:
        return ""
    try:
        from app.services.entitlements import meter
        from app.services.gemini_client import gemini_speech_to_text
        transcript = (await gemini_speech_to_text(audio_bytes=data, mime_type=mime or "audio/mp4",
                                                  tenant_id=tenant_id) or "").strip()
        meter(db, tenant_id, "ai_speech_to_text")
    except Exception:
        logger.exception("%s voice note not transcribed for lead %s", channel, lead_id)
        return ""
    if transcript:
        field = ID_FIELD[channel]
        db.table("messages").update({"content": transcript}).eq(field, row[field]).eq("tenant_id", tenant_id).execute()
    return transcript
