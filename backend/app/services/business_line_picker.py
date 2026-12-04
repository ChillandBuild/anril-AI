"""The "which business?" welcome: tap buttons (2 businesses) or a list (3-10), one per business.

Sent from the number the lead wrote to (an inbound reply must never switch numbers, see
subsystem-notes "Inbound replies are the deliberate exception"). Each option's id is
"svc:<business line id>", which business_lines.route_inbound reads back from the tap.
"""
import logging

from app import config_dynamic
from app.services import business_lines, choices

logger = logging.getLogger(__name__)

DEFAULT_WELCOME = "Welcome! What are you here for?"


def welcome_text(tenant_id: str) -> str:
    return (config_dynamic.get_setting("business_lines_welcome", tenant_id=tenant_id) or "").strip() or DEFAULT_WELCOME


def picker_menu(lines: list[dict]) -> dict | None:
    return choices.build_menu(
        [ln["name"] for ln in lines],
        ids=[f"{business_lines.PICK_PREFIX}{ln['id']}" for ln in lines],
        descriptions=[ln.get("blurb") or "" for ln in lines],
    )


async def send_picker(db, tenant_id: str, lead_id: str, phone: str, phone_number_id: str | None) -> bool:
    """Sends the picker and logs it in the chat. False when there is nothing to send or the send failed."""
    from app.services.deal_turn import menu_record, send_menu

    lines = business_lines.active_lines(db, tenant_id)
    menu = picker_menu(lines)
    if not menu:
        return False
    body = welcome_text(tenant_id)
    mid, tappable = await send_menu(phone, body, menu, tenant_id=tenant_id, phone_number_id=phone_number_id or None)
    if not mid:
        return False
    business_lines.mark_asked(db, tenant_id, lead_id)
    try:
        db.table("messages").insert({
            "lead_id": lead_id, "tenant_id": tenant_id, "direction": "outbound",
            "channel": "whatsapp", "content": menu_record(body, menu, tappable=tappable), "is_ai_generated": True,
            "meta_message_id": mid, "reply_source": business_lines.PICKER_SOURCE,
        }).execute()
    except Exception:
        logger.exception("business picker sent but logging it failed for lead %s -- audit gap only", lead_id)
    return True
