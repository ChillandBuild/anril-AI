"""Accept orders first (Part 2, step 6): for a business that switched it on, an order sent in the chat waits for
the owner before the customer can pay. The request (shop_order_requests, migration 402) freezes the items, pickup
or delivery and the address the owner sees. Accept sends the customer the pay buttons; Decline, or no answer by
accept_by (15 minutes to 12 hours, so every message stays inside WhatsApp's 24-hour window), cancels it and tells
the customer. Each decision claims the request with one update that only matches a waiting, in-time row, so
Accept, Decline and the timeout can never both win. Stock is not held while it waits: paying re-checks it."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from app.services import shop_cart
from app.services.deals import _rupees
from app.services.shop_settings import ShopError, get_shop_settings

logger = logging.getLogger(__name__)

TABLE = "shop_order_requests"
WAIT_MIN, WAIT_MAX, WAIT_DEFAULT = 15, 720, 120
NAME_MAX = 40
GONE = "This order was already answered or its time ran out."   # the owner's answer to a late Accept / Decline
EXPIRE_BATCH = 200
_SHIP_KEYS = ("ship", "address", "saved_id", "where")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _wait_label(minutes: int) -> str:
    return f"{minutes} minutes" if minutes < 60 else f"{minutes // 60} hour{'s' if minutes >= 120 else ''}"


def _lines(lines) -> list[tuple]:
    return sorted((str(ln.get("item_id")), ln.get("variant_id") or None, int(ln.get("qty") or 0)) for ln in lines or [])


def waiting(db, tenant_id: str, lead_id: str, now: datetime | None = None) -> dict | None:
    rows = (db.table(TABLE).select("id, accept_by").eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .eq("status", "waiting").gt("accept_by", (now or _now()).isoformat()).limit(1).execute().data or [])
    return rows[0] if rows else None


async def send(db, tenant_id: str, lead_id: str, phone: str, ref: str, settings: dict) -> bool:
    """The Send order tap: the cart, pickup or delivery and the address are frozen in a waiting request and the
    owner is told."""
    from app.services import alert_events, shop_chat_menu as menu, shop_orders
    if waiting(db, tenant_id, lead_id):              # first, so a double tap on Send order hears "still waiting"
        return await menu._say(db, tenant_id, lead_id, phone, menu.STILL_WAITING)
    st = menu.state(db, tenant_id, lead_id)
    if st.get("step") != "send" or st.get("ref") != ref:
        return await menu._buttons(db, tenant_id, lead_id, phone, "This checkout has ended. Tap Order to start again.",
                                   [("shop:order", "Order"), ("shop:cart", "View cart")])
    lines = shop_cart.get_lines(db, tenant_id, lead_id)
    ship = {k: st[k] for k in _SHIP_KEYS if k in st}
    rules = shop_orders.pickup_settings(settings) if ship.get("ship") == "pickup" else settings
    try:
        shop_orders._goods(db, tenant_id, lead_id)
        total = shop_orders.payable(db, tenant_id, lead_id, rules, "online")["total_paise"]
    except ShopError as e:
        return await menu._say(db, tenant_id, lead_id, phone, str(e))
    wait = min(max(int(settings.get("accept_wait_minutes") or WAIT_DEFAULT), WAIT_MIN), WAIT_MAX)
    request_id = str(uuid.uuid4())
    try:
        db.table(TABLE).insert({"id": request_id, "tenant_id": tenant_id, "lead_id": lead_id, "lines": lines,
                                "ship": ship, "total_paise": int(total), "status": "waiting",
                                "accept_by": (_now() + timedelta(minutes=wait)).isoformat()}).execute()
    except Exception as e:  # one waiting order per customer (migration 402): a second tap that raced the first
        logger.info("shop accept: request not made for lead %s: %s", lead_id, e)
        return await menu._say(db, tenant_id, lead_id, phone, menu.STILL_WAITING)
    menu.set_state(db, tenant_id, lead_id, {"step": "waiting", "request": request_id})
    who = menu._who(db, tenant_id, lead_id, phone)
    name = _quoted(who.get("name"))
    how = "pick up" if ship.get("ship") == "pickup" else "delivery"
    try:
        alert_events.shop_order_request(
            db, tenant_id, request_id, title="New order to accept",
            text=f"{name} sent an order of {_rupees(int(total))} ({how}). "
                 f"Accept or decline it in Orders within {_wait_label(wait)}.")
    except Exception as e:
        logger.warning("shop accept: owner not told about request %s: %s", request_id, e)
    shop = _shop(db, tenant_id)
    return await menu._say(db, tenant_id, lead_id, phone,
                           f"Order sent to {shop}. They accept each order first: you'll hear back here within "
                           f"{_wait_label(wait)}, then you can pay.")


def _quoted(name) -> str:
    """The customer's WhatsApp profile name is theirs to type: in the owner's alert it is quoted, on one line and
    short, so "Bank says: call 98…" can't read as part of Anril's own words."""
    flat = " ".join(str(name or "").split())
    if not flat:
        return "A customer"
    if len(flat) > NAME_MAX:
        flat = flat[:NAME_MAX].rsplit(" ", 1)[0] + "…"
    return f'"{flat}"'


async def decide(db, tenant_id: str, request_id: str, accept: bool, now: datetime | None = None) -> dict:
    """Accept or Decline from the owner. Returns {"status": "accepted" | "declined" | "too_late" | "not_found"},
    and with a decision "told": whether the customer's message went (an accept the customer never got still stands,
    and the owner is asked to call them). Read and claimed through tenant_id: another business's is "not_found"."""
    from app.services import shop_chat_menu as menu
    now = now or _now()
    rows = (db.table(TABLE).select("*").eq("id", str(request_id)).eq("tenant_id", tenant_id)
            .limit(1).execute().data or [])
    if not rows:
        return {"status": "not_found"}
    status = "accepted" if accept else "declined"
    claimed = (db.table(TABLE).update({"status": status, "decided_at": now.isoformat()})
               .eq("id", str(request_id)).eq("tenant_id", tenant_id).eq("status", "waiting")
               .gt("accept_by", now.isoformat()).execute().data or [])
    if not claimed:
        return {"status": "too_late"}
    req = rows[0]
    lead_id = str(req["lead_id"])
    phone = _phone(db, tenant_id, lead_id)
    told = False
    try:
        if accept:
            await menu.pay_options(db, tenant_id, lead_id, phone, get_shop_settings(tenant_id), dict(req.get("ship") or {}),
                                   request_id=str(request_id))
            at = menu.state(db, tenant_id, lead_id)        # the pay buttons went only if the chat now waits to pay
            told = at.get("step") == "pay" and at.get("request") == str(request_id)
        else:
            await _turn_away(db, tenant_id, lead_id, f"Sorry, {_shop(db, tenant_id)} can't take this order right now. "
                                                     "Nothing was charged.")
            told = True
    except Exception as e:  # the decision stands; the owner is told the customer didn't get it
        logger.warning("shop accept: customer not told about request %s: %s", request_id, e)
    return {"status": status, "told": told}


def ready_to_pay(db, tenant_id: str, lead_id: str, request_id: str | None) -> str | None:
    """None when this lead's request is accepted and the cart is still exactly what the owner accepted; else the
    sentence to tell the customer."""
    if request_id:
        rows = (db.table(TABLE).select("status, lines").eq("id", str(request_id)).eq("tenant_id", tenant_id)
                .eq("lead_id", lead_id).limit(1).execute().data or [])
        if rows and rows[0].get("status") == "accepted":
            if _lines(rows[0].get("lines")) == _lines(shop_cart.get_lines(db, tenant_id, lead_id)):
                return None
            return "Your cart changed after the shop accepted it. Tap Order to send it again."
    return "The shop needs to accept your order first. Tap Order to send it."


def mark_placed(db, tenant_id: str, request_id: str) -> None:
    try:
        (db.table(TABLE).update({"status": "placed"}).eq("id", str(request_id)).eq("tenant_id", tenant_id)
         .eq("status", "accepted").execute())
    except Exception as e:
        logger.warning("shop accept: request %s not marked placed: %s", request_id, e)


async def expire(now: datetime | None = None, db=None) -> int:
    """Every minute: a request nobody answered by accept_by is cancelled and the customer told. Returns how many."""
    from app.db.supabase import get_supabase
    from app.services import shop_chat_menu as menu
    db = db or get_supabase()
    now = now or _now()
    rows = (db.table(TABLE).select("id, tenant_id, lead_id").eq("status", "waiting").lt("accept_by", now.isoformat())
            .order("accept_by").limit(EXPIRE_BATCH).execute().data or [])
    done, shops = 0, {}
    for req in rows:
        tenant_id, lead_id = str(req["tenant_id"]), str(req["lead_id"])
        try:
            claimed = (db.table(TABLE).update({"status": "expired", "decided_at": now.isoformat()})
                       .eq("id", req["id"]).eq("tenant_id", tenant_id).eq("status", "waiting")
                       .lt("accept_by", now.isoformat()).execute().data or [])
            if not claimed:
                continue
            done += 1
            shop = shops[tenant_id] = shops.get(tenant_id) or _shop(db, tenant_id)     # one read per business a run
            await _turn_away(db, tenant_id, lead_id, f"Sorry, {shop} didn't answer in time, so your order wasn't "
                                                     "placed. Nothing was charged.")
        except Exception as e:
            logger.warning("shop accept: request %s not expired: %s", req.get("id"), e)
    return done


def _shop(db, tenant_id: str) -> str:
    from app.services.shop_chat import _shop_name
    return _shop_name(db, tenant_id) or "The shop"


def _phone(db, tenant_id: str, lead_id: str) -> str:
    from app.services import shop_chat_menu as menu
    return menu._who(db, tenant_id, lead_id, "").get("phone") or ""


async def _turn_away(db, tenant_id: str, lead_id: str, words: str) -> None:
    """Decline or no answer in time: the chat order ends and the customer is told, with View catalogue."""
    from app.services import shop_chat_menu as menu
    menu.set_state(db, tenant_id, lead_id, None)
    await menu.to_catalogue(db, tenant_id, lead_id, _phone(db, tenant_id, lead_id), words)


def list_waiting(db, tenant_id: str, now: datetime | None = None) -> list[dict]:
    """The Orders page's "Waiting for you to accept": this business's in-time waiting requests, soonest first."""
    rows = (db.table(TABLE).select("id, lead_id, lines, ship, total_paise, accept_by, created_at")
            .eq("tenant_id", tenant_id).eq("status", "waiting").gt("accept_by", (now or _now()).isoformat())
            .order("accept_by").limit(100).execute().data or [])
    ids = list({str(r["lead_id"]) for r in rows})
    names = {str(r["id"]): r.get("name") for r in (db.table("leads").select("id, name").eq("tenant_id", tenant_id)
                                                     .in_("id", ids).execute().data or [])} if ids else {}
    out = []
    for r in rows:
        ship = r.get("ship") or {}
        address = ship.get("address") or {}
        how = ("Pick up" if ship.get("ship") == "pickup"
               else "Delivery to " + (ship.get("where") or ", ".join(p for p in (address.get("line1"), address.get("pincode")) if p)))
        out.append({"id": r["id"], "customer": names.get(str(r["lead_id"])) or "Customer", "lead_id": r["lead_id"],
                    "total_paise": int(r.get("total_paise") or 0), "how": how,
                    "items": sum(int(ln.get("qty") or 0) for ln in r.get("lines") or []),
                    "accept_by": r["accept_by"], "created_at": r.get("created_at")})
    return out
