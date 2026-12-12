"""Bookings: see a day, move, cancel, close a day. The customer's message is the Bookings page's own."""
import asyncio
from datetime import date, datetime, timedelta

from app.owner_wa.actions.base import Action, Ask, Done, Owner, Refused, Step, find, plain, text_param
from app.owner_wa.links import digits
from app.owner_wa.send import Say
from app.services.reports_common import IST, today_ist

LOOK_AHEAD = 60


def the_day(args: dict, key: str = "day") -> date:
    raw = str(args.get(key) or "").strip()
    try:
        return date.fromisoformat(raw[:10]) if raw else today_ist()
    except ValueError:
        raise Ask("Which day? For example: tomorrow, or 18 December.")


def day_text(d: date) -> str:
    gap = (d - today_ist()).days
    return {0: "today", 1: "tomorrow"}.get(gap, f"{d:%a} {d.day} {d:%b}")


def _when(booking: dict) -> str:
    from app.services.booking_messages import when_text
    return when_text(booking["start_at"])


def _who(booking: dict) -> str:
    return booking.get("customer_name") or booking.get("phone") or "A customer"


async def day_bookings(o: Owner, args: dict) -> Say:
    from app.services import bookings

    def read() -> Say:
        day = the_day(args)
        rows = [b for b in bookings.bookings_on(o.db, o.tenant_id, day, day) if b["status"] in ("booked", "came")]
        if not rows:
            return Say(f"No bookings {'on ' if day_text(day)[0].isupper() else ''}{day_text(day)}.")
        services = bookings.service_map(o.db, o.tenant_id)
        lines = [f"{_when(b).split(', ')[-1]} · {_who(b)} · {(services.get(b['service_id']) or {}).get('name') or 'Booking'}"
                 for b in rows[:30]]
        more = f"\n…and {len(rows) - 30} more in Bookings." if len(rows) > 30 else ""
        return Say(f"{len(rows)} booking{'s' if len(rows) != 1 else ''} {day_text(day)}:\n" + "\n".join(lines) + more)
    return await asyncio.to_thread(read)


def find_booking(o: Owner, args: dict) -> dict:
    """The customer's coming booking, by name or phone; on one day when the owner said one."""
    from app.services import bookings
    first = the_day(args) if args.get("day") else today_ist()
    last = first if args.get("day") else first + timedelta(days=LOOK_AHEAD)
    rows = bookings.bookings_on(o.db, o.tenant_id, first, last, statuses=("held", "booked"))
    wanted = str(args.get("customer") or "")
    number = digits(wanted)
    if len(number) >= 4 and not wanted.startswith("id:") and not plain(wanted).strip("0123456789 "):
        rows = [b for b in rows if number[-10:] in digits(b.get("phone"))]
        if len(rows) == 1:
            return rows[0]
        wanted = _who(rows[0]) if rows else wanted
    return find(rows, wanted, what="booking", param="customer", name=_who, detail=_when)


def prepare_move(o: Owner, args: dict) -> Step:
    from app.services.booking_messages import when_text
    booking = find_booking(o, args)
    try:
        hour, minute = (int(x) for x in str(args.get("new_time") or "").split(":")[:2])
        day = the_day(args, "new_day") if args.get("new_day") else date.fromisoformat(str(booking["booking_date"])[:10])
        start = datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)
    except ValueError:
        raise Ask(f"Which new time for {_who(booking)}? For example: tomorrow 5 pm.")
    if start <= datetime.now(IST):
        raise Refused("That time has already passed.")
    return Step({"booking_id": booking["id"], "who": _who(booking), "was": booking["start_at"], "to": start.isoformat()},
                f"{_who(booking)}'s booking: {_when(booking)} → {when_text(start.isoformat())}. They get a WhatsApp message.")


async def _unchanged(o: Owner, p: dict) -> None:
    from app.services import bookings
    now = await asyncio.to_thread(bookings.get_booking, o.db, o.tenant_id, p["booking_id"])
    if now["start_at"] != p["was"]:
        raise Refused(f"{p['who']}'s booking was moved in the meantime. Please check it first.")


async def run_move(o: Owner, p: dict) -> Done:
    from app.services import bookings
    from app.services.booking_messages import when_text
    await _unchanged(o, p)
    await bookings.move_booking(o.db, o.tenant_id, p["booking_id"], p["to"])
    return Done(f"{p['who']}'s booking is now {when_text(p['to'])}.")


def prepare_cancel(o: Owner, args: dict) -> Step:
    booking = find_booking(o, args)
    reason = (args.get("reason") or "").strip()[:200]
    return Step({"booking_id": booking["id"], "who": _who(booking), "was": booking["start_at"], "reason": reason or None},
                f"Cancel {_who(booking)}'s booking on {_when(booking)}" + (f". Reason: {reason}" if reason else "")
                + ". They get a WhatsApp message.")


async def run_cancel(o: Owner, p: dict) -> Done:
    from app.services import bookings
    await _unchanged(o, p)
    await bookings.cancel_booking(o.db, o.tenant_id, p["booking_id"], reason=p["reason"])
    return Done(f"{p['who']}'s booking is cancelled.")


def prepare_close(o: Owner, args: dict) -> Step:
    from app.services import booking_setup, bookings
    day = the_day(args)
    if day < today_ist():
        raise Refused("That day has already passed.")
    people = booking_setup.list_resources(o.db, o.tenant_id, active_only=True)
    if not people:
        raise Refused("Your bookings have no columns set up yet.")
    if (args.get("person") or "").strip():
        people = [find(people, args["person"], what="column", param="person", name=lambda r: r.get("name") or "")]
    busy = bookings.bookings_on(o.db, o.tenant_id, day, day, [r["id"] for r in people], ("held", "booked"))
    names = ", ".join(r.get("name") or "" for r in people)
    warn = (f"\n⚠️ {len(busy)} booking{'s' if len(busy) != 1 else ''} already that day stay{'s' if len(busy) == 1 else ''}: "
            "move or cancel them yourself.") if busy else ""
    return Step({"day": day.isoformat(), "resource_ids": [r["id"] for r in people]},
                f"No new bookings {day_text(day)} for {names}.{warn}")


async def run_close(o: Owner, p: dict) -> Done:
    from app.services import booking_setup

    def close() -> list[str]:
        made: list[str] = []
        try:
            for r in p["resource_ids"]:
                made.append(booking_setup.add_leave(o.db, o.tenant_id, r, {"from_date": p["day"], "note": "Closed from WhatsApp"},
                                                    o.user_id)["id"])
        except Exception:                               # all of them or none: half a closed day helps nobody
            for leave_id in made:
                booking_setup.delete_leave(o.db, o.tenant_id, leave_id)
            raise
        return made
    ids = await asyncio.to_thread(close)
    return Done(f"Closed for new bookings {day_text(date.fromisoformat(p['day']))}.",
                [{"name": "reopen_day", "params": {"leave_ids": ids}}])


async def run_reopen_day(o: Owner, p: dict) -> Done:
    from app.services import booking_setup
    for leave_id in p["leave_ids"]:
        await asyncio.to_thread(booking_setup.delete_leave, o.db, o.tenant_id, leave_id)
    return Done("That day is open for bookings again.")


DAY = "as YYYY-MM-DD, worked out from today's date"
WHO = text_param("The customer's name or phone number")

ACTIONS = [
    Action("day_bookings", "List the bookings on one day.", day_bookings, params={"day": text_param(f"The day {DAY}")},
           part="bookings"),
    Action("move_booking", "Move a customer's booking to another time. The customer is told.", run_move, prepare_move,
           {"customer": WHO, "day": text_param(f"The day it is on now, only if said, {DAY}"),
            "new_day": text_param(f"The new day, only if it changes, {DAY}"), "new_time": text_param("The new time as 24-hour HH:MM")},
           ("customer", "new_time"), "bookings"),
    Action("cancel_booking", "Cancel a customer's booking. The customer is told.", run_cancel, prepare_cancel,
           {"customer": WHO, "day": text_param(f"The day it is on, only if said, {DAY}"), "reason": text_param("Why, only if said")},
           ("customer",), "bookings"),
    Action("close_day", "Stop new bookings for a day (holiday, leave).", run_close, prepare_close,
           {"day": text_param(f"The day {DAY}"), "person": text_param("One staff member or column, only if said")},
           ("day",), "bookings"),
]
UNDOS = {"reopen_day": run_reopen_day}
