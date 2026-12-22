"""The next visit, saved on the booking the customer came for (migration 417).

Either only a date (bookings.next_visit_on: "come back around 12 Jan") or a real booking with a time
(bookings.next_booking_id), never both. It shows on the bill of that booking's order. A date gets its reminder
from the journey start "Their next visit is tomorrow" (journey_starts.scan_next_visits); a real booking gets the
normal booking reminder. A linked booking is always read as it is now: moved = its new time, cancelled or
didn't come = no next visit.
"""
import logging
from datetime import date, timedelta

from app.services import bookings as bk
from app.services.booking_setup import BookingError

logger = logging.getLogger(__name__)

MAX_DAYS = 400
GONE = ("cancelled", "no_show")
PAGE = 100   # ids per in_() filter: PostgREST puts the list in the URL


# ── reading ──────────────────────────────────────────────────────

def day_text(day: date) -> str:
    """'Tue 12 Jan', as in bookings.when_text."""
    return bk.when_text(bk.day_start(day)).split(",")[0]


def _of_date(value) -> dict:
    day = date.fromisoformat(str(value)[:10])
    return {"date": day.isoformat(), "start_at": None, "booking_id": None, "text": day_text(day)}


def _of_linked(linked: dict | None) -> dict | None:
    if not linked or linked.get("status") in GONE:
        return None
    start = bk.parse_ts(linked["start_at"])
    return {"date": bk.ist_date(start).isoformat(), "start_at": linked["start_at"], "booking_id": linked["id"],
            "text": bk.when_text(start)}


def _linked(db, tenant_id: str, ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(ids), PAGE):
        for r in (db.table("bookings").select("id, start_at, status").eq("tenant_id", tenant_id)
                  .in_("id", ids[i:i + PAGE]).execute().data or []):
            out[str(r["id"])] = r
    return out


def of_many(db, tenant_id: str, rows: list[dict]) -> dict[str, dict | None]:
    """{booking id: its next visit or None}, with one lookup for every linked booking. A next visit is
    {date, start_at, booking_id, text}: start_at and booking_id only for a real booking; text is what the
    customer reads."""
    came = [r for r in rows if r.get("status") == "came"]
    ids = list(dict.fromkeys(str(r["next_booking_id"]) for r in came if r.get("next_booking_id")))
    linked = _linked(db, tenant_id, ids) if ids else {}
    out: dict[str, dict | None] = {}
    for r in came:
        if r.get("next_booking_id"):
            out[r["id"]] = _of_linked(linked.get(str(r["next_booking_id"])))
        elif r.get("next_visit_on"):
            out[r["id"]] = _of_date(r["next_visit_on"])
    return out


def of_booking(db, tenant_id: str, booking: dict) -> dict | None:
    return of_many(db, tenant_id, [booking]).get(booking["id"])


def booking_of_order(db, tenant_id: str, deal_id: str) -> dict | None:
    """The booking this order belongs to. Never by phone: a family shares one number."""
    rows = (db.table("bookings").select("*").eq("tenant_id", tenant_id).eq("deal_id", str(deal_id)).limit(1)
            .execute().data or [])
    return rows[0] if rows else None


def bill_text(db, tenant_id: str, deal: dict) -> str | None:
    """The line on this order's bill. Not on a quote or a cancelled bill. Never raises: a bill always opens."""
    if deal.get("stage") in ("lost", "quoted"):
        return None
    try:
        booking = booking_of_order(db, tenant_id, deal["id"])
        found = of_booking(db, tenant_id, booking) if booking else None
        return found["text"] if found else None
    except Exception as e:  # noqa: BLE001
        logger.warning("next visit of bill %s not read: %s", deal.get("id"), e)
        return None


def replaced(visit: dict, day: str, others: list[dict], now) -> bool:
    """Whether one of the customer's other bookings makes the reminder of this next visit (`day`, YYYY-MM-DD) wrong:
    - they came again since for the same service (told "22 Dec", came on the 14th);
    - the same service is booked for a coming day, so that booking is the next visit;
    - they come for something else by that day anyway, and that booking has its own reminder.
    A haircut booked for February says nothing about tomorrow's facial. An unknown service counts as the same."""
    came_for, seen = visit.get("service_id"), visit.get("start_at")
    for other in others:
        if str(other["id"]) == str(visit["id"]) or not other.get("start_at"):
            continue
        service = other.get("service_id")
        same = not came_for or not service or str(service) == str(came_for)
        start = bk.parse_ts(other["start_at"])
        if other["status"] == "came":
            if same and seen and start > bk.parse_ts(seen):
                return True
        elif start > now and (same or bk.ist_date(start).isoformat() <= day):
            return True
    return False


# ── saving ───────────────────────────────────────────────────────

def _check_date(value: str) -> str:
    day = bk.parse_day(value)
    today = bk.ist_date(bk._now())
    if not today < day <= today + timedelta(days=MAX_DAYS):
        raise BookingError(f"Pick a date from tomorrow up to {MAX_DAYS} days ahead")
    return day.isoformat()


def _check_booking(db, tenant_id: str, booking: dict, next_id: str) -> str:
    if str(next_id) == str(booking["id"]):
        raise BookingError("Pick another booking: this is the visit they came for")
    nxt = bk.get_booking(db, tenant_id, next_id)          # another business's booking is "not found"
    same_lead = bool(booking.get("lead_id")) and str(nxt.get("lead_id")) == str(booking["lead_id"])
    same_phone = bool(booking.get("phone")) and nxt.get("phone") == booking["phone"]
    if not (same_lead or same_phone):
        raise BookingError("That booking is for another customer")
    if nxt["status"] not in ("held", "booked"):
        raise BookingError(f"That booking is already {nxt['status'].replace('_', ' ')}, so it can't be the next visit")
    if bk.parse_ts(nxt["start_at"]) <= bk._now():
        raise BookingError("That booking's time has already passed")
    return nxt["id"]


def save(db, tenant_id: str, booking_id: str, on: str | None, next_id: str | None) -> dict | None:
    """Save a date OR a booking as the next visit (one replaces the other); neither clears it. Returns it."""
    if on is not None and next_id is not None:
        raise BookingError("Pick a date or a booking, not both")
    booking = bk.get_booking(db, tenant_id, booking_id)
    if booking["status"] != "came":
        raise BookingError("Mark the booking as Came first, then save the next visit")
    patch = {"next_visit_on": _check_date(on) if on is not None else None,
             "next_booking_id": _check_booking(db, tenant_id, booking, next_id) if next_id is not None else None,
             "updated_at": bk.iso(bk._now())}
    bk._transition(db, tenant_id, booking_id, ("came",), patch)
    return of_booking(db, tenant_id, {**booking, **patch})
