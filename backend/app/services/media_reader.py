"""What the AI does with a file a customer sends (design 2026-12-03, Part 2).

decide() picks without spending anything: a sticker gets nothing, a video gets the fixed video line,
and anything the AI won't read (photo-handover setting on, file not kept, over 10 MB, Word / Excel /
other types, a PDF over 3 pages or with no countable pages) goes to the team with the fixed line.
read() is the one paid step: the reply model looks at a photo or short PDF and answers in JSON with a
short note of what it saw and whether it is a question it can answer or something for the team (ID
proof, a filled form, a payment screenshot, papers for management). Anything unclear = for the team.
"""
import json
import logging
import re
from dataclasses import dataclass
from typing import Literal

from app.services.catalog_files import pdf_pages
from app.services.entitlements import meter

logger = logging.getLogger(__name__)

MAX_READ_PAGES = 3
MAX_READ_BYTES = 10 * 1024 * 1024
READABLE_MIME = ("image/jpeg", "image/png", "image/webp", "application/pdf")
NOTE_CHARS = 200

HANDOVER_TEXT = ("Got it — the team will go through this and reply here.\n"
                 "நன்றி — எங்கள் குழு இதைப் பார்த்து இங்கே பதிலளிக்கும்.")
VIDEO_TEXT = ("We can't watch videos on this chat — please share it as a photo or type your message.\n"
              "இந்த சாட்டில் வீடியோக்களை பார்க்க முடியாது — தயவுசெய்து படமாக அனுப்பவும் அல்லது உங்கள் "
              "செய்தியை தட்டச்சு செய்யவும்.")

Action = Literal["read", "handover", "video", "ignore"]


@dataclass(frozen=True)
class MediaRead:
    note: str
    kind: Literal["question", "for_team"]


_FOR_TEAM = MediaRead(note="", kind="for_team")


def _mime(mime: str | None) -> str:
    return (mime or "").split(";")[0].strip().lower()


def decide(media_type: str, mime: str | None, data: bytes | None, photo_handover_on: bool) -> Action:
    if media_type == "sticker":
        return "ignore"
    if media_type == "video":
        return "video"
    if media_type == "image" and photo_handover_on:
        return "handover"
    if not data or len(data) > MAX_READ_BYTES or _mime(mime) not in READABLE_MIME:
        return "handover"
    if _mime(mime) == "application/pdf":
        pages = pdf_pages(data)
        if not pages or pages > MAX_READ_PAGES:
            return "handover"
    return "read"


def _model(tenant_id: str) -> str:
    from app.services.ai_reply import _provider_and_native_model, _resolve_reply_model
    return _provider_and_native_model(_resolve_reply_model(tenant_id))[1]


def _instruction(caption: str, business: str) -> str:
    said = f'With it they wrote: "{caption.strip()[:500]}".' if caption.strip() else "They wrote nothing with it."
    return (
        f"A customer of {business} sent this file in a chat. {said}\n"
        "Decide what it is:\n"
        '- "question": something the chat assistant can answer by looking at it, e.g. a screenshot of an '
        'error, a product photo asking "is this the right size?" or "do you have this?".\n'
        '- "for_team": something a person at the business must handle, e.g. ID proof, a filled form, a '
        "payment screenshot or receipt, certificates or papers for the management, or anything you are "
        "unsure about.\n"
        f"Answer with JSON only: {{\"note\": \"what the file shows, in at most {NOTE_CHARS} characters, plain "
        "words, no ID or account numbers\", \"kind\": \"question\" or \"for_team\"}"
    )


async def read(db, tenant_id: str, data: bytes, mime: str, caption: str, business: str) -> MediaRead:
    """Never raises: any failure, prose, bad JSON or an unknown kind is for the team."""
    from app.services import gemini_client
    try:
        answer = await gemini_client.gemini_read_file(
            data, _mime(mime), _instruction(caption or "", business or "the business"),
            model=_model(tenant_id), tenant_id=tenant_id, purpose="read_chat_media", max_tokens=400,
        )
    except Exception as e:
        logger.warning("Chat file not read for tenant %s: %s", tenant_id, type(e).__name__)
        return _FOR_TEAM
    meter(db, tenant_id, "ai_read_media")
    match = re.search(r"\{.*\}", answer or "", re.S)
    try:
        parsed = json.loads(match.group(0)) if match else {}
    except ValueError:
        parsed = {}
    kind = parsed.get("kind") if isinstance(parsed, dict) else None
    if kind not in ("question", "for_team"):
        return _FOR_TEAM
    return MediaRead(note=" ".join(str(parsed.get("note") or "").split())[:NOTE_CHARS], kind=kind)
