"""Anril's own pay page, /pay/{bill_token} on the frontend.

Why: a Razorpay Payment Link opens Razorpay's hosted page, which by Razorpay's rule never fills
in the customer's phone, so every customer typed it again. This page opens Razorpay Checkout
instead, with the phone (and the name, when saved) filled in, then shows Anril's Paid page.

The deal's Razorpay Payment Link is still made as before (services/deals.send_payment_link):
reminders, expiry and the webhook keep working off it. The page only reads it, for the amount
still asked and whether it is still open, and pays an Order made for that amount.

One order per link: the order's receipt is the link id, so a second tab or a second tap pays the
same order, and Razorpay won't take a second payment on a paid one. A customer who pays and never
comes back to the page is caught by sweep_unconfirmed_orders (the order.paid webhook does the same
where a business has it switched on).

Trust: the token is the only credential (tenant and deal come from it). What gets recorded is
decided only by the server's own fetch of the payment and its order from Razorpay, with this
tenant's credentials: the browser's word that it paid changes nothing.

One Razorpay link that isn't a bill's own (a course fee part, a form-answers booking, an AI-chat
package) gets /pay/{link token} instead (link_pay_url): the server signs the business and the link
id into the token, so nothing new is stored. The page then works off that link alone: its amount,
its customer's phone, and its notes (deal_id or booking_id), which the order carries on so the
payment lands where the link's own would have."""
import base64
import binascii
import hashlib
import hmac
import logging
import os
import re
import time

from fastapi import HTTPException

from app.services import payment_razorpay as rzp
from app.services.deals import balance_paise, format_deal_number

logger = logging.getLogger(__name__)

_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_ORDER_ID = re.compile(r"^order_[A-Za-z0-9]{6,40}$")
_PAYMENT_ID = re.compile(r"^pay_[A-Za-z0-9]{6,40}$")
_OPEN_LINK = ("created", "partially_paid")
_UNPAID_ORDER = ("created", "attempted")


def pay_url(token: str) -> str:
    base = (os.environ.get("FRONTEND_URL") or "https://www.anrilaitech.com").rstrip("/")
    return f"{base}/pay/{token}"


# Pay now templates (Prem, 26 Dec): the pay link rides in a URL button, https://…/pay/{{1}}, never in the words.
PAY_BUTTON_TEXT = "Pay now"
PAY_BUTTON_EXAMPLE = "sample-pay-link"  # what Meta's reviewer sees after /pay/
_PAY_SUFFIX = re.compile(r"^[A-Za-z0-9_-]{16,220}$")


def pay_suffix(url: str | None) -> str | None:
    """The token of a link to Anril's own pay page, for a Pay now button; None for any other link
    (Razorpay's, a shop link with its way back, another site), which keeps the old template."""
    base = pay_url("")
    if not url or not url.startswith(base):
        return None
    rest = url[len(base):]
    return rest if _PAY_SUFFIX.match(rest) else None


def pay_button_component(suffix: str, index: int = 0) -> dict:
    return {"type": "button", "sub_type": "url", "index": str(index), "parameters": [{"type": "text", "text": suffix}]}


def pay_button():
    from app.routes.templates import Button
    return Button(type="URL", text=PAY_BUTTON_TEXT, url=pay_url("{{1}}"), url_example=PAY_BUTTON_EXAMPLE)


_SHOP_BACK = re.compile(r"^/shop/[A-Za-z0-9_-]{8,64}/order/[A-Za-z0-9_-]{16,64}$")


def shop_back_path(url: str) -> str | None:
    """The path of a WhatsApp shop order page on Anril's own site, or None. The pay page shows
    "Back to your order" for it, and only for this exact shape: no way out to another site."""
    from urllib.parse import urlsplit

    base = urlsplit(pay_url("x"))
    parts = urlsplit(url or "")
    if (parts.scheme, parts.netloc) != (base.scheme, base.netloc) or parts.query or parts.fragment:
        return None
    return parts.path if _SHOP_BACK.match(parts.path) else None


_LINK_TOKEN = re.compile(r"^l[A-Za-z0-9_-]{40,200}$")
_SIG_LEN = 16  # 12 bytes of HMAC-SHA256, base64url
_CARRIED_NOTES = ("deal_id", "booking_id", "booking_ref", "fee_plan_id", "fee_part")


def _link_sig(tenant_id: str, plink_id: str) -> str:
    from app.config import settings
    key = hashlib.sha256(b"anril-pay-link:" + settings.supabase_service_key.encode()).digest()
    mac = hmac.new(key, f"{tenant_id}|{plink_id}".encode(), hashlib.sha256).digest()[:12]
    return base64.urlsafe_b64encode(mac).decode()


def link_pay_url(tenant_id: str, plink_id: str) -> str:
    """Anril's pay page for one Razorpay link of this business (see the module docstring)."""
    body = base64.urlsafe_b64encode(f"{tenant_id}|{plink_id}".encode()).decode().rstrip("=")
    return pay_url(f"l{_link_sig(tenant_id, plink_id)}{body}")


def _is_link_token(token: str) -> bool:
    return bool(_LINK_TOKEN.match(token or ""))


def _link_target(token: str) -> tuple[str, str]:
    """(tenant_id, plink_id) of a link token, or 404 when it isn't one the server signed."""
    invalid = HTTPException(status_code=404, detail="This payment link is not valid")
    if not _is_link_token(token):
        raise invalid
    sig, body = token[1:1 + _SIG_LEN], token[1 + _SIG_LEN:]
    try:
        tenant_id, plink_id = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode().split("|")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise invalid
    if not plink_id.startswith("plink_") or not hmac.compare_digest(sig, _link_sig(tenant_id, plink_id)):
        raise invalid
    return tenant_id, plink_id


def _deal(db, token: str) -> dict:
    if not _TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="This payment link is not valid")
    rows = db.table("deals").select("*").eq("bill_token", token).limit(1).execute().data or []
    if not rows:
        raise HTTPException(status_code=404, detail="This payment link is not valid")
    return rows[0]


def _one(db, table: str, row_id: str | None, tenant_id: str, cols: str) -> dict:
    if not row_id:
        return {}
    rows = db.table(table).select(cols).eq("id", row_id).eq("tenant_id", tenant_id).limit(1).execute().data or []
    return rows[0] if rows else {}


def _shown(db, deal: dict) -> dict:
    """What the page shows whatever its state: never Razorpay ids or another customer's data."""
    tenant_id = deal["tenant_id"]
    business = _business(db, tenant_id)
    items = db.table("deal_items").select("name, qty, line_total_paise").eq("deal_id", deal["id"]) \
        .eq("tenant_id", tenant_id).execute().data or []
    lead = _one(db, "leads", deal.get("lead_id"), tenant_id, "name, phone")
    prefill = {"contact": lead["phone"]} if lead.get("phone") else {}
    if lead.get("name"):
        prefill["name"] = lead["name"]
    booked = db.table("bookings").select("id").eq("tenant_id", tenant_id).eq("deal_id", deal["id"]) \
        .limit(1).execute().data or []
    number = _whatsapp(db, tenant_id)
    return {
        "business": business,
        "number": format_deal_number(deal["deal_number"]),
        "items": [{"name": i.get("name") or "", "qty": i.get("qty") or 1,
                   "line_total_paise": int(i.get("line_total_paise") or 0)} for i in items],
        "total_paise": int(deal.get("total_paise") or 0),
        "paid_paise": int(deal.get("paid_paise") or 0),
        "balance_paise": balance_paise(deal),
        "is_booking": bool(booked),
        "whatsapp": number,
        "prefill": prefill,
    }


def _business(db, tenant_id: str) -> str:
    from app.services.business_details import get_business_details

    business = get_business_details(tenant_id, db).get("legal_name") or ""
    if not business:
        rows = db.table("tenants").select("name").eq("id", tenant_id).limit(1).execute().data or []
        business = (rows[0].get("name") if rows else "") or ""
    return business


def _whatsapp(db, tenant_id: str) -> str | None:
    from app.routes.inbound_leads import _primary_whatsapp_number

    return "".join(ch for ch in str(_primary_whatsapp_number(db, tenant_id) or "") if ch.isdigit()) or None


async def _state(deal: dict) -> tuple[str, int, dict | None]:
    """(state, amount still asked, the open Razorpay link). States: open, paid, part_paid,
    expired, closed. Only an open deal with a stored link asks Razorpay anything."""
    if deal["stage"] == "won":
        return "paid", 0, None
    if deal["stage"] == "lost":
        return "closed", 0, None
    plink = deal.get("razorpay_payment_link_id")
    if not deal.get("payment_link") or not plink:
        # A part payment clears the link (deals.record_payment): the balance waits for a new one.
        return ("part_paid" if int(deal.get("paid_paise") or 0) > 0 else "expired"), 0, None
    link = await rzp.fetch_payment_link(plink, deal["tenant_id"])
    if link is None:
        raise HTTPException(status_code=502, detail="Couldn't reach the payment service. Try again in a minute.")
    if link.get("status") == "paid":
        return "paid", 0, None
    asked = int(link.get("amount") or 0) - int(link.get("amount_paid") or 0)
    if link.get("status") not in _OPEN_LINK or asked <= 0:
        return "expired", 0, None
    return "open", asked, link


async def page(db, token: str) -> dict:
    if _is_link_token(token):
        return await _link_page(db, *_link_target(token))
    deal = _deal(db, token)
    state, asked, _link = await _state(deal)
    return {**_shown(db, deal), "state": state, "amount_paise": asked}


async def start(db, token: str) -> dict:
    """The customer tapped Pay: a Razorpay order for what the link still asks, and what
    Checkout needs to open on it."""
    if _is_link_token(token):
        return await _link_start(db, *_link_target(token))
    deal = _deal(db, token)
    state, asked, link = await _state(deal)
    if state != "open":
        raise HTTPException(status_code=409, detail="This payment can't be made any more")
    key = rzp.checkout_key(deal["tenant_id"])
    if not key:
        raise HTTPException(status_code=409, detail="Online payment isn't set up for this business")
    number = format_deal_number(deal["deal_number"])
    orders = await rzp.list_orders(deal["tenant_id"], receipt=link["id"])
    if orders is None:
        raise HTTPException(status_code=502, detail="Couldn't start the payment. Try again in a minute.")
    mine = [o for o in orders if _order_deal(o) == deal["id"]]
    paid = [o for o in mine if o.get("status") == "paid"]
    if paid:
        # Paid in another tab whose page never confirmed: record it, and open nothing new.
        for o in paid:
            await _settle_order(db, deal["tenant_id"], deal["id"], o)
        raise HTTPException(status_code=409, detail="This order is already paid")
    order = next((o for o in mine if o.get("status") in _UNPAID_ORDER and int(o.get("amount") or 0) == asked), None)
    if order is None:
        try:
            order = await rzp.create_order(deal["tenant_id"], asked, link["id"],
                                           {"deal_id": deal["id"], "plink_id": link["id"]})
        except Exception as e:
            logger.error(f"Pay page: Razorpay order for deal {deal['id']} failed: {e}")
            raise HTTPException(status_code=502, detail="Couldn't start the payment. Try again in a minute.")
    shown = _shown(db, deal)
    return {"order_id": order["id"], "amount_paise": asked, "key": key, "business": shown["business"],
            "description": number, "prefill": shown["prefill"]}


async def confirm(db, token: str, order_id: str, payment_id: str, background=None) -> dict:
    """Checkout says it paid. Razorpay is asked directly: the payment must be captured (or is
    captured now), belong to this order, and the order must have been made for this deal.
    With `background` (FastAPI's BackgroundTasks) the page answers Paid at once and the slow
    part, recording, receipt, closing the link, runs after; the sweep catches it if that fails."""
    if not _ORDER_ID.match(order_id or "") or not _PAYMENT_ID.match(payment_id or ""):
        raise HTTPException(status_code=400, detail="That payment can't be checked")
    if _is_link_token(token):
        tenant_id, plink_id = _link_target(token)
        return await _link_confirm(db, tenant_id, plink_id, order_id, payment_id, background)
    deal = _deal(db, token)
    tenant_id = deal["tenant_id"]
    payment = await rzp.fetch_payment(payment_id, tenant_id)
    order = await rzp.fetch_order(order_id, tenant_id) if payment else None
    if payment is None or order is None:
        raise HTTPException(status_code=502, detail="Couldn't check the payment yet. Don't pay again: refresh in a minute.")
    notes = order.get("notes") if isinstance(order.get("notes"), dict) else {}
    amount = int(payment.get("amount") or 0)
    if payment.get("order_id") != order_id or notes.get("deal_id") != deal["id"] or amount <= 0:
        logger.warning(f"Pay page: payment {payment_id} / order {order_id} don't belong to deal {deal['id']}")
        raise HTTPException(status_code=409, detail="That payment isn't for this order")
    status = payment.get("status")
    if status == "authorized" and await rzp.capture_payment(payment_id, amount, tenant_id):
        status = "captured"
    if status != "captured":
        raise HTTPException(status_code=409, detail="The payment didn't go through")

    from app.services.deals import _payment_seen
    if _payment_seen(db, tenant_id, payment_id):
        return await page(db, token)  # already recorded (the webhook or the sweep was first)
    if background is None:
        await _finish(db, token, tenant_id, deal["id"], payment_id, amount, notes.get("plink_id"))
        return await page(db, token)
    background.add_task(_finish, db, token, tenant_id, deal["id"], payment_id, amount, notes.get("plink_id"))
    shown = _shown(db, deal)
    balance = max(0, shown["balance_paise"] - amount)
    return {**shown, "paid_paise": shown["paid_paise"] + amount, "balance_paise": balance,
            "state": "paid" if balance == 0 else "part_paid", "amount_paise": 0}


async def _finish(db, token: str, tenant_id: str, deal_id: str, payment_id: str, amount: int,
                  plink_id: str | None) -> None:
    """Record a payment Razorpay confirmed, send the receipt, and close the link once paid in full."""
    from app.routes.intake import settle_deal_payment
    try:
        await settle_deal_payment(tenant_id, deal_id, payment_id, amount)
        deal = _deal(db, token)
        if deal["stage"] == "won" and plink_id:
            # Paid in full: the Razorpay link this order stood in for must not be paid on top. Its
            # "cancelled" notice is ignored for a won order. An order still open after an advance
            # keeps its link: that notice would close an open order (it expires by itself).
            await rzp.cancel_payment_link(plink_id, tenant_id)
    except Exception as e:  # the sweep records it on its next run
        logger.error(f"Pay page: recording payment {payment_id} for deal {deal_id} failed: {e}")


# ── One Razorpay link (a fee part, a form-answers booking, an AI-chat package) ──

def _notes(entity: dict | None) -> dict:
    notes = (entity or {}).get("notes")
    return notes if isinstance(notes, dict) else {}  # Razorpay sends empty notes as []


def _order_link(order: dict) -> str | None:
    return _notes(order).get("plink_id")


async def _link_state(tenant_id: str, plink_id: str) -> tuple[dict, str, int]:
    """(the link, state, amount still asked). A link this page closed after its order was paid
    reads cancelled at Razorpay: its paid order says it was paid."""
    link = await rzp.fetch_payment_link(plink_id, tenant_id)
    if link is None:
        raise HTTPException(status_code=502, detail="Couldn't reach the payment service. Try again in a minute.")
    if link.get("status") == "paid":
        return link, "paid", 0
    asked = int(link.get("amount") or 0) - int(link.get("amount_paid") or 0)
    if link.get("status") in _OPEN_LINK and asked > 0:
        return link, "open", asked
    orders = await rzp.list_orders(tenant_id, receipt=plink_id) or []
    if any(o.get("status") == "paid" and _order_link(o) == plink_id for o in orders):
        return link, "paid", 0
    return link, "expired", 0


def _link_shown(db, tenant_id: str, link: dict) -> dict:
    """The page for one link: its own amount as the one line, the customer's phone as the link has it."""
    notes = _notes(link)
    number, is_booking = "", False
    if notes.get("deal_id"):
        deal = _one(db, "deals", notes["deal_id"], tenant_id, "deal_number")
        number = format_deal_number(deal["deal_number"]) if deal.get("deal_number") else ""
    elif notes.get("booking_id"):
        number, is_booking = str(notes.get("booking_ref") or ""), True
    customer = link.get("customer") if isinstance(link.get("customer"), dict) else {}
    prefill = {k: str(customer[k]) for k in ("contact", "name") if customer.get(k)}
    amount, paid = int(link.get("amount") or 0), int(link.get("amount_paid") or 0)
    return {
        "business": _business(db, tenant_id),
        "number": number,
        "items": [{"name": str(link.get("description") or "Payment"), "qty": 1, "line_total_paise": amount}],
        "total_paise": amount,
        "paid_paise": paid,
        "balance_paise": max(0, amount - paid),
        "is_booking": is_booking,
        "whatsapp": _whatsapp(db, tenant_id),
        "prefill": prefill,
    }


async def _link_page(db, tenant_id: str, plink_id: str) -> dict:
    link, state, asked = await _link_state(tenant_id, plink_id)
    return {**_link_shown(db, tenant_id, link), "state": state, "amount_paise": asked}


async def _link_start(db, tenant_id: str, plink_id: str) -> dict:
    link, state, asked = await _link_state(tenant_id, plink_id)
    if state != "open":
        raise HTTPException(status_code=409, detail="This payment can't be made any more")
    key = rzp.checkout_key(tenant_id)
    if not key:
        raise HTTPException(status_code=409, detail="Online payment isn't set up for this business")
    orders = await rzp.list_orders(tenant_id, receipt=plink_id)
    if orders is None:
        raise HTTPException(status_code=502, detail="Couldn't start the payment. Try again in a minute.")
    mine = [o for o in orders if _order_link(o) == plink_id]
    paid = [o for o in mine if o.get("status") == "paid"]
    if paid:
        for o in paid:
            await _settle_link_order(db, tenant_id, o)
        raise HTTPException(status_code=409, detail="This order is already paid")
    order = next((o for o in mine if o.get("status") in _UNPAID_ORDER and int(o.get("amount") or 0) == asked), None)
    if order is None:
        # The link's own notes go on the order, so its payment lands where the link's would have
        # (the order.paid webhook and the sweep read them too).
        notes = {k: str(v) for k, v in _notes(link).items() if k in _CARRIED_NOTES and v}
        try:
            order = await rzp.create_order(tenant_id, asked, plink_id, {**notes, "plink_id": plink_id})
        except Exception as e:
            logger.error(f"Pay page: Razorpay order for link {plink_id} failed: {e}")
            raise HTTPException(status_code=502, detail="Couldn't start the payment. Try again in a minute.")
    shown = _link_shown(db, tenant_id, link)
    return {"order_id": order["id"], "amount_paise": asked, "key": key, "business": shown["business"],
            "description": shown["number"] or shown["items"][0]["name"], "prefill": shown["prefill"]}


def _booking(db, tenant_id: str, session_id: str | None) -> dict:
    return _one(db, "intake_sessions", session_id, tenant_id, "id, razorpay_payment_id, extra_payment_ids")


def _booking_seen(session: dict, payment_id: str) -> bool:
    return payment_id == session.get("razorpay_payment_id") or payment_id in (session.get("extra_payment_ids") or [])


async def _link_confirm(db, tenant_id: str, plink_id: str, order_id: str, payment_id: str, background) -> dict:
    """As confirm(), for one link: the order must have been made for this link, and the order or
    booking its notes name must be this business's."""
    from app.services.deals import _payment_seen

    payment = await rzp.fetch_payment(payment_id, tenant_id)
    order = await rzp.fetch_order(order_id, tenant_id) if payment else None
    if payment is None or order is None:
        raise HTTPException(status_code=502, detail="Couldn't check the payment yet. Don't pay again: refresh in a minute.")
    notes = _notes(order)
    amount = int(payment.get("amount") or 0)
    deal_id, session_id = notes.get("deal_id"), notes.get("booking_id")
    if payment.get("order_id") != order_id or notes.get("plink_id") != plink_id or amount <= 0:
        logger.warning(f"Pay page: payment {payment_id} / order {order_id} aren't for link {plink_id}")
        raise HTTPException(status_code=409, detail="That payment isn't for this order")
    if deal_id:
        if not _one(db, "deals", deal_id, tenant_id, "id"):
            raise HTTPException(status_code=409, detail="That payment isn't for this order")
    elif not session_id or not _booking(db, tenant_id, session_id):
        raise HTTPException(status_code=409, detail="That payment isn't for this order")
    status = payment.get("status")
    if status == "authorized" and await rzp.capture_payment(payment_id, amount, tenant_id):
        status = "captured"
    if status != "captured":
        raise HTTPException(status_code=409, detail="The payment didn't go through")

    seen = _payment_seen(db, tenant_id, payment_id) if deal_id else _booking_seen(_booking(db, tenant_id, session_id), payment_id)
    if seen:
        return await _link_page(db, tenant_id, plink_id)
    job = (_finish_link, db, tenant_id, plink_id, deal_id, session_id, payment_id, amount, bool(notes.get("fee_plan_id")))
    if background is None:
        await job[0](*job[1:])
        return await _link_page(db, tenant_id, plink_id)
    background.add_task(*job)
    link = await rzp.fetch_payment_link(plink_id, tenant_id) or {"amount": amount, "description": ""}
    shown = _link_shown(db, tenant_id, link)
    balance = max(0, shown["balance_paise"] - amount)
    return {**shown, "paid_paise": shown["paid_paise"] + amount, "balance_paise": balance,
            "state": "paid" if balance == 0 else "part_paid", "amount_paise": 0}


async def _finish_link(db, tenant_id: str, plink_id: str, deal_id: str | None, session_id: str | None,
                       payment_id: str, amount: int, fee_link: bool) -> None:
    """Record a payment Razorpay confirmed for one link, then close the link: its order paid what it
    asked, and it must not be paid on top. A fee link's and a booking's "cancelled" notice is ignored
    by the webhook; a bill's own link is closed only once the bill is won (see _finish)."""
    from app.routes.intake import settle_deal_payment, settle_intake_payment
    try:
        if deal_id:
            await settle_deal_payment(tenant_id, deal_id, payment_id, amount)
            won = (_one(db, "deals", deal_id, tenant_id, "stage").get("stage") == "won")
            close = fee_link or won
        else:
            await settle_intake_payment(session_id, payment_id, amount)
            close = True
        if close:
            await rzp.cancel_payment_link(plink_id, tenant_id)
    except Exception as e:  # the sweep records it on its next run
        logger.error(f"Pay page: recording payment {payment_id} for link {plink_id} failed: {e}")


async def _settle_link_order(db, tenant_id: str, order: dict) -> int:
    """A paid order of one link whose payment may not be recorded: record each captured payment."""
    notes = _notes(order)
    if notes.get("deal_id"):
        if not _one(db, "deals", notes["deal_id"], tenant_id, "id"):
            return 0
        return await _settle_order(db, tenant_id, notes["deal_id"], order)
    session = _booking(db, tenant_id, notes.get("booking_id"))
    if not session:
        return 0
    from app.routes.intake import settle_intake_payment
    done = 0
    for p in await rzp.fetch_order_payments(order["id"], tenant_id) or []:
        amount = int(p.get("amount") or 0)
        if p.get("status") != "captured" or amount <= 0 or not p.get("id") or _booking_seen(session, p["id"]):
            continue
        await settle_intake_payment(session["id"], p["id"], amount)
        done += 1
    return done


def _order_deal(order: dict) -> str | None:
    notes = order.get("notes")
    return notes.get("deal_id") if isinstance(notes, dict) else None


async def _settle_order(db, tenant_id: str, deal_id: str, order: dict) -> int:
    """Record each captured payment of a paid order that isn't recorded yet. Returns how many."""
    from app.routes.intake import settle_deal_payment
    from app.services.deals import _payment_seen

    done = 0
    for p in await rzp.fetch_order_payments(order["id"], tenant_id) or []:
        amount = int(p.get("amount") or 0)
        if p.get("status") != "captured" or amount <= 0 or not p.get("id") or _payment_seen(db, tenant_id, p["id"]):
            continue
        await settle_deal_payment(tenant_id, deal_id, p["id"], amount)
        done += 1
    return done


async def order_may_be_paying(tenant_id: str, plink_id: str) -> bool:
    """Whether an order this pay page made for the link is being paid, or was: a cancelled link
    stops nothing for an order already open in Checkout. True too when Razorpay can't be read."""
    orders = await rzp.list_orders(tenant_id, receipt=plink_id)
    if orders is None:
        return True
    return any(o.get("status") in ("attempted", "paid") for o in orders)


async def sweep_unconfirmed_orders(db=None) -> int:
    """Every few minutes: paid pay-page orders of the last 3 days whose payment was never
    recorded (the customer paid and never came back to the page). Returns how many recorded."""
    from datetime import datetime, timedelta, timezone

    from app.db.supabase import get_supabase

    db = db or get_supabase()
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    rows = (db.table("deals").select("tenant_id").not_.is_("razorpay_payment_link_id", "null")
            .gte("updated_at", week_ago).limit(5000).execute().data or [])
    # Form answers and AI-chat packages keep their link on the booking (intake_sessions).
    rows += (db.table("intake_sessions").select("tenant_id").not_.is_("razorpay_payment_link_id", "null")
             .gte("updated_at", week_ago).limit(5000).execute().data or [])
    try:  # course fee parts: each reminder makes its own link
        rows += (db.table("fee_plan_reminders").select("tenant_id").gte("sent_at", week_ago)
                 .limit(5000).execute().data or [])
    except Exception as e:  # fee plans not set up (migration 330): the rest still runs
        logger.info(f"Pay page sweep: no fee reminders read: {type(e).__name__}")
    since = int(time.time()) - 3 * 86400
    recorded = 0
    for tenant_id in sorted({r["tenant_id"] for r in rows if r.get("tenant_id")}):
        try:
            orders = await rzp.list_orders(tenant_id, since=since) or []
            for o in orders:
                deal_id = _order_deal(o)
                if o.get("status") != "paid" or not str(o.get("receipt") or "").startswith("plink_"):
                    continue
                if _order_link(o) and (_notes(o).get("booking_id") or _notes(o).get("fee_plan_id")):
                    recorded += await _settle_link_order(db, tenant_id, o)
                    continue
                if not deal_id:
                    continue
                owned = db.table("deals").select("id").eq("id", deal_id).eq("tenant_id", tenant_id) \
                    .limit(1).execute().data
                if owned:
                    recorded += await _settle_order(db, tenant_id, deal_id, o)
        except Exception as e:  # one business's trouble never stops the others
            logger.error(f"Pay page sweep failed for tenant {tenant_id}: {e}")
    if recorded:
        logger.info(f"Pay page sweep recorded {recorded} payment(s) nobody confirmed")
    return recorded
