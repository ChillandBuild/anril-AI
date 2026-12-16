"""The WhatsApp shop inside the chat (spec docs/superpowers/specs/2026-12-02-whatsapp-shop-step1-design.md §1, §8):
the welcome with three buttons (on a new customer's first message, on "catalogue" / "products", and on any
plain hello if the owner chose "every_hi"), the "Open shop" link, "My orders" and
"Talk to us", plus routing the COD Confirm / Cancel taps to shop_cod.

Called from routes/webhook.py after the inbound message is saved. True = handled here and the AI does not answer.
Never raises: anything that fails leaves the message to the AI."""
from __future__ import annotations

import logging
import re

from app.services import meta_cloud, shop_chat_menu, shop_cod, shop_links, shop_settings
from app.services.deals import _rupees, order_code
from app.services.shop_settings import get_shop_settings

logger = logging.getLogger(__name__)

# Whole words only. Bare "shop" and "show me" are left to the AI: "shop timings?", "where is your shop",
# "show me the price" are real questions, and the AI already answers "show me kurtis" with the products.
SHOP_WORDS = re.compile(r"\b(catalogue|catalog|collection|collections|products|new arrivals)\b")
STORE_QUESTION = re.compile(r"\b(open|opens|timing|timings|hours|address|where|location|close|closes|closed|when|"
                            r"available|availability|cash|price|cost)\b")
GREETING = re.compile(r"^(hi+|hello+|helo|hey+|hai+|hlo|vanakkam|namaste|good (morning|afternoon|evening))"
                      r"( there)?[\s!.]*$")
ORDERS_WORDS = ("my orders", "my order", "orders")
ORDERS_MAX_CHARS = 1000
WELCOME_BUTTONS = [{"id": "shop:catalogue", "title": "View catalogue"},
                   {"id": "shop:orders", "title": "My orders"},
                   {"id": "shop:talk", "title": "Talk to us"}]
_CHARGE_LINES = ("Delivery", "Cash on delivery charge")


def wants_shop(text: str) -> bool:
    """A short message asking to see the products ("catalogue", "send your new collection"). A long one, a
    store question ("is the collection available?") or a question longer than the word itself goes to the AI."""
    words = (text or "").lower().split()
    if not words or len(words) > 6:
        return False
    flat = " ".join(words)
    if not SHOP_WORDS.search(flat) or STORE_QUESTION.search(flat):
        return False
    return not (flat.endswith("?") and len(words) > 2)


def is_greeting(text: str) -> bool:
    """A plain hello and nothing else ("hi", "Hello!", "good morning"). "hi, is the red kurti in L?" is a question."""
    return bool(GREETING.match(" ".join((text or "").lower().split())))


def _automatic_allowed(db, tenant_id: str, lead_id: str, phone: str) -> bool:
    """Words and the welcome are automatic replies: they follow the same rules as the AI. Auto-Reply off,
    the AI switched off for this chat (staff took over) and the shop's own suppliers get nothing automatic.
    Button taps are things the customer asked for and skip this, like Accept quote."""
    from app.services.automation_guards import ai_replies_allowed_for_lead
    from app.services.purchases import supplier_by_phone
    if not ai_replies_allowed_for_lead(db, tenant_id, "whatsapp", lead_id):
        return False
    rows = (db.table("leads").select("ai_enabled").eq("id", lead_id).eq("tenant_id", tenant_id)
            .limit(1).execute().data or [])
    if rows and rows[0].get("ai_enabled") is False:
        return False
    return not supplier_by_phone(db, tenant_id, phone)


def _wants_orders(text: str) -> bool:
    return " ".join((text or "").lower().split()) in ORDERS_WORDS


def _shop_name(db, tenant_id: str) -> str:
    from app.services.business_details import get_business_details
    try:
        return (get_business_details(tenant_id, db) or {}).get("legal_name") or ""
    except Exception:
        return ""


def _lead(db, tenant_id: str, lead_id: str) -> dict:
    rows = (db.table("leads").select("id, name, phone, assigned_to").eq("id", lead_id).eq("tenant_id", tenant_id)
            .limit(1).execute().data or [])
    return rows[0] if rows else {}


async def _send_buttons(db, tenant_id: str, lead_id: str, phone: str, body: str, buttons: list,
                        header_image_url: str | None) -> bool:
    try:
        resp = await meta_cloud.send_interactive_buttons(phone, body, buttons, tenant_id=tenant_id,
                                                          header_image_url=header_image_url)
        shop_cod._log(db, tenant_id, lead_id, body, shop_cod._sid(resp))
        return True
    except Exception as e:
        logger.warning("shop chat: welcome not sent: %s", e)
        return False


async def _welcome(db, tenant_id: str, lead_id: str, phone: str, settings: dict) -> bool:
    shop = _shop_name(db, tenant_id) or "our shop"
    first = (str(_lead(db, tenant_id, lead_id).get("name") or "").split() or [""])[0]
    body = (f"Welcome to {shop}{', ' + first if first else ''}! "
            "Tap below to see our collection, check your orders or talk to us.")
    return await _send_buttons(db, tenant_id, lead_id, phone, body, WELCOME_BUTTONS, settings.get("banner_url") or None)


async def _open_shop(db, tenant_id: str, lead_id: str, phone: str, body: str = "Here's our shop") -> bool:
    if shop_settings.order_mode(tenant_id) == "chat":
        return await shop_chat_menu.to_catalogue(db, tenant_id, lead_id, phone, body)
    url = shop_links.shop_url(shop_links.issue_token(db, tenant_id, lead_id))
    return await shop_cod._send_url(db, tenant_id, lead_id, phone, body, "Open shop", url)


def _status_word(deal: dict) -> str:
    if deal.get("stage") == "lost":
        return "Cancelled"
    delivery = deal.get("delivery_status")
    if delivery == "delivered":
        return "Delivered"
    if delivery == "shipped":
        return "Shipped"
    if deal.get("stage") == "won":
        return "Paid"
    if deal.get("shop_payment") == "cod":
        return "Confirmed" if deal.get("cod_confirmed_at") else "Waiting for you to confirm"
    if deal.get("stage") == "awaiting_payment":
        return "Waiting for payment"
    return "Quote"


async def _my_orders(db, tenant_id: str, lead_id: str, phone: str) -> bool:
    from app.services.orders import bill_url
    deals = (db.table("deals").select("id, deal_number, order_code, stage, total_paise, delivery_status, shop_payment, "
                                      "cod_confirmed_at, bill_token")
             .eq("tenant_id", tenant_id).eq("lead_id", lead_id).order("created_at", desc=True).limit(3)
             .execute().data or [])
    if not deals:
        return await _open_shop(db, tenant_id, lead_id, phone, "You have no orders yet.")
    lines = []
    for d in deals:
        items = (db.table("deal_items").select("name, qty").eq("deal_id", d["id"]).eq("tenant_id", tenant_id)
                 .execute().data or [])
        names = ", ".join(i["name"] if int(i.get("qty") or 1) == 1 else f"{i['name']} ×{i['qty']}"
                          for i in items if i.get("name") not in _CHARGE_LINES) or "Order"
        names = names if len(names) <= 60 else names[:57].rstrip(", ") + "…"
        lines.append(f"{order_code(d)} · {names} · {_status_word(d)} · "
                     f"{_rupees(int(d.get('total_paise') or 0))}")
    body = ("Your orders:\n" + "\n".join(lines))[:ORDERS_MAX_CHARS]
    url = bill_url(deals[0].get("bill_token"))
    if url:
        return await shop_cod._send_url(db, tenant_id, lead_id, phone, body, "View order", url)
    return await shop_cod._send_text(db, tenant_id, lead_id, phone, body)


async def _talk(db, tenant_id: str, lead_id: str, phone: str) -> bool:
    from app.services.ai_reply import _trigger_chat_escalation
    if shop_settings.order_mode(tenant_id) == "chat":
        try:
            shop_chat_menu.set_state(db, tenant_id, lead_id, None)   # typing now reaches the staff, not the item search
        except Exception as e:
            logger.warning("shop chat: browsing not ended for lead %s: %s", lead_id, e)
    try:
        # The chat's own person first, like the photo handover; unassigned chats go to the shared pool.
        _trigger_chat_escalation(lead_id=lead_id, reason="Customer tapped Talk to us", tenant_id=tenant_id,
                                 assigned_to=_lead(db, tenant_id, lead_id).get("assigned_to"), db=db)
    except Exception as e:
        logger.warning("shop chat: handover failed for lead %s: %s", lead_id, e)
    shop = _shop_name(db, tenant_id) or "the shop"
    await shop_cod._send_text(db, tenant_id, lead_id, phone, f"Someone from {shop} will reply here soon.")
    return True  # the handover stands even if the note didn't go


async def handle(db, tenant_id: str, lead_id: str, phone: str, payload: str, text: str,
                 new_customer: bool, *, order: dict | None = None) -> bool:
    """payload = a button tap's id ("" for typed text); new_customer = this is the very first message of a
    customer the shop never had before (not one who was messaged first, not an ad click); order = the cart a
    customer sent from WhatsApp's own catalogue (an "order" message), always answered here. True = handled here."""
    try:
        if payload.startswith(("cod_yes:", "cod_no:")):
            return bool(await shop_cod.handle_button(db, tenant_id, phone, payload))
        settings = get_shop_settings(tenant_id)
        if order is not None:
            if settings.get("enabled") and shop_settings.order_mode(tenant_id) == "chat":
                return await shop_chat_menu.take_order(db, tenant_id, lead_id, phone, order, settings)
            return await shop_chat_menu.not_open(db, tenant_id, lead_id, phone)
        if not settings.get("enabled"):
            return False
        in_chat = shop_settings.order_mode(tenant_id) == "chat"
        if in_chat and payload:
            done = await shop_chat_menu.handle_tap(db, tenant_id, lead_id, phone, payload, settings)
            if done is not None:
                return done
        if payload == "shop:catalogue":
            return await _open_shop(db, tenant_id, lead_id, phone)
        if payload == "shop:orders":
            return await _my_orders(db, tenant_id, lead_id, phone)
        if payload == "shop:talk":
            return await _talk(db, tenant_id, lead_id, phone)
        if payload:
            return False
        # The cheap word checks first: most messages trigger nothing, so they never pay for the DB reads.
        order_words = _wants_orders(text)
        greeting = settings.get("welcome_on") == "every_hi" and is_greeting(text)
        welcome = wants_shop(text) or greeting or (new_customer and bool(text.strip()))
        step = (shop_chat_menu.state(db, tenant_id, lead_id).get("step")
                if in_chat and not (order_words or welcome) else None)
        browsing, addressing = step == "browse", step == "address"
        if not (order_words or welcome or browsing or addressing) or not _automatic_allowed(db, tenant_id, lead_id, phone):
            return False
        if addressing:
            return await shop_chat_menu.typed_address(db, tenant_id, lead_id, phone, text, settings)
        if browsing:
            return await shop_chat_menu.typed(db, tenant_id, lead_id, phone, text)
        if order_words:
            return await _my_orders(db, tenant_id, lead_id, phone)
        return await _welcome(db, tenant_id, lead_id, phone, settings)
    except Exception as e:
        logger.error("shop chat handling failed tenant=%s: %s: %s", tenant_id, type(e).__name__, e)
    return False
