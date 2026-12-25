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
tenant's credentials: the browser's word that it paid changes nothing."""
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
    from app.routes.inbound_leads import _primary_whatsapp_number
    from app.services.business_details import get_business_details

    tenant_id = deal["tenant_id"]
    business = get_business_details(tenant_id, db).get("legal_name") or ""
    if not business:
        rows = db.table("tenants").select("name").eq("id", tenant_id).limit(1).execute().data or []
        business = (rows[0].get("name") if rows else "") or ""
    items = db.table("deal_items").select("name, qty, line_total_paise").eq("deal_id", deal["id"]) \
        .eq("tenant_id", tenant_id).execute().data or []
    lead = _one(db, "leads", deal.get("lead_id"), tenant_id, "name, phone")
    prefill = {"contact": lead["phone"]} if lead.get("phone") else {}
    if lead.get("name"):
        prefill["name"] = lead["name"]
    booked = db.table("bookings").select("id").eq("tenant_id", tenant_id).eq("deal_id", deal["id"]) \
        .limit(1).execute().data or []
    number = "".join(ch for ch in str(_primary_whatsapp_number(db, tenant_id) or "") if ch.isdigit())
    return {
        "business": business,
        "number": format_deal_number(deal["deal_number"]),
        "items": [{"name": i.get("name") or "", "qty": i.get("qty") or 1,
                   "line_total_paise": int(i.get("line_total_paise") or 0)} for i in items],
        "total_paise": int(deal.get("total_paise") or 0),
        "paid_paise": int(deal.get("paid_paise") or 0),
        "balance_paise": balance_paise(deal),
        "is_booking": bool(booked),
        "whatsapp": number or None,
        "prefill": prefill,
    }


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
    deal = _deal(db, token)
    state, asked, _link = await _state(deal)
    return {**_shown(db, deal), "state": state, "amount_paise": asked}


async def start(db, token: str) -> dict:
    """The customer tapped Pay: a Razorpay order for what the link still asks, and what
    Checkout needs to open on it."""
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
    since = int(time.time()) - 3 * 86400
    recorded = 0
    for tenant_id in sorted({r["tenant_id"] for r in rows if r.get("tenant_id")}):
        try:
            orders = await rzp.list_orders(tenant_id, since=since) or []
            for o in orders:
                deal_id = _order_deal(o)
                if o.get("status") != "paid" or not deal_id or not str(o.get("receipt") or "").startswith("plink_"):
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
