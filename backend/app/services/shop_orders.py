"""Placing a WhatsApp shop order and reading it back (spec docs/superpowers/specs/2026-12-02-whatsapp-shop-step1-design.md
§5-§8). The order goes through the same path as a staff bill (orders.create_bill): online orders get a Razorpay
link that sends the browser back to the shop's order page, and only the payment_link.paid webhook marks them paid.
COD orders are made unpaid and the customer confirms them in WhatsApp (shop_cod).

Shop orders keep source 'whatsapp' and channel 'online' (the only values the live CHECKs allow that fit) and are
recognised by deals.shop_payment ('online' | 'cod')."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from app.services import deals as deals_service
from app.services import orders, payment_razorpay, shop_cart, shop_catalog, shop_pincode
from app.services.business_details import charges_gst, prices_include_gst
from app.services.deals import DealError, format_deal_number
from app.services.shop_pricing import quote
from app.services.shop_settings import ShopError, get_shop_settings

logger = logging.getLogger(__name__)

COD_CONFIRM_HOURS = 2
IN_PROGRESS = "Your order is still being placed. Please wait a moment and try again."
ONLINE_PAY_DOWN = "Online payment isn't working right now. Please choose cash on delivery or try again later."
ONLINE_PAY_DOWN_NO_COD = "Online payment isn't working right now. Please try again a little later."
_PINCODE = re.compile(r"^[1-9][0-9]{5}$")
_ADDRESS_FIELDS = ("name", "phone", "line1", "line2", "city", "state", "pincode")


def _label(variant: dict | None) -> str:
    return " / ".join(p for p in ((variant or {}).get("size"), (variant or {}).get("colour")) if p)


def _goods(db, tenant_id: str, lead_id: str, *, strict: bool = True) -> list[dict]:
    """The cart as bill lines at the shop's own prices. strict (placing an order): an empty cart, a product taken
    off the shop or a line with more than is left stops the order with a sentence the customer can act on."""
    lines = shop_cart.get_lines(db, tenant_id, lead_id)
    if strict and not lines:
        raise ShopError("Your cart is empty.")
    goods = []
    live = shop_catalog.offers(db, tenant_id, [ln["item_id"] for ln in lines])
    for ln in lines:
        item = shop_catalog.ready_item(db, tenant_id, ln["item_id"])
        variant = None
        if item and ln.get("variant_id"):
            variant = next((v for v in shop_catalog.variants_of(db, tenant_id, [item["id"]]).get(item["id"], [])
                            if v["id"] == ln["variant_id"]), None)
        if not item or (ln.get("variant_id") and not variant):
            if strict:
                raise ShopError("A product in your cart is no longer available. Remove it to continue.")
            continue
        qty = int(ln["qty"])
        name = f"{item['name']} ({_label(variant)})" if _label(variant) else item["name"]
        left = shop_catalog.available(db, tenant_id, item["id"], ln.get("variant_id"))
        if strict and left is not None and qty > left:
            raise ShopError(f"Only {left} left of {name}. Change the quantity to continue." if left > 0
                            else f"{name} is sold out. Remove it to continue.")
        goods.append({"catalog_item_id": item["id"], "variant_id": ln.get("variant_id") or None, "qty": qty,
                      "name": item["name"], "unit_price_paise": live.price(item, variant).now_paise,
                      "gst_rate": item.get("gst_rate") or 0})
    return goods


COD_CHARGE_LINE = "Cash on delivery charge"


def _charge_lines(q: dict) -> list[dict]:
    """Delivery and the COD charge as their own bill lines, taxed like the biggest goods line (spec §5)."""
    out = []
    if q["delivery_paise"]:
        out.append({"name": "Delivery", "unit_price_paise": q["delivery_paise"], "qty": 1, "gst_rate": q["charge_gst_rate"]})
    if q["cod_paise"]:
        out.append({"name": COD_CHARGE_LINE, "unit_price_paise": q["cod_paise"], "qty": 1,
                    "gst_rate": q["charge_gst_rate"]})
    return out


def _order_items(goods: list[dict], q: dict) -> list[dict]:
    """Exactly the lines create_bill is sent: goods by id only (prices come from the catalogue), then charges."""
    return ([{"catalog_item_id": g["catalog_item_id"], "variant_id": g["variant_id"], "qty": g["qty"]} for g in goods]
            + _charge_lines(q))


def _coupon(db, tenant_id: str, lead_id: str, goods: list[dict], code):
    """The customer's coupon code checked against the cart at the prices they pay (None when none typed)."""
    if not str(code or "").strip():
        return None
    from app.services import coupons
    return coupons.check(db, tenant_id, code, lead_id, goods)


def _bill(db, tenant_id: str, goods: list[dict], q: dict, discount_paise: int = 0) -> dict:
    """The bill these lines make, priced the way create_bill prices them (_resolve_lines: batch sale prices;
    compute_bill: GST on top when prices exclude it, no GST for a composition or unregistered shop)."""
    try:
        lines = deals_service._resolve_lines(tenant_id, _order_items(goods, q), db)
    except DealError as e:
        raise ShopError(str(e))
    bill_type = "gst" if charges_gst(tenant_id, db) else "simple"
    return orders.compute_bill(lines, discount_paise=discount_paise, include_gst=prices_include_gst(tenant_id, db),
                               bill_type=bill_type)


def _cod_within_limit(settings: dict, total_paise: int) -> bool:
    cod_max = settings.get("cod_max_paise")
    return cod_max is None or total_paise <= int(cod_max)


def payable(db, tenant_id: str, lead_id: str, settings: dict, payment: str, code: str | None = None) -> dict:
    """What the customer will be charged, worked out exactly as the bill will be, so the checkout total and the
    order total never differ. cod_allowed is re-checked against the real COD bill total. A coupon code is
    checked here too: "coupon" says whether it works and why not."""
    goods = _goods(db, tenant_id, lead_id, strict=False)
    q = quote(goods, settings, payment)
    chk = _coupon(db, tenant_id, lead_id, goods, code)
    off = chk.discount_paise if chk and chk.ok else 0
    bill = _bill(db, tenant_id, goods, q, off)
    # Checkout shows only the ways this business can take money: no "Pay online" without Razorpay.
    out = {"total_paise": bill["total_paise"], "gst_paise": bill["gst_paise"],
           "online_allowed": payment_razorpay.online_ready(tenant_id)}
    if chk:
        out["coupon"] = {"code": chk.coupon["code"] if chk.coupon else str(code).strip().upper(), "ok": chk.ok,
                         "discount_paise": off, "message": chk.message}
    if q["cod_allowed"]:
        cod_q = quote(goods, settings, "cod")
        out["cod_allowed"] = _cod_within_limit(settings, _bill(db, tenant_id, goods, cod_q, off)["total_paise"])
    return out


def _clean_address(db, tenant_id: str, lead: dict, raw: dict) -> tuple[dict, str | None]:
    """(the full address for the order, the saved address id when one was picked). The street of a saved
    address is read here, on the server; the browser only ever sent its id."""
    if not isinstance(raw, dict):
        raise ShopError("Add your delivery address.")
    if raw.get("saved_id"):
        rows = (db.table("customer_addresses").select("*").eq("id", str(raw["saved_id"])).eq("tenant_id", tenant_id)
                .eq("lead_id", lead["lead_id"]).limit(1).execute().data or [])
        if not rows:
            raise ShopError("That saved address is gone. Add your address again.")
        return {k: rows[0].get(k) for k in _ADDRESS_FIELDS}, rows[0]["id"]
    text = {k: " ".join(str(raw.get(k) or "").split()) for k in _ADDRESS_FIELDS}
    text["city"], text["state"] = text["city"][:80], text["state"][:80]
    text["pincode"] = text["pincode"].replace(" ", "")
    digits = "".join(ch for ch in (text["phone"] or str(lead.get("phone") or "")) if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not (1 <= len(text["name"]) <= 120):
        raise ShopError("Add the name to deliver to.")
    if len(digits) != 10:
        raise ShopError("Add a 10-digit phone number for the delivery.")
    if not (1 <= len(text["line1"]) <= 200) or len(text["line2"]) > 200:
        raise ShopError("Add your house and street.")
    if not _PINCODE.match(text["pincode"]):
        raise ShopError("Add a 6-digit pincode.")
    if not (text["city"] and text["state"]):
        found = shop_pincode.lookup(text["pincode"]) or {}
        text["city"] = text["city"] or (found.get("city") or "")
        text["state"] = text["state"] or (found.get("state") or "")
    text["phone"] = digits
    return {k: (v or None) for k, v in text.items()}, None


def _remember_address(db, tenant_id: str, lead_id: str, address: dict, saved_id: str | None) -> None:
    """A new address is saved for next time; a picked one moves to the top. Never fails the order."""
    try:
        now = datetime.now(timezone.utc).isoformat()
        if saved_id:
            db.table("customer_addresses").update({"last_used_at": now}).eq("id", saved_id).eq("tenant_id", tenant_id).execute()
        else:
            db.table("customer_addresses").insert({"tenant_id": tenant_id, "lead_id": lead_id, **address,
                                                   "last_used_at": now}).execute()
    except Exception as e:
        logger.warning("shop: saving the address failed for lead %s: %s", lead_id, e)


def _earlier_order(db, tenant_id: str, lead_id: str, client_ref: str) -> dict | None:
    """The order this same press already made. Another customer's key is refused, never answered with
    their order (create_bill's own same-key check is tenant-wide)."""
    rows = (db.table("deals").select("*").eq("tenant_id", tenant_id).eq("client_ref", client_ref)
            .limit(1).execute().data or [])
    if not rows:
        return None
    if rows[0].get("lead_id") != lead_id:
        raise ShopError("Something went wrong. Please try again.")
    return rows[0]


COD_CALL_HOURS = 24  # no Confirm message could go out: staff call, so they get a day, not 2 hours


def _cod_clock(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


async def _finish_cod(db, tenant_id: str, lead: dict, deal: dict) -> None:
    """After a COD order is made (its clock is already set, in the same insert): ask the customer to confirm in
    WhatsApp. cod_asked_at claims the ask in one step, so a double press asks once. When no message can go
    out (no window, no approved template, or WhatsApp failed) staff are asked to call: the order gets a day
    instead of 2 hours and the customer's page says "We'll call you". Never raises: the order already stands."""
    from app.services import shop_cod
    try:
        claimed = (db.table("deals").update({"cod_asked_at": datetime.now(timezone.utc).isoformat()})
                   .eq("id", deal["id"]).eq("tenant_id", tenant_id).is_("cod_asked_at", "null").execute().data or [])
        if not claimed:
            return
        how = await shop_cod.ask_confirm(db, tenant_id, deal, lead.get("phone") or "")
    except Exception as e:  # the order stands and is in Orders; staff are told to call
        logger.warning("shop: COD confirm ask failed for deal %s: %s", deal["id"], e)
        from app.services import alert_events
        alert_events.shop_order_alert(
            db, tenant_id, deal_id=deal["id"], title="Call to confirm a COD order",
            text=f"Call {lead.get('name') or 'the customer'} to confirm COD order "
                 f"{format_deal_number(int(deal.get('deal_number') or 0))}.")
        how = "staff_alerted"
    via = "call" if how == "staff_alerted" else "whatsapp"
    change = {"cod_confirm_via": via, **({"cod_confirm_by": _cod_clock(COD_CALL_HOURS)} if via == "call" else {})}
    try:  # only while it still waits: a confirm, or the 2-hour job's claim, that raced ahead is left alone
        (db.table("deals").update(change).eq("id", deal["id"]).eq("tenant_id", tenant_id)
         .is_("cod_confirmed_at", "null").not_.is_("cod_confirm_by", "null").execute())
    except Exception as e:
        logger.warning("shop: COD confirm route not saved for deal %s: %s", deal["id"], e)


def _answer(deal: dict, payment: str) -> dict:
    return {"bill_token": deal["bill_token"], "pay_url": deal.get("payment_link") if payment == "online" else None,
            "payment": payment}


def pickup_settings(settings: dict) -> dict:
    """Pickup: no delivery charge and no cash-on-delivery charge. Pay at the shop still follows the COD switch
    and limit (cod_enabled, cod_max_paise)."""
    return {**settings, "delivery_charge_paise": 0, "free_above_paise": None, "cod_charge_paise": 0}


async def _create(db, tenant_id: str, lead: dict, *, payment: str, client_ref: str, address_raw,
                  pickup: bool, return_url_base: str | None, code: str | None = None) -> tuple[dict, bool]:
    """Make the shop order through create_bill: (the order, True when this client_ref already made it). Shared by
    the web shop and the chat, so prices, GST, stock, the COD clock and one-order-per-press are the same."""
    lead_id = lead["lead_id"]
    if again := _earlier_order(db, tenant_id, lead_id, client_ref):
        return again, True
    settings = get_shop_settings(tenant_id)
    if pickup:
        if not settings.get("pickup_enabled"):
            raise ShopError("Pick up is not available right now. Please choose delivery.")
        settings = pickup_settings(settings)
    if payment == "online" and not payment_razorpay.online_ready(tenant_id):
        # Refused before anything is written: no half-made order, no order number used up.
        raise ShopError(ONLINE_PAY_DOWN if settings.get("cod_enabled") else ONLINE_PAY_DOWN_NO_COD)
    goods = _goods(db, tenant_id, lead_id)
    q = quote(goods, settings, payment)  # refuses COD when it is off or over the limit on shop prices
    chk = _coupon(db, tenant_id, lead_id, goods, code)
    if chk and not chk.ok:  # refused before anything is written; the checkout box already said why
        raise ShopError(chk.message)
    off = chk.discount_paise if chk else 0
    if payment == "cod" and not _cod_within_limit(settings, _bill(db, tenant_id, goods, q, off)["total_paise"]):
        raise ShopError("Cash on delivery is not available for this order.")
    address, saved_id = None, None
    if not pickup:
        # The pincode lookup is a network call (up to 2 s): off the event loop.
        address, saved_id = await asyncio.to_thread(_clean_address, db, tenant_id, lead, address_raw)
    data = {
        "mode": "later", "handover": "pickup" if pickup else "courier", "method": "link" if payment == "online" else "cash",
        "advance_paise": 0, "lead_id": lead_id, "phone": lead.get("phone"),
        "name": lead.get("name") or (address or {}).get("name"),  # a new WhatsApp lead often has no name yet
        "items": _order_items(goods, q), "bill_type": "gst", "client_ref": client_ref, "sold_by_ai": False,
        "source": "whatsapp", "channel": "online", "ship_to": address, "shop_payment": payment,
        "send_invoice_on_paid": True, "send_message": False,
        # COD: the 2-hour confirm clock is part of the order from its first write (never an order without one)
        **({"cod_confirm_by": _cod_clock(COD_CONFIRM_HOURS)} if payment == "cod" else {}),
        "return_url_base": return_url_base if payment == "online" else None,
        "discount_paise": off, **({"coupon_id": chk.coupon["id"]} if chk else {}),
    }
    try:
        made = await orders.create_bill(db, tenant_id, data)
    except orders.OrderError as e:
        if str(e) == orders.BILL_IN_PROGRESS:  # a second press while the first is still making its link
            raise ShopError(IN_PROGRESS)
        if str(e) in (orders.LINK_NOT_SET_UP, orders.LINK_KEYS_REJECTED, orders.LINK_FAILED):
            # Staff wording ("Connect it in Settings") never reaches a customer; the owner is told instead.
            from app.services import alert_events
            alert_events.shop_order_alert(db, tenant_id, deal_id="", title="Online payment failed in your shop",
                                          text=f"A customer couldn't pay online: {e}")
            raise ShopError(ONLINE_PAY_DOWN if settings.get("cod_enabled") else ONLINE_PAY_DOWN_NO_COD)
        raise ShopError(str(e))
    deal = orders._load(db, tenant_id, made["order"]["id"])
    if made.get("repeated"):  # another press with this key got there first: it does the follow-up
        if deal.get("lead_id") != lead_id:  # create_bill's same-key check is tenant-wide
            raise ShopError("Something went wrong. Please try again.")
        return deal, True
    if address:
        _remember_address(db, tenant_id, lead_id, address, saved_id)
    shop_cart.clear(db, tenant_id, lead_id)
    return deal, False


async def place(db, tenant_id: str, lead: dict, token: str, body: dict) -> dict:
    """lead = shop_links.resolve(...) for the token; body = {client_ref, payment, address}. Returns
    {bill_token, pay_url (online only), payment}."""
    from app.services import shop_links
    payment = body.get("payment")
    if payment not in ("online", "cod"):
        raise ShopError("Pick how you want to pay.")
    client_ref = str(body.get("client_ref") or "").strip()
    if not (8 <= len(client_ref) <= 64):
        raise ShopError("Something went wrong. Please try again.")
    deal, again = await _create(db, tenant_id, lead, payment=payment, client_ref=client_ref,
                                address_raw=body.get("address"), pickup=False,
                                return_url_base=shop_links.shop_url(token) if payment == "online" else None,
                                code=body.get("code"))
    if again:
        return await _answer_again(db, tenant_id, lead, deal)
    if payment == "cod":
        await _finish_cod(db, tenant_id, lead, deal)
    return _answer(deal, payment)


async def place_in_chat(db, tenant_id: str, lead: dict, client_ref: str, payment: str, *, pickup: bool,
                        address_raw) -> dict:
    """An order finished inside WhatsApp. The Cash on delivery / Pay at the shop tap is the customer's own
    confirmation (Prem, 2026-12-16), so the order is confirmed at once through the same locked step as a web
    customer's Confirm tap (stock checked, owner alerted), with no second ask. Returns {deal, again,
    cod: "confirmed" | "short" | "not_open" | None, short: [names stock can't cover]}."""
    from app.services import shop_cod
    if payment not in ("online", "cod"):
        raise ShopError("Pick how you want to pay.")
    deal, again = await _create(db, tenant_id, lead, payment=payment, client_ref=client_ref,
                                address_raw=address_raw, pickup=pickup, return_url_base=None)
    out = {"deal": deal, "again": again, "cod": None, "short": []}
    if deal.get("shop_payment") == "cod" and not again:
        try:  # claimed as asked, so the web order page and a repeat press never send a Confirm / Cancel ask
            (db.table("deals").update({"cod_asked_at": datetime.now(timezone.utc).isoformat(), "cod_confirm_via": "whatsapp"})
             .eq("id", deal["id"]).eq("tenant_id", tenant_id).is_("cod_asked_at", "null").execute())
        except Exception as e:
            logger.warning("shop: chat COD not marked asked for deal %s: %s", deal["id"], e)
        try:
            result = shop_cod.confirm(db, tenant_id, str(deal["id"]))
        except Exception as e:  # the order is written: it stays open for staff to confirm by phone
            logger.warning("shop: chat COD confirm failed for deal %s: %s", deal["id"], e)
            result = {"status": "not_open", "short": []}
        out["cod"], out["short"] = result["status"], result["short"]
        out["deal"] = orders._load(db, tenant_id, deal["id"])
    return out


async def _answer_again(db, tenant_id: str, lead: dict, deal: dict) -> dict:
    """The same press answered again. An online order still making its pay link is not answered without
    one; a COD order whose first press failed before asking to confirm is finished now."""
    payment = deal.get("shop_payment") or "online"
    if payment == "online" and deal.get("stage") == "quoted":
        raise ShopError(IN_PROGRESS)  # the first press is still making the pay link
    if payment == "cod" and deal.get("stage") == "awaiting_payment" and not deal.get("cod_asked_at") \
            and not deal.get("cod_confirmed_at"):
        shop_cart.clear(db, tenant_id, lead["lead_id"])
        await _finish_cod(db, tenant_id, lead, deal)
    return _answer(deal, payment)


def status(db, tenant_id: str, lead_id: str, bill_token: str) -> dict | None:
    """The customer's own shop order by its bill token, else None (another customer's token is not found)."""
    rows = (db.table("deals").select("*").eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .eq("bill_token", bill_token).limit(1).execute().data or [])
    if not rows or not rows[0].get("shop_payment"):
        return None
    deal = rows[0]
    items = (db.table("deal_items").select("name, qty").eq("deal_id", deal["id"]).eq("tenant_id", tenant_id)
             .execute().data or [])
    total, paid = int(deal.get("total_paise") or 0), int(deal.get("paid_paise") or 0)
    if deal.get("stage") == "lost":
        state = "cancelled"
    elif deal.get("stage") == "won" or (total and paid >= total):
        state = "paid"
    elif deal["shop_payment"] == "cod":
        state = ("cod_confirmed" if deal.get("cod_confirmed_at")
                 else "cod_call_confirm" if deal.get("cod_confirm_via") == "call" else "cod_waiting_confirm")
    else:
        state = "waiting"
    pay_online = _pay_online_amount(db, tenant_id, deal)
    return {"can_pay_online": pay_online is not None, "pay_online_paise": pay_online,
            "number": format_deal_number(int(deal.get("deal_number") or 0)),
            "items": [{"name": i["name"], "qty": i["qty"]} for i in items if i.get("name") not in
                      ("Delivery", COD_CHARGE_LINE)],
            "total_paise": total, "payment": deal["shop_payment"], "state": state}


# ── A COD customer pays online before it ships ────────────────────────────────

def _without_cod_charge(db, tenant_id: str, deal: dict) -> tuple[dict, list[str]] | None:
    """(the bill with the COD charge line taken off, that line's ids), or None when there is no charge or the
    stored bill doesn't rebuild to its own total (then nothing is waived: never guess at money)."""
    items = (db.table("deal_items").select("id, name, qty, unit_price_paise, gst_rate").eq("deal_id", deal["id"])
             .eq("tenant_id", tenant_id).execute().data or [])
    charge = [i for i in items if i.get("name") == COD_CHARGE_LINE]
    rest = [i for i in items if i.get("name") != COD_CHARGE_LINE]
    if not charge or not rest:
        return None
    include_gst, bill_type = prices_include_gst(tenant_id, db), deal.get("bill_type") or "gst"

    def bill(lines):
        return orders.compute_bill(lines, discount_paise=int(deal.get("discount_paise") or 0),
                                   include_gst=include_gst, bill_type=bill_type)
    if bill(items)["total_paise"] != int(deal.get("total_paise") or 0):
        logger.warning("shop: COD order %s bill doesn't rebuild to its total; charge not waived", deal["id"])
        return None
    return bill(rest), [str(i["id"]) for i in charge]


def _pay_online_amount(db, tenant_id: str, deal: dict) -> int | None:
    """What a COD customer pays to pay online now (without the COD charge), or None when it isn't offered:
    not COD, not waiting for money, already paid something, already on its way, or online payment is off."""
    if deal.get("shop_payment") != "cod" or deal.get("stage") != "awaiting_payment" \
            or int(deal.get("paid_paise") or 0) or deal.get("delivery_status") in ("shipped", "delivered"):
        return None
    if not payment_razorpay.online_ready(tenant_id):
        return None
    off = _without_cod_charge(db, tenant_id, deal)
    return off[0]["total_paise"] if off else int(deal.get("total_paise") or 0)


async def pay_online(db, tenant_id: str, lead: dict, token: str, bill_token: str) -> dict:
    """The customer's "Pay online now" on their COD order page. The link is for the total without the COD
    charge; the bill itself changes only when that payment arrives (waive_cod_charge_if_paid_online), so an
    abandoned link changes nothing. Returns {pay_url}."""
    from app.services import shop_links
    rows = (db.table("deals").select("*").eq("tenant_id", tenant_id).eq("lead_id", lead["lead_id"])
            .eq("bill_token", bill_token).limit(1).execute().data or [])
    if not rows or not rows[0].get("shop_payment"):
        raise ShopError("Order not found.")
    deal = rows[0]
    amount = _pay_online_amount(db, tenant_id, deal)
    if amount is None:
        raise ShopError("This order can't be paid online now. Please pay in cash when it arrives.")
    try:
        made = await deals_service.send_payment_link(
            tenant_id, deal["id"], send_whatsapp_message=False, amount_paise=amount, db=db,
            callback_url=f"{shop_links.shop_url(token)}/order/{bill_token}")
    except Exception as e:
        logger.warning("shop: pay-online link failed for deal %s: %s", deal["id"], e)
        from app.services import alert_events
        alert_events.shop_order_alert(db, tenant_id, deal_id=str(deal["id"]), title="Online payment failed in your shop",
                                      text=f"A cash on delivery customer couldn't pay online: {e}")
        raise ShopError("Online payment isn't working right now. You can pay in cash when it arrives.")
    return {"pay_url": made["payment_link"]}


def waive_cod_charge_if_paid_online(db, tenant_id: str, deal_id: str, paid_paise: int) -> bool:
    """Called by the payment webhook BEFORE the payment is recorded. A COD shop order paid online for exactly
    its total without the COD charge (the customer's own "Pay online now" link) drops that charge line, so the
    payment covers the bill and the order is paid. A staff link at the door is for the full amount and keeps
    the charge. A retry finds the line gone and does nothing. Returns True when the charge was taken off."""
    res = db.table("deals").select("*").eq("id", deal_id).eq("tenant_id", tenant_id).maybe_single().execute()
    deal = (res.data if res else None) or {}
    if deal.get("shop_payment") != "cod" or deal.get("stage") != "awaiting_payment" or int(deal.get("paid_paise") or 0):
        return False
    off = _without_cod_charge(db, tenant_id, deal)
    if not off or int(paid_paise) != off[0]["total_paise"]:
        return False
    bill, charge_ids = off
    claimed = (db.table("deals").update({"total_paise": bill["total_paise"], "gst_paise": bill["gst_paise"]})
               .eq("id", deal_id).eq("tenant_id", tenant_id).eq("stage", "awaiting_payment")
               .eq("total_paise", deal["total_paise"]).execute().data or [])
    if not claimed:
        return False
    try:
        db.table("deal_items").delete().in_("id", charge_ids).eq("tenant_id", tenant_id).execute()
    except Exception:
        # the bill's lines must add up to its total: put the total back, so the payment records as part-paid
        db.table("deals").update({"total_paise": deal["total_paise"], "gst_paise": deal.get("gst_paise")})             .eq("id", deal_id).eq("tenant_id", tenant_id).eq("total_paise", bill["total_paise"]).execute()
        raise
    logger.info("shop: COD charge waived on deal %s (paid online before it shipped)", deal_id)
    return True
