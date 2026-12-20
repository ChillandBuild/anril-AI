"""Where the newer journey starts come from (docs/plans/journeys-more-starts.md, D4; migration 410).

The booking starts (Came, Didn't come) are called from services/bookings.py. These are the rest:
- on_paid: deals.mark_won, after its claim (a booking advance -> booking_paid, else order_paid);
- on_delivered: orders.move_delivery, action delivered;
- on_date_moved: orders.change_ready_by, only when staff move the date later;
- on_item_asked: staff adding an item to Interested in, and the AI showing one the customer's own message
  asked about (named it, or asked the price) - not the AI's own suggestions;
- scan_carts / scan_birthdays: the every-10-minutes job (queue/tasks.py).
Every function returns how many runs started and never raises: a journey problem must never stop a payment,
a delivery or a reply. Each run carries its own details for its steps to say; the editor lists the same keys per start
(frontend journeysLogic.ts DETAIL_FIELDS), so a key added here goes there too.
"""
import functools
import logging
import re
from datetime import date, datetime, timedelta

from app.services import journey_runs as jr
from app.services.booking_messages import IST, when_text

logger = logging.getLogger(__name__)

CART_IDLE = timedelta(hours=1)        # a cart untouched this long, with no order since, counts as left
CART_LOOKBACK = timedelta(hours=4)    # older carts are not picked up: switching the journey on, or a missed scan,
                                      # never messages a day's worth of old carts
BIRTHDAY_HOUR = 10                    # birthday runs start from 10:00 AM India time on the day
PAGE = 100   # ids per in_() filter: PostgREST puts the list in the URL


def _safe(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:  # noqa: BLE001 - see the module docstring
            logger.exception("journeys: %s failed", fn.__name__)
            return 0
    return wrapper


def _start(db, tenant_id: str, lead_id, trigger: str, ref_id=None, **kw) -> int:
    return jr.start_for_event(db, tenant_id, str(lead_id) if lead_id else None, trigger,
                              str(ref_id) if ref_id else None, **kw)


def _day_words(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b}"


def _any_enabled(db, tenant_id: str, *triggers: str) -> bool:
    """Whether this business has a journey switched on with one of these starts: most don't, so the hooks on
    payments, deliveries and bookings skip their lookups."""
    return bool(db.table("journeys").select("id").eq("tenant_id", tenant_id).in_("trigger", list(triggers))
                .eq("enabled", True).limit(1).execute().data)


def _enabled_tenants(db, trigger: str) -> dict[str, list[str]]:
    """{tenant: [journey ids]} for the enabled journeys with this start."""
    out: dict[str, list[str]] = {}
    for j in (db.table("journeys").select("id, tenant_id").eq("trigger", trigger).eq("enabled", True)
              .execute().data or []):
        out.setdefault(str(j["tenant_id"]), []).append(str(j["id"]))
    return out


def _started_keys(db, journey_ids: list[str], lead_ids: list[str]) -> set[tuple[str, str]]:
    """(lead, ref_key) pairs already started in these journeys, so a scan doesn't try them again."""
    out: set[tuple[str, str]] = set()
    for i in range(0, len(lead_ids) if journey_ids else 0, PAGE):
        rows = (db.table("journey_runs").select("lead_id, ref_key").in_("journey_id", journey_ids)
                .in_("lead_id", lead_ids[i:i + PAGE]).execute().data or [])
        out |= {(str(r["lead_id"]), r.get("ref_key") or "") for r in rows}
    return out


def _live_leads(db, tenant_id: str, lead_ids: list[str]) -> set[str]:
    """Of these, the customers not deleted (a deleted customer gets no journey)."""
    live: set[str] = set()
    for i in range(0, len(lead_ids), PAGE):
        live |= {str(r["id"]) for r in (db.table("leads").select("id").eq("tenant_id", tenant_id)
                                         .in_("id", lead_ids[i:i + PAGE]).is_("deleted_at", "null")
                                         .execute().data or [])}
    return live


def _service_name(db, tenant_id: str, service_id) -> str:
    if not service_id:
        return ""
    rows = (db.table("booking_services").select("name").eq("tenant_id", tenant_id).eq("id", str(service_id))
            .limit(1).execute().data or [])
    return (rows[0].get("name") if rows else "") or ""


# ── bookings, orders and payments ────────────────────────────────

@_safe
def on_booking(db, tenant_id: str, booking: dict, trigger: str) -> int:
    """Marked Came / Didn't come (services/bookings.py). One run per journey and booking."""
    if not _any_enabled(db, tenant_id, trigger):
        return 0
    return _start(db, tenant_id, booking.get("lead_id"), trigger, booking["id"], service_id=booking.get("service_id"),
                  context={"service": _service_name(db, tenant_id, booking.get("service_id"))})


def _booking_paid(db, tenant_id: str, deal: dict) -> int | None:
    """"A booking advance is paid" for the booking this order belongs to; None when it is no booking's. Only
    before the visit: money taken at or after it is no advance (and a booking's order is never "an order is paid")."""
    booking = (db.table("bookings").select("id, lead_id, service_id, start_at, status").eq("tenant_id", tenant_id)
               .eq("deal_id", deal["id"]).limit(1).execute().data or [])
    if not booking:
        return None
    b = booking[0]
    starts = jr._ts(b.get("start_at"))
    if b.get("status") not in ("held", "booked") or not starts or starts <= jr.utcnow():
        return 0
    context = {"service": _service_name(db, tenant_id, b.get("service_id")), "when": when_text(b.get("start_at"))}
    return _start(db, tenant_id, b.get("lead_id") or deal.get("lead_id"), "booking_paid", b["id"],
                  service_id=b.get("service_id"), context=context)


@_safe
def on_part_paid(db, tenant_id: str, deal: dict) -> int:
    """Part of an order paid (deals.record_payment): only a booking's advance starts anything. Paying the rest
    later reaches on_paid, where the booking's once-only key starts nothing new."""
    if not _any_enabled(db, tenant_id, "booking_paid"):
        return 0
    return _booking_paid(db, tenant_id, deal) or 0


@_safe
def on_paid(db, tenant_id: str, deal: dict) -> int:
    from app.services import deals
    if not _any_enabled(db, tenant_id, "booking_paid", "order_paid"):
        return 0
    started = _booking_paid(db, tenant_id, deal)
    if started is not None:
        return started
    context = {"order_number": deals.order_code(deal), "amount": deals._rupees(int(deal.get("total_paise") or 0))}
    return _start(db, tenant_id, deal.get("lead_id"), "order_paid", deal["id"], context=context)


@_safe
def on_delivered(db, tenant_id: str, deal: dict) -> int:
    from app.services import deals
    if not _any_enabled(db, tenant_id, "order_delivered"):
        return 0
    return _start(db, tenant_id, deal.get("lead_id"), "order_delivered", deal["id"],
                  context={"order_number": deals.order_code(deal)})


@_safe
def on_date_moved(db, tenant_id: str, deal: dict, new_date: date) -> int:
    from app.services import deals
    return _start(db, tenant_id, deal.get("lead_id"), "order_date_moved", deal["id"],
                  ref_key=f"date:{new_date.isoformat()}", replace_running=True,
                  context={"order_number": deals.order_code(deal), "new_date": _day_words(new_date)})


# ── item asks ────────────────────────────────────────────────────

@_safe
def on_item_asked(db, tenant_id: str, lead_id: str, item_id: str) -> int:
    """One run per item a day, and none while this customer is already in the journey. Never touches the
    customer's Interested in: that list is the team's."""
    from app.services import deals
    item = (db.table("catalog_items").select("id, name, price_paise").eq("tenant_id", tenant_id)
            .eq("id", str(item_id)).limit(1).execute().data or [])
    if not item or not lead_id:
        return 0
    price = item[0].get("price_paise")
    context = {"item": item[0].get("name") or "", "price": deals._rupees(int(price)) if price is not None else ""}
    day = jr.utcnow().astimezone(IST).date().isoformat()
    return _start(db, tenant_id, lead_id, "item_asked", ref_key=f"item:{item_id}:{day}", context=context,
                  once_while_running=True)


# Asking the price, in English, Tanglish and Tamil.
_PRICE_WORDS = re.compile(r"\b(price|prices|rate|rates|cost|how much|evlo|evvalavu|evlavu|vilai|amount)\b|விலை|எவ்வளவு|ரேட்",
                          re.IGNORECASE)
_PLAIN_WORDS = {"with", "pack", "size", "free", "combo", "item", "pure", "colour", "color", "design", "style",
                "best", "full", "half", "plain", "small", "large", "medium", "black", "white"}


def _asked(message: str, name: str) -> bool:
    """The customer's message names the item (a word of its name, 4+ letters) or asks the price."""
    text = (message or "").lower()
    if _PRICE_WORDS.search(text):
        return True
    words = [w for w in re.findall(r"[a-z]+", (name or "").lower()) if len(w) >= 4 and w not in _PLAIN_WORDS]
    return any(w in text for w in words)


@_safe
def on_items_shown(db, tenant_id: str, lead_id: str, item_ids, message: str | None) -> int:
    """The catalogue items the AI showed in its reply (ai_reply), counted only when the customer's own message
    asked about them: an item the AI suggested on its own is not an ask."""
    ids = list(dict.fromkeys(str(i) for i in (item_ids or [])))
    if not ids or not lead_id:
        return 0
    names = {str(r["id"]): r.get("name") or "" for r in (db.table("catalog_items").select("id, name")
             .eq("tenant_id", tenant_id).in_("id", ids).execute().data or [])}
    return sum(on_item_asked(db, tenant_id, lead_id, i) for i in ids if i in names and _asked(message or "", names[i]))


# ── the every-10-minutes scans ───────────────────────────────────

def _cart_link(db, tenant_id: str, lead_id: str) -> str:
    from app.services import shop_links
    return shop_links.shop_url(shop_links.issue_token(db, tenant_id, lead_id))


@_safe
def scan_carts(db, now: datetime) -> int:
    tenants = _enabled_tenants(db, "cart_left")
    if not tenants:
        return 0
    carts: list[dict] = []
    while True:                              # paged: one answer is capped at the database's row limit
        page = (db.table("shop_carts").select("tenant_id, lead_id, lines, updated_at").in_("tenant_id", list(tenants))
                .lte("updated_at", jr._iso(now - CART_IDLE)).gte("updated_at", jr._iso(now - CART_LOOKBACK))
                .order("tenant_id").order("lead_id")          # the table's key (it has no id column)
                .range(len(carts), len(carts) + PAGE - 1).execute().data or [])
        carts += page
        if len(page) < PAGE:
            break
    carts = [c for c in carts if c.get("lines") and c.get("lead_id")]
    started = 0
    for tenant_id, journey_ids in tenants.items():
        live = _live_leads(db, tenant_id, list({str(c["lead_id"]) for c in carts if str(c["tenant_id"]) == tenant_id}))
        mine = [c for c in carts if str(c["tenant_id"]) == tenant_id and str(c["lead_id"]) in live]
        done = _started_keys(db, journey_ids, [str(c["lead_id"]) for c in mine])
        for c in mine:
            lead_id, key = str(c["lead_id"]), f"cart:{c['updated_at']}"
            if (lead_id, key) in done:
                continue
            if (db.table("deals").select("id").eq("tenant_id", tenant_id).eq("lead_id", lead_id)
                    .gt("created_at", c["updated_at"]).limit(1).execute().data):
                continue                     # they ordered after touching the cart
            items = sum(int(line.get("qty") or 1) for line in c["lines"])
            started += _start(db, tenant_id, lead_id, "cart_left", ref_key=key, once_while_running=True,
                              context={"cart_link": _cart_link(db, tenant_id, lead_id), "items": str(items)})
    return started


def _birthday_codes(day: date) -> list[int]:
    codes = [day.month * 100 + day.day]
    if (day.month, day.day) == (2, 28):
        try:
            date(day.year, 2, 29)
        except ValueError:                  # not a leap year: 29 Feb birthdays are today
            codes.append(229)
    return codes


@_safe
def scan_birthdays(db, now: datetime) -> int:
    local = now.astimezone(IST)
    if local.hour < BIRTHDAY_HOUR:
        return 0
    tenants = _enabled_tenants(db, "birthday")
    if not tenants:
        return 0
    key = f"birthday:{local.year}"
    started = 0
    for tenant_id, journey_ids in tenants.items():
        offset = 0
        while True:
            leads = (db.table("leads").select("id").eq("tenant_id", tenant_id).is_("deleted_at", "null")
                     .in_("birthday_mmdd", _birthday_codes(local.date())).order("id")
                     .range(offset, offset + PAGE - 1).execute().data or [])
            done = _started_keys(db, journey_ids, [str(l["id"]) for l in leads])
            for l in leads:
                if (str(l["id"]), key) not in done:
                    started += _start(db, tenant_id, l["id"], "birthday", ref_key=key)
            if len(leads) < PAGE:
                break
            offset += PAGE
    return started


def run_scans(db=None, now: datetime | None = None) -> int:
    """The job (queue/tasks.py journey-starts): both scans. Returns how many runs started."""
    if db is None:
        from app.db.supabase import get_supabase
        db = get_supabase()
    now = now or jr.utcnow()
    return scan_carts(db, now) + scan_birthdays(db, now)
