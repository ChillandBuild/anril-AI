"""WhatsApp shop, step 1 (Task 7): cash on delivery. A COD order is asked to be confirmed on WhatsApp
(Confirm / Cancel buttons); no answer in 2 hours cancels it. A confirmed-but-unpaid COD order holds its
stock through shop_catalog.available; the existing mark_won deducts it when the cash is recorded."""
import logging
from datetime import datetime, timezone

from app.db.supabase import get_supabase
from app.services import deals, meta_cloud
from app.services.template_log import template_fields
from app.services.template_params import render_body

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _lead(db, tenant_id: str, lead_id: str | None) -> dict:
    if not lead_id:
        return {}
    rows = (db.table("leads").select("id, name, phone, last_inbound_at").eq("id", lead_id)
            .eq("tenant_id", tenant_id).limit(1).execute().data or [])
    return rows[0] if rows else {}


def _number(deal: dict) -> str:
    return deals.order_code(deal)


def _log(db, tenant_id: str, lead_id: str | None, content: str, sid: str | None,
         template_log: dict | None = None) -> None:
    if not (lead_id and sid):
        return
    try:
        db.table("messages").insert({
            "lead_id": lead_id, "tenant_id": tenant_id, "direction": "outbound", "channel": "whatsapp",
            "content": content, "is_ai_generated": False, "meta_message_id": sid, "reply_source": "automation",
            **(template_log or {}),
        }).execute()
    except Exception as e:  # the customer already has it
        logger.warning("shop cod: sent but not saved to the chat: %s", e)


def _sid(resp) -> str | None:
    return ((resp or {}).get("messages") or [{}])[0].get("id")


async def _send_url(db, tenant_id: str, lead_id: str | None, phone: str, body: str, label: str, url: str) -> bool:
    """True when WhatsApp took the message."""
    try:
        resp = await meta_cloud.send_cta_url_message(to_number=phone, body_text=body, button_text=label,
                                                     button_url=url, tenant_id=tenant_id)
        _log(db, tenant_id, lead_id, body, _sid(resp))
        return True
    except Exception as e:
        logger.warning("shop cod: message not sent: %s", e)
        return False


async def _send_text(db, tenant_id: str, lead_id: str | None, phone: str, body: str) -> bool:
    """True when WhatsApp took the message."""
    from app.services.ai_reply import send_whatsapp
    try:
        sid = await send_whatsapp(phone, body, tenant_id=tenant_id)
        _log(db, tenant_id, lead_id, body, sid)
        return True
    except Exception as e:
        logger.warning("shop cod: message not sent: %s", e)
        return False


async def _send_reorder(db, tenant_id: str, lead: dict, phone: str, body: str) -> bool:
    from app.services import shop_links
    from app.services.shop_settings import order_mode
    if order_mode(tenant_id) == "chat":  # an In chat business never hands out the web shop
        from app.services import shop_chat_menu
        return await shop_chat_menu.to_catalogue(db, tenant_id, lead.get("id"), phone, body)
    try:
        token = shop_links.issue_token(db, tenant_id, str(lead["id"]))
    except Exception as e:
        logger.warning("shop cod: no shop link for the reply: %s", e)
        return await _send_text(db, tenant_id, lead.get("id"), phone, body.split(" Tap below")[0])
    return await _send_url(db, tenant_id, lead["id"], phone, body, "Open shop", shop_links.shop_url(token))


async def tell(db, tenant_id: str, deal: dict, kind: str, *, reorder: str | None = None, extra: dict | None = None,
               now: datetime | None = None) -> bool:
    """The customer always hears what happened to their shop order. Inside the 24-hour window with a
    `reorder` text: that text with an Open shop button. Otherwise orders.notify sends the `kind` message
    (text inside the window, the approved update template outside it; it skips blocked and opted-out people).
    True when WhatsApp took it; False tells the caller staff must call."""
    from app.services import orders
    from app.services.call_details_share import window_open
    lead = _lead(db, tenant_id, deal.get("lead_id"))
    if reorder and lead.get("phone") and window_open(lead.get("last_inbound_at"), now or _now()):
        return await _send_reorder(db, tenant_id, lead, lead["phone"], reorder)
    try:
        return bool((await orders.notify(db, tenant_id, str(deal["id"]), kind, extra=extra)).get("sent"))
    except Exception as e:  # notify never raises by contract; a broken order row must not undo the outcome
        logger.warning("shop cod %s: %s message not sent: %s", deal.get("id"), kind, e)
        return False


async def ask_confirm(db, tenant_id: str, deal: dict, phone: str, now: datetime | None = None) -> str:
    """Ask the customer to confirm a COD order: buttons inside the 24-hour window, else the approved
    cod_confirm template, else a bell so staff call. Returns "buttons" | "template" | "staff_alerted"."""
    from app.services import alert_events
    from app.services.call_details_share import _approved_templates, window_open
    now = now or _now()
    deal_id = str(deal["id"])
    lead = _lead(db, tenant_id, deal.get("lead_id"))
    name = lead.get("name") or "there"
    number, total = _number(deal), deals._rupees(int(deal.get("total_paise") or 0))
    if window_open(lead.get("last_inbound_at"), now):
        body = f"Confirm your cash on delivery order {number}, {total}?"
        try:
            resp = await meta_cloud.send_interactive_buttons(
                phone, body,
                [{"id": f"cod_yes:{deal_id}", "title": "Confirm"}, {"id": f"cod_no:{deal_id}", "title": "Cancel"}],
                tenant_id=tenant_id)
            sid = _sid(resp)
            if sid:
                _log(db, tenant_id, deal.get("lead_id"), body, sid)
                return "buttons"
        except Exception as e:
            logger.warning("shop cod %s: buttons not sent: %s", deal_id, e)
    from app.services.orders import ORDER_TEMPLATES
    cod_template = ORDER_TEMPLATES["cod_confirm"]["name"]
    template = next((t for t in _approved_templates(db, tenant_id) if t.get("name") == cod_template), None)
    if template:
        components = [
            {"type": "body", "parameters": [{"type": "text", "text": v} for v in (name, number, total)]},
            {"type": "button", "sub_type": "quick_reply", "index": "0",
             "parameters": [{"type": "payload", "payload": f"cod_yes:{deal_id}"}]},
            {"type": "button", "sub_type": "quick_reply", "index": "1",
             "parameters": [{"type": "payload", "payload": f"cod_no:{deal_id}"}]},
        ]
        try:
            resp = await meta_cloud.send_template_message(phone, cod_template, template.get("language") or "en",
                                                          components=components, tenant_id=tenant_id)
            sid = _sid(resp)
            if sid:
                _log(db, tenant_id, deal.get("lead_id"), f"Confirm your cash on delivery order {number}, {total}?", sid,
                     template_fields(template, words=render_body(template.get("body_text"),
                                                                  [{"text": v} for v in (name, number, total)])))
                return "template"
        except Exception as e:
            logger.warning("shop cod %s: template not sent: %s", deal_id, e)
    alert_events.shop_order_alert(db, tenant_id, deal_id=deal_id, title="Call to confirm a COD order",
                                  text=f"Call {name} to confirm COD order {number}.")
    return "staff_alerted"


async def handle_button(db, tenant_id: str, phone: str, payload: str, now: datetime | None = None) -> bool:
    """cod_yes:<deal> / cod_no:<deal> from the lead's own number. True when this payload is ours
    (even a repeat tap) so the AI never answers it; False for other payloads, other numbers, unknown deals."""
    from app.services.booking_messages import _same_phone
    kind, _, deal_id = (payload or "").partition(":")
    if kind not in ("cod_yes", "cod_no") or not deal_id:
        return False
    rows = (db.table("deals").select("*").eq("id", deal_id).eq("tenant_id", tenant_id)
            .eq("shop_payment", "cod").limit(1).execute().data or [])
    if not rows:
        return False
    deal = rows[0]
    lead = _lead(db, tenant_id, deal.get("lead_id"))
    if not _same_phone(lead.get("phone"), phone):
        return False
    number = _number(deal)
    lead_id = deal.get("lead_id")
    if kind == "cod_yes":
        result = confirm(db, tenant_id, deal_id, now)
        if result["status"] == "confirmed":
            from app.services import orders
            url = orders.bill_url(deal.get("bill_token"))
            body = f"Order {number} confirmed. We'll send it soon."
            if url:
                await _send_url(db, tenant_id, lead_id, phone, body, "View order", url)
            else:
                await _send_text(db, tenant_id, lead_id, phone, body)
        elif result["status"] == "short":
            await sold_out(db, tenant_id, deal, lead, result["short"])
        elif not deal.get("cod_confirmed_at"):
            now_row = (db.table("deals").select("stage, cod_confirmed_at, cod_confirm_by").eq("id", deal_id)
                       .eq("tenant_id", tenant_id).limit(1).execute().data or [{}])[0]
            if not now_row.get("cod_confirmed_at") and (
                    now_row.get("stage") == "lost" or not now_row.get("cod_confirm_by")):
                await _send_reorder(db, tenant_id, lead, phone,
                                    f"Order {number} is already cancelled. Tap below to order again.")
        return True
    if deal.get("stage") != "awaiting_payment":
        return True  # already cancelled or paid: nothing to change, nothing to alert
    if deal.get("cod_confirmed_at") or (deal.get("delivery_status") or "working") not in ("none", "working"):
        # Confirmed or already on its way: an old Cancel button must not drop it. A person takes it from here.
        await _send_text(db, tenant_id, lead_id, phone,
                         f"Order {number} is already confirmed. Please message us here to change it.")
        from app.services import alert_events
        alert_events.shop_order_alert(db, tenant_id, deal_id=deal_id, title="Customer wants to cancel a COD order",
                                      text=f"{lead.get('name') or 'A customer'} tapped Cancel on {number} after "
                                           "confirming. Call them before it ships.")
        return True
    lost = deals.mark_lost(tenant_id, deal_id, "Customer cancelled COD", only_from=("quoted", "awaiting_payment"), db=db)
    if lost:
        await _send_text(db, tenant_id, lead_id, phone, f"Order {number} is cancelled.")
    return True


def confirm(db, tenant_id: str, deal_id: str, now: datetime | None = None) -> dict:
    """Confirm a COD order only if stock still covers it, in one locked database step (shop_cod_confirm,
    migration 390), so two customers can never both be promised the last piece. The customer's tap, staff
    "Mark COD confirmed" and packing an unconfirmed COD order all come here.
    Returns {"status": "confirmed" | "short" | "not_open", "short": [line names stock can't cover]}."""
    out = db.rpc("shop_cod_confirm", {"p_tenant_id": tenant_id, "p_deal_id": deal_id,
                                      "p_at": (now or _now()).isoformat()}).execute().data or {}
    if out.get("status") == "confirmed":
        from app.services import alert_events
        alert_events.shop_order_new(db, tenant_id, deal_id)
    return {"status": out.get("status") or "not_open", "short": list(out.get("short") or [])}


async def sold_out(db, tenant_id: str, deal: dict, lead: dict, short: list[str]) -> None:
    """A COD order that can't be confirmed because something in it sold out: the customer is told (no false
    "confirmed") and staff get a bell to call them."""
    from app.services import alert_events
    number, items = _number(deal), ", ".join(short)
    who = lead.get("name") or "the customer"
    told = await tell(db, tenant_id, deal, "sold_out", extra={"_short": short})
    alert_events.shop_order_alert(db, tenant_id, deal_id=str(deal["id"]), title=f"COD order {number} can't be confirmed",
                                  text=f"{items} sold out before {who} confirmed. Call them to offer something "
                                       "else or cancel it." + ("" if told else " They haven't been told yet."))


def staff_confirm(db, tenant_id: str, deal_id: str) -> dict:
    """Staff phoned the customer and they said yes: same locked step as the customer's own tap."""
    return confirm(db, tenant_id, deal_id)


NOT_YET_PACKED = ["none", "working"]  # create_bill starts every deliver-later order at "working"


async def cancel_unconfirmed(now: datetime | None = None, db=None) -> int:
    """Every 5 minutes: a COD order not confirmed by its deadline is cancelled and the customer told (a
    message inside the 24-hour window, the update template outside it). An order staff already marked
    packed or sent is never cancelled: they acted on it. ("working" is where every shop order starts, so it
    does not count.) Returns how many were cancelled."""
    db = db or get_supabase()
    now = now or _now()
    rows = (db.table("deals").select("*").eq("shop_payment", "cod").is_("cod_confirmed_at", "null")
            .eq("stage", "awaiting_payment").in_("delivery_status", NOT_YET_PACKED).lt("cod_confirm_by", now.isoformat())
            .order("cod_confirm_by").limit(200).execute().data or [])
    done = 0
    for deal in rows:
        tenant_id = str(deal["tenant_id"])
        try:
            claimed = (db.table("deals").update({"cod_confirm_by": None}).eq("id", deal["id"])
                       .eq("tenant_id", tenant_id).is_("cod_confirmed_at", "null")
                       .lt("cod_confirm_by", now.isoformat()).eq("stage", "awaiting_payment")
                       .in_("delivery_status", NOT_YET_PACKED).eq("shop_payment", "cod").execute().data or [])
            if not claimed:
                continue
            lost = deals.mark_lost(tenant_id, str(deal["id"]), "COD not confirmed in 2 hours",
                                   only_from=("quoted", "awaiting_payment"), db=db)
            if not lost:
                continue
            done += 1
            await tell(db, tenant_id, deal, "cod_timeout", now=now,
                       reorder=f"We didn't hear back, so order {_number(deal)} is cancelled. Tap below to order again.")
        except Exception as e:
            logger.warning("shop cod %s: timeout cancel failed: %s", deal.get("id"), e)
    return done
