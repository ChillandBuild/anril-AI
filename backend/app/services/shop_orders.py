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
from app.services import orders, shop_cart, shop_catalog, shop_pincode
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
                      "name": item["name"], "unit_price_paise": shop_catalog._unit_price(item, variant),
                      "gst_rate": item.get("gst_rate") or 0})
    return goods


def _charge_lines(q: dict) -> list[dict]:
    """Delivery and the COD charge as their own bill lines, taxed like the biggest goods line (spec §5)."""
    out = []
    if q["delivery_paise"]:
        out.append({"name": "Delivery", "unit_price_paise": q["delivery_paise"], "qty": 1, "gst_rate": q["charge_gst_rate"]})
    if q["cod_paise"]:
        out.append({"name": "Cash on delivery charge", "unit_price_paise": q["cod_paise"], "qty": 1,
                    "gst_rate": q["charge_gst_rate"]})
    return out


def _order_items(goods: list[dict], q: dict) -> list[dict]:
    """Exactly the lines create_bill is sent: goods by id only (prices come from the catalogue), then charges."""
    return ([{"catalog_item_id": g["catalog_item_id"], "variant_id": g["variant_id"], "qty": g["qty"]} for g in goods]
            + _charge_lines(q))


def _bill(db, tenant_id: str, goods: list[dict], q: dict) -> dict:
    """The bill these lines make, priced the way create_bill prices them (_resolve_lines: batch sale prices;
    compute_bill: GST on top when prices exclude it, no GST for a composition or unregistered shop)."""
    try:
        lines = deals_service._resolve_lines(tenant_id, _order_items(goods, q), db)
    except DealError as e:
        raise ShopError(str(e))
    bill_type = "gst" if charges_gst(tenant_id, db) else "simple"
    return orders.compute_bill(lines, discount_paise=0, include_gst=prices_include_gst(tenant_id, db),
                               bill_type=bill_type)


def _cod_within_limit(settings: dict, total_paise: int) -> bool:
    cod_max = settings.get("cod_max_paise")
    return cod_max is None or total_paise <= int(cod_max)


def payable(db, tenant_id: str, lead_id: str, settings: dict, payment: str) -> dict:
    """What the customer will be charged, worked out exactly as the bill will be, so the checkout total and the
    order total never differ. cod_allowed is re-checked against the real COD bill total."""
    goods = _goods(db, tenant_id, lead_id, strict=False)
    q = quote(goods, settings, payment)
    bill = _bill(db, tenant_id, goods, q)
    out = {"total_paise": bill["total_paise"], "gst_paise": bill["gst_paise"]}
    if q["cod_allowed"]:
        cod_q = quote(goods, settings, "cod")
        out["cod_allowed"] = _cod_within_limit(settings, _bill(db, tenant_id, goods, cod_q)["total_paise"])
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


async def _finish_cod(db, tenant_id: str, lead: dict, deal: dict) -> None:
    """After a COD order is made: start its 2-hour confirm clock and ask the customer in WhatsApp. Staff get a
    bell when the ask can't go out. Never raises: the order already stands."""
    from app.services import shop_cod
    confirm_by = (datetime.now(timezone.utc) + timedelta(hours=COD_CONFIRM_HOURS)).isoformat()
    try:
        # Claim the ask in one step: a double tap (two presses finishing the same order) asks only once.
        claimed = (db.table("deals").update({"cod_confirm_by": confirm_by}).eq("id", deal["id"])
                   .eq("tenant_id", tenant_id).is_("cod_confirm_by", "null").execute().data or [])
        if not claimed:
            return
        deal["cod_confirm_by"] = confirm_by
        await shop_cod.ask_confirm(db, tenant_id, deal, lead.get("phone") or "")
    except Exception as e:  # the order stands and is in Orders; staff are told to call
        logger.warning("shop: COD confirm ask failed for deal %s: %s", deal["id"], e)
        from app.services import alert_events
        alert_events.shop_order_alert(
            db, tenant_id, deal_id=deal["id"], title="Call to confirm a COD order",
            text=f"Call {lead.get('name') or 'the customer'} to confirm COD order "
                 f"{format_deal_number(int(deal.get('deal_number') or 0))}.")


def _answer(deal: dict, payment: str) -> dict:
    return {"bill_token": deal["bill_token"], "pay_url": deal.get("payment_link") if payment == "online" else None,
            "payment": payment}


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
    lead_id = lead["lead_id"]
    if again := _earlier_order(db, tenant_id, lead_id, client_ref):
        return await _answer_again(db, tenant_id, lead, again)
    settings = get_shop_settings(tenant_id)
    goods = _goods(db, tenant_id, lead_id)
    q = quote(goods, settings, payment)  # refuses COD when it is off or over the limit on shop prices
    if payment == "cod" and not _cod_within_limit(settings, _bill(db, tenant_id, goods, q)["total_paise"]):
        raise ShopError("Cash on delivery is not available for this order.")
    # The pincode lookup is a network call (up to 2 s): off the event loop.
    address, saved_id = await asyncio.to_thread(_clean_address, db, tenant_id, lead, body.get("address"))
    data = {
        "mode": "later", "handover": "courier", "method": "link" if payment == "online" else "cash",
        "advance_paise": 0, "lead_id": lead_id, "phone": lead.get("phone"),
        "name": lead.get("name") or address.get("name"),  # a new WhatsApp lead often has no name yet
        "items": _order_items(goods, q), "bill_type": "gst", "client_ref": client_ref, "sold_by_ai": False,
        "source": "whatsapp", "channel": "online", "ship_to": address, "shop_payment": payment,
        "send_invoice_on_paid": True, "send_message": False,
        "return_url_base": shop_links.shop_url(token) if payment == "online" else None,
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
        return await _answer_again(db, tenant_id, lead, deal)
    _remember_address(db, tenant_id, lead_id, address, saved_id)
    shop_cart.clear(db, tenant_id, lead_id)
    if payment == "cod":
        await _finish_cod(db, tenant_id, lead, deal)
    return _answer(deal, payment)


async def _answer_again(db, tenant_id: str, lead: dict, deal: dict) -> dict:
    """The same press answered again. An online order still making its pay link is not answered without
    one; a COD order whose first press failed before asking to confirm is finished now."""
    payment = deal.get("shop_payment") or "online"
    if payment == "online" and deal.get("stage") == "quoted":
        raise ShopError(IN_PROGRESS)  # the first press is still making the pay link
    if payment == "cod" and deal.get("stage") == "awaiting_payment" and not deal.get("cod_confirm_by") \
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
        state = "cod_confirmed" if deal.get("cod_confirmed_at") else "cod_waiting_confirm"
    else:
        state = "waiting"
    return {"number": format_deal_number(int(deal.get("deal_number") or 0)),
            "items": [{"name": i["name"], "qty": i["qty"]} for i in items if i.get("name") not in
                      ("Delivery", "Cash on delivery charge")],
            "total_paise": total, "payment": deal["shop_payment"], "state": state}
