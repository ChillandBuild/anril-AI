"""v9.2 #19 — the AI's one booking ability: send the business's booking link, or (WhatsApp only, when the
owner turned on "Book inside the WhatsApp chat") start the tap list with the start_booking tool.

The AI still cannot see a diary (deal_engine.py: "You cannot see a diary or slots, so never claim a
time is free or held"). When the business has Bookings set up — the booking link is on and at least
one service is active — the prompt gets one extra block with the link, so the AI can send it to
anyone who wants to book. The link itself only ever shows free times.

Cached per tenant for 60 s. Never raises: any problem means no block.
"""
from __future__ import annotations

import logging
import os
import time

logger = logging.getLogger(__name__)

_TTL = 60.0
_cache: dict[str, tuple[float, dict]] = {}   # tenant -> (when, {"link", "chat", "names"})
TOOL_START = "start_booking"
START_WORDS = "Sure, let's do that here."      # only when the model starts the list without any words of its own


def booking_link_url(token: str) -> str:
    base = (os.environ.get("FRONTEND_URL") or "https://www.anrilaitech.com").rstrip("/")
    return f"{base}/book/{token}"


def _read(db, tenant_id: str) -> dict:
    """{"link": the booking link or "", "chat": the chat switch, "names": what can be booked}; {} = no bookings."""
    # "*": naming chat_on would fail while migration 415 is not applied, and take the link away with it.
    rows = db.table("booking_settings").select("*").eq("tenant_id", tenant_id).limit(1).execute().data or []
    row = rows[0] if rows else {}
    link = booking_link_url(row["link_token"]) if row.get("link_on") and row.get("link_token") else ""
    chat = row.get("chat_on") is True
    if not link and not chat:
        return {}
    services = (
        db.table("booking_services").select("name").eq("tenant_id", tenant_id).eq("active", True)
        .order("sort").limit(8).execute()
    ).data or []
    if not services:
        return {}
    return {"link": link, "chat": chat, "names": ", ".join(s["name"] for s in services if s.get("name"))}


def _facts(db, tenant_id: str) -> dict:
    now = time.monotonic()
    hit = _cache.get(tenant_id)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    try:
        facts = _read(db, tenant_id)
    except Exception as e:  # e.g. migration 317 not applied yet
        logger.info("booking prompt block skipped for tenant %s: %s", tenant_id, type(e).__name__)
        facts = {}
    _cache[tenant_id] = (now, facts)
    return facts


def chat_on(db, tenant_id: str) -> bool:
    """The owner turned on booking inside the WhatsApp chat and there is something to book. Never raises."""
    return bool(_facts(db, tenant_id).get("chat"))


def tool() -> dict:
    """The tool that starts the tap list. "message" carries the reply, so starting it costs no second model call."""
    return {"type": "function", "function": {
        "name": TOOL_START,
        "description": (
            "Start booking in this chat: right after your message the customer gets a list to tap (service, day, "
            "free time). Also moves or cancels a booking they already have. Call it when they want to book, visit, "
            "fix, move or cancel a time; not again while they are already tapping the list."
        ),
        "parameters": {"type": "object", "properties": {
            "message": {"type": "string", "description": "Your whole short message, in the customer's language. "
                                                         "Never name a free time."},
            "what": {"type": "string", "enum": ["book", "move", "cancel"]},
            "service": {"type": "string", "description": "For book: the exact service name, only if they said which."},
        }, "required": ["message", "what"]},
    }}


def prompt_block(db, tenant_id: str, *, chat: bool = False) -> str:
    """chat=True only where the start_booking tool is offered with it (a WhatsApp reply)."""
    facts = _facts(db, tenant_id)
    if chat and facts.get("chat"):
        return (
            f"\n\nBOOKINGS: customers book, move and cancel a time in this chat (bookable: {facts['names']}). When "
            f"someone wants to book, visit, or fix, move or cancel a time, call {TOOL_START}: they tap a service, a day "
            "and a free time. Use it in place of any booking link. "
            "You cannot see free times: never say a time is free, held or booked; the list shows only free times "
            "and confirms the booking."
        )
    if not facts.get("link"):
        return ""
    return (
        "\n\nBOOKINGS: customers can book a time themselves at this link: "
        f"{facts['link']} (bookable: {facts['names']}). "
        "When someone wants to book, visit, or fix a time, send them this link in your reply. "
        "You cannot see free times: never say a time is free, held or booked; the link shows only free times "
        "and confirms the booking on WhatsApp."
    )


def clear_cache(tenant_id: str | None = None) -> None:
    if tenant_id is None:
        _cache.clear()
    else:
        _cache.pop(tenant_id, None)
