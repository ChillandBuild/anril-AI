"""Messages to the team, from the business's own primary number. Nothing here reaches a customer.

A plain message is allowed for 24 hours after the owner last wrote or tapped, and the first 1,000 a month
per number are free. Outside that only an approved template goes, and every template is charged: that is why
alerts.py sends one template and then shows the rest for free."""
import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta

from app.owner_wa import links
from app.services import meta_cloud

logger = logging.getLogger(__name__)

MESSAGES = "owner_wa_messages"
WINDOW = timedelta(hours=23, minutes=50)   # ten minutes short of Meta's 24 hours
SAVED_CHARS = 600
BODY_MAX, TEXT_MAX, TITLE_MAX, ROW_TITLE_MAX, ROW_TEXT_MAX = 1024, 4096, 20, 24, 72


@dataclass
class Say:
    """One message to the owner. buttons: up to 3 (id, title). rows: up to 10 (id, title, small text)."""
    text: str
    buttons: list[tuple[str, str]] = field(default_factory=list)
    rows: list[tuple[str, str, str]] = field(default_factory=list)
    rows_button: str = "Choose"
    kind: str = "reply"         # "card": asks for a Yes. "chat": holds a customer's own words, so the AI never reads it


def cut(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def window_open(db, link: dict) -> bool:
    """Meta's free 24 hours are per business number: a primary that changed since they last wrote has none."""
    last = links.parse(link.get("last_inbound_at")) if link.get("last_inbound_at") else None
    if not last or links.now_utc() - last >= WINDOW:
        return False
    number = links.live_number(db, link["tenant_id"])
    return number is not None and link.get("last_number_id") == number


def _meta_id(resp) -> str | None:
    return (((resp or {}).get("messages") or [{}])[0] or {}).get("id")


def log_out(db, link_id: str | None, wa_id: str, kind: str, body: str, meta_id: str | None) -> None:
    try:
        db.table(MESSAGES).insert({"meta_message_id": meta_id, "wa_id": wa_id, "link_id": link_id,
                                   "direction": "out", "kind": kind, "body": body[:SAVED_CHARS]}).execute()
    except Exception as e:  # the message has gone: a missing log line must not send it again
        logger.warning("owner_wa: sent message not saved: %s", type(e).__name__)


async def say(db, wa_id: str, what: Say, *, tenant_id: str, number_id: str | None = None, link_id: str | None = None,
              kind: str = "") -> bool:
    """Send one message to the team member, from number_id (the number they wrote to) or else the business's primary.
    Returns False (and logs) when WhatsApp refused it."""
    if not number_id:
        number = await asyncio.to_thread(links.primary_number, db, tenant_id)
        if not number:
            logger.warning("owner_wa: tenant %s has no primary WhatsApp number to write from", tenant_id)
            return False
        number_id = number["id"]
    to = {"phone_number_id": number_id, "tenant_id": tenant_id}
    phone, text = f"+{wa_id}", what.text[:TEXT_MAX]
    try:
        short = text
        if (what.buttons or what.rows) and len(text) > BODY_MAX:
            # Never cut what the owner is about to say yes to: all of it first, then the buttons.
            await meta_cloud.send_text_message(phone, text, **to)
            short = "Please choose:"
        if what.rows:
            resp = await meta_cloud.send_list_message(
                phone, short, what.rows_button,
                [{"rows": [{"id": i, "title": cut(t, ROW_TITLE_MAX), **({"description": cut(d, ROW_TEXT_MAX)} if d else {})}
                           for i, t, d in what.rows[:10]]}], **to)
        elif what.buttons:
            resp = await meta_cloud.send_interactive_buttons(
                phone, short, [{"id": i, "title": t[:TITLE_MAX]} for i, t in what.buttons[:3]], **to)
        else:
            resp = await meta_cloud.send_text_message(phone, text, **to)
    except Exception as e:
        logger.error("owner_wa: message to the owner failed: %s %s", type(e).__name__, str(getattr(e, "detail", e))[:200])
        return False
    await asyncio.to_thread(log_out, db, link_id, wa_id, kind or what.kind, text, _meta_id(resp))
    return True
