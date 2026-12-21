"""Booking inside the WhatsApp chat (group 4, docs/plans/group4-chat-booking.md): the customer taps
service -> day -> time -> Confirm, and moves or cancels a booking the same way. For any business that takes bookings.

Nothing is held or booked before Confirm. Every rule is the booking link's own (bookings.py): this file only shows
lists and calls create_booking(in_chat=True) / move_booking(by="customer") / the reminder's own cancel.

No state is kept: each tap id carries what was picked, and every tap checks everything again, because a list stays
tappable for days. <who> is "s.<service>" for a new booking or "b.<booking>" for a move:
    bkc:s:<page>                    the services
    bkc:d:<who>:<page>              the days with a free time
    bkc:t:<who>:<yyyy-mm-dd>:<page> the free times of a day
    bkc:c:<who>:<minutes>           the summary, with Confirm (minutes = the start, in minutes since 1970)
    bkc:ok:<who>:<minutes>:<price>:<advance>   Confirm; the money the customer saw, so a change is shown again
    bkc:my:<move|cancel|show>:<page> / bkc:b:<booking>   their bookings / one of them
    bkc:mine:<booking>              "yes, it's mine": a link booking still waiting for its number check
    bkc:x:<booking> -> bk_cancel:<booking> or bkc:keep   cancel, asked once
    bkc:talk                        a person
A tap id is not proof: a service must be this business's and on, a booking this business's and this phone's."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.services import booking_messages as bm
from app.services import booking_setup as bsetup
from app.services import bookings as bk
from app.services import meta_cloud, shop_cod
from app.services.booking_setup import BookingError
from app.services.deals import _rupees
from app.services.shop_chat_menu import _row

logger = logging.getLogger(__name__)

PREFIX = "bkc:"
PAGE, ROOM = 9, 10            # WhatsApp: 10 rows a list; more than 10 = 9 + "More"
DAYS = 7
REPEAT = timedelta(minutes=2)  # the same Confirm again this soon is a double tap: already answered
SORRY = "Sorry, something went wrong. Please try again in a minute."
GONE = "We couldn't find that booking under your number. Reply here and we will help."
TALK = ("bkc:talk", "Talk to us")

# Whole messages only (lower case, no full stop). Anything longer, or a question, is the AI's.
WORDS = {
    "book": ("book", "booking", "book now", "book appointment", "book an appointment", "book a slot", "book a time",
             "new booking", "appointment", "i want to book", "i want to book an appointment"),
    "move": ("move my booking", "move booking", "change my booking", "reschedule", "reschedule my booking",
             "move my appointment", "change my appointment", "reschedule my appointment"),
    "cancel": ("cancel my booking", "cancel booking", "cancel my appointment", "cancel appointment"),
    "show": ("my booking", "my bookings", "my appointment", "my appointments"),
}
_WANTED = {text: what for what, texts in WORDS.items() for text in texts}


class _Gone(BookingError):
    """The booking they tapped is not there any more (or never was theirs)."""


class _NoService(BookingError):
    """The service they tapped can't be booked any more."""


@dataclass
class _Chat:
    db: object
    tenant_id: str
    lead_id: str
    phone: str                      # where replies go; also the booking's number once it is a real phone
    settings: dict = field(default_factory=dict)

    async def io(self, fn, *args, **kwargs):
        """Run a database helper off the event loop: fn(db, tenant_id, ...)."""
        return await asyncio.to_thread(fn, self.db, self.tenant_id, *args, **kwargs)

    async def _send(self, sender, body: str, *args) -> bool:
        """One message, saved in the chat as an answer to the customer (so it never uses up the daily limit for
        automatic messages). A refused send is logged: the tap stays ours, it must not reach the AI."""
        try:
            resp = await sender(self.phone, body[:1024], *args, tenant_id=self.tenant_id)
            sid = resp if isinstance(resp, str) else shop_cod._sid(resp)
            shop_cod._log(self.db, self.tenant_id, self.lead_id, body, sid, {"reply_source": "quick_reply_block"})
            return bool(sid)
        except Exception as e:
            logger.warning("booking chat: message not sent to lead %s: %s", self.lead_id, e)
            return False

    async def say(self, body: str) -> bool:
        from app.services.ai_reply import send_whatsapp
        return await self._send(send_whatsapp, body)

    async def buttons(self, body: str, buttons: list[tuple[str, str]]) -> bool:
        return await self._send(meta_cloud.send_interactive_buttons, body, [{"id": i, "title": t} for i, t in buttons])

    async def rows(self, body: str, button: str, rows: list[dict]) -> bool:
        return await self._send(meta_cloud.send_list_message, body, button, [{"title": "Choose", "rows": rows}])


# ── is it on ────────────────────────────────────────────────────────────────

def settings_if_on(db, tenant_id: str) -> dict | None:
    """The booking rules when the owner's switch is on, else None (also while migration 415 is not applied)."""
    settings = bsetup.get_settings(db, tenant_id)
    return settings if settings.get("chat_on") is True else None


def change_payloads(booking_id: str) -> dict:
    return {"move": f"bkc:d:b.{booking_id}:0", "cancel": f"bkc:x:{booking_id}"}


# ── reading what they picked ────────────────────────────────────────────────

@dataclass
class _Target:
    """What the taps are about: a new booking of `service`, or moving `booking`."""
    who: str
    service: dict
    booking: dict | None = None
    staff: str = "any"              # a move stays with the person / chair they booked, as on the link page

    @property
    def exclude(self) -> str | None:
        return self.booking["id"] if self.booking else None


def _number(phone: str) -> str | None:
    """The customer's phone as bookings store it; None for a customer WhatsApp shows only an ID for."""
    from app.routes.upload import _normalize_phone
    from app.services.wa_identity import is_bsuid
    return None if is_bsuid(phone) else _normalize_phone(phone or "")


def _services(db, tenant_id: str) -> list[dict]:
    """Active services that at least one active person / chair does, at the catalogue's price."""
    staff = {r["id"] for r in bsetup.list_resources(db, tenant_id, active_only=True)}
    found = [s for s in bsetup.list_services(db, tenant_id, active_only=True) if staff & set(s["resource_ids"])]
    return bsetup.with_catalog_prices(db, tenant_id, found)


def _own_booking(db, tenant_id: str, phone: str, booking_id: str) -> dict:
    """The live booking, only when it is this business's and this phone's."""
    try:
        booking = bk.get_booking(db, tenant_id, booking_id)
    except BookingError:
        raise _Gone(GONE)
    if not bm._same_phone(booking.get("phone"), phone):
        raise _Gone(GONE)
    if booking["status"] not in ("held", "booked"):
        raise _Gone("That booking is no longer active. Reply here and we will help.")
    return booking


def _keep_staff(db, tenant_id: str, booking: dict, service: dict | None = None) -> str:
    """Who a move looks at: the same person / chair, or anyone when that one is off or no longer does the service."""
    service = service or next((s for s in bsetup.list_services(db, tenant_id) if s["id"] == booking["service_id"]), {})
    return booking["resource_id"] if bk.resources_for(db, tenant_id, service, booking["resource_id"]) else "any"


def _target(db, tenant_id: str, phone: str, settings: dict, who: str) -> _Target:
    kind, _, ident = who.partition(".")
    if kind == "b":
        booking = _own_booking(db, tenant_id, phone, ident)
        bk.check_customer_move(booking, settings)
        service = next((s for s in bsetup.list_services(db, tenant_id) if s["id"] == booking["service_id"]), None)
        if not service:
            raise _Gone(GONE)
        return _Target(who, service, booking, _keep_staff(db, tenant_id, booking, service))
    service = next((s for s in _services(db, tenant_id) if kind == "s" and s["id"] == ident), None)
    if not service:
        raise _NoService("Sorry, that service is not available right now.")
    return _Target(who, service)


def _mins(start: datetime) -> int:
    return int(start.timestamp() // 60)


def _start(minutes: str) -> datetime:
    try:
        return datetime.fromtimestamp(int(minutes) * 60, timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise BookingError("That time is not valid")


def _int(value: str) -> int:
    return int(value) if value.isdigit() else 0


def _day_words(day) -> str:
    return bk.when_text(bk.day_start(day)).split(",")[0]


def _clock(start: datetime) -> str:
    return bk.when_text(start).split(", ")[1]


def _page(items: list, page: int, size: int, room: int) -> tuple[list, int | None]:
    """(this page's items, the next page or None). All of them when they fit in `room`; past the end = the first page."""
    if len(items) <= room:
        return items, None
    if page * size >= len(items):
        page = 0
    return items[page * size:(page + 1) * size], page + 1 if len(items) > (page + 1) * size else None


# ── free days and times: the booking link's own maths ───────────────────────

def _free_days(db, tenant_id: str, target: _Target, settings: dict, number: str) -> list:
    """Days with a free time, without the days this phone already has a booking (one booking a day)."""
    days = [bk.parse_day(d) for d in bk.days_with_times(db, tenant_id, target.service, target.staff, settings, staff=False,
                                                        exclude_booking_id=target.exclude)]
    if days and settings.get("one_per_day", True):
        rows = (db.table("bookings").select("id, booking_date").eq("tenant_id", tenant_id).eq("phone", number)
                .in_("status", list(bsetup.LIVE)).gte("booking_date", days[0].isoformat())
                .lte("booking_date", days[-1].isoformat()).execute().data or [])
        busy = {str(r["booking_date"])[:10] for r in rows if r["id"] != target.exclude}
        days = [d for d in days if d.isoformat() not in busy]
    return days


def _free_times(db, tenant_id: str, target: _Target, settings: dict, day) -> list[datetime]:
    """The start times left that day, each once whoever is free; a move leaves out the time it already has."""
    now_at = bk.parse_ts(target.booking["start_at"]) if target.booking else None
    found = bk.times_for_day(db, tenant_id, target.service, target.staff, day, settings, staff=False,
                             exclude_booking_id=target.exclude)
    return [s for s in (bk.parse_ts(t["start_at"]) for t in found) if s != now_at]


def _money(db, tenant_id: str, target: _Target, settings: dict, number: str) -> tuple[int, int]:
    """(price, advance to pay) of a new booking in paise, by the same rule create_booking uses. A move costs nothing."""
    if target.booking:
        return 0, 0
    from app.services import booking_orders
    advance = booking_orders.advance_due(tenant_id, target.service, bk._no_shows(db, tenant_id, number),
                                         int(settings["no_show_limit"]))
    return int(target.service.get("price_paise") or 0), advance


# ── the screens ─────────────────────────────────────────────────────────────

def _with(note: str, body: str) -> str:
    return f"{note}\n\n{body}" if note else body


async def _elsewhere(c: _Chat, body: str) -> bool:
    """The chat can't do it: the booking link when it is on, and a person."""
    if c.settings.get("link_on") and c.settings.get("link_token"):
        from app.services.booking_ai import booking_link_url
        body += f"\nYou can also book here: {booking_link_url(c.settings['link_token'])}"
    return await c.buttons(body, [TALK])


async def _too_many(c: _Chat) -> bool:
    return await c.buttons(f"{bk.CHAT_MAX} To book another, move or cancel one of them first.",
                           [("bkc:my:show:0", "My bookings"), TALK])


async def _at_limit(c: _Chat) -> bool:
    return len(await c.io(bk.upcoming, _number(c.phone), bk._now())) >= bk.MAX_UPCOMING_PER_PHONE


async def services(c: _Chat, page: int = 0, note: str = "") -> bool:
    if await _at_limit(c):
        return await _too_many(c)
    found = await c.io(_services)
    if not found:
        return await _elsewhere(c, note or "Sorry, there is nothing to book right now.")
    if len(found) == 1:
        return await days(c, f"s.{found[0]['id']}", note=note)
    shown, more = _page(found, page, PAGE, ROOM)
    rows = []
    for s in shown:
        price = int(s.get("price_paise") or 0)
        words = bm._hours_words(int(s["duration_min"]))
        rows.append(_row(f"bkc:d:s.{s['id']}:0", s["name"], f"{_rupees(price)} · {words}" if price else words))
    if more:
        rows.append(_row(f"bkc:s:{more}", "More", "The next services"))
    return await c.rows(_with(note, "What would you like to book?"), "Services", rows)


async def days(c: _Chat, who: str, page: int = 0, note: str = "") -> bool:
    target = await c.io(_target, c.phone, c.settings, who)
    if not target.booking and await _at_limit(c):
        return await _too_many(c)
    name = target.service["name"]
    free = await c.io(_free_days, target, c.settings, _number(c.phone))
    if not free:
        return await _elsewhere(c, _with(note, f"Sorry, {name} has no free times in the next {c.settings['days_ahead']} days."))
    today = bk.ist_date(bk._now())
    near = {today: "Today", today + timedelta(days=1): "Tomorrow"}
    shown, more = _page(free, page, DAYS, DAYS)
    rows = [_row(f"bkc:t:{who}:{d.isoformat()}:0", _day_words(d), near.get(d, "")) for d in shown]
    if more:
        rows.append(_row(f"bkc:d:{who}:{more}", "Later days"))
    ask = f"{name}: which day?"
    if target.booking:
        ask = f"Your {name} is on {bm.when_text(target.booking['start_at'])}. Which day do you want instead?"
    return await c.rows(_with(note, ask), "Days", rows)


async def times(c: _Chat, who: str, day, page: int = 0, note: str = "") -> bool:
    target = await c.io(_target, c.phone, c.settings, who)
    free = await c.io(_free_times, target, c.settings, day)
    if not free:
        return await days(c, who, note=f"{note} No free times left that day.".strip())
    shown, more = _page(free, page, PAGE, ROOM)
    rows = [_row(f"bkc:c:{who}:{_mins(s)}", _clock(s)) for s in shown]
    if more:
        rows.append(_row(f"bkc:t:{who}:{day.isoformat()}:{more}", "More", f"From {_clock(free[more * PAGE])}"))
    return await c.rows(_with(note, f"{target.service['name']}, {_day_words(day)}: what time?"), "Times", rows)


async def summary(c: _Chat, who: str, start: datetime, note: str = "") -> bool:
    """What they picked, checked again. Nothing is held yet: Confirm books it."""
    target = await c.io(_target, c.phone, c.settings, who)
    day = bk.ist_date(start)
    if start not in await c.io(_free_times, target, c.settings, day):
        return await times(c, who, day, note=f"{bk.TAKEN}.")
    price, advance = await c.io(_money, target, c.settings, _number(c.phone))
    lines = [target.service["name"], bk.when_text(start)]
    staff = await c.io(bk.resources_for, target.service, target.staff)
    if len(staff) == 1:       # more than one can do it: the confirmation says who, never a promise here
        lines.append(f"With {staff[0]['name']}")
    if target.booking:
        lines.append(f"(now on {bm.when_text(target.booking['start_at'])})")
    if price:
        lines.append(f"Price: {_rupees(price)}")
    if advance:
        lines.append(f"Advance to pay: {_rupees(advance)}")
    end = "Tap Confirm to move it." if target.booking else \
        "Tap Confirm and we will send the link to pay the advance." if advance else "Tap Confirm to book it."
    return await c.buttons(_with(note, "\n".join(lines) + f"\n\n{end}"),
                           [(f"bkc:ok:{who}:{_mins(start)}:{price}:{advance}", "Confirm"),
                            (f"bkc:t:{who}:{day.isoformat()}:0", "Another time"),
                            (f"bkc:d:{who}:0", "Another day")])


# ── Confirm ─────────────────────────────────────────────────────────────────

def _same_booking(db, tenant_id: str, number: str, service_id: str, start: datetime) -> dict | None:
    """The booking this very Confirm already made."""
    return next((b for b in bk.upcoming(db, tenant_id, number, bk._now())
                 if b["service_id"] == service_id and bk.parse_ts(b["start_at"]) == start), None)


def _customer_name(db, tenant_id: str, lead_id: str) -> str | None:
    rows = db.table("leads").select("name").eq("id", lead_id).eq("tenant_id", tenant_id).limit(1).execute().data or []
    return rows[0].get("name") if rows else None


async def _ask_advance(c: _Chat, booking: dict, name: str, url: str | None) -> bool:
    """The one message of a booking that waits for its advance: until when it is held, and the pay button."""
    amount = _rupees(int(booking.get("advance_paise") or 0))
    body = (f"We are holding {name} on {bm.when_text(booking['start_at'])} for you. Pay the {amount} advance by "
            f"{bm.when_text(booking['hold_until'])} to confirm it. Code {bm.booking_code(booking['number'])}.")
    if not url:
        return await c.say(body)
    if await shop_cod._send_url(c.db, c.tenant_id, c.lead_id, c.phone, body, "Pay advance", url):
        return True
    return await c.say(f"{body}\nPay here: {url}")


async def _mine_confirmed(c: _Chat, booking: dict) -> bool:
    """A link booking still waiting for its number check: this chat is the check. Booked (they are told), or the
    pay button when the advance is still due."""
    booking = await bm.number_proved(c.db, c.tenant_id, booking, c.lead_id)
    if booking["status"] != "held":
        return True
    name = (await c.io(bk.service_map)).get(booking["service_id"], {}).get("name") or "your booking"
    return await _ask_advance(c, booking, name, await c.io(bk._payment_url, booking))


async def _already(c: _Chat, booking: dict) -> bool:
    """Confirm again on a booking it already made: a double tap was answered a moment ago; later, say so."""
    if not bm.phone_ok(booking):
        return await _mine_confirmed(c, booking)
    made = bm._parse(booking.get("created_at"))
    if made and bk._now() - made < REPEAT:
        return True
    name = (await c.io(bk.service_map)).get(booking["service_id"], {}).get("name") or "your booking"
    url = await c.io(bk._payment_url, booking)
    if url:
        return await _ask_advance(c, booking, name, url)
    return await c.say(f"You already have this booking: {name} on {bm.when_text(booking['start_at'])}. "
                       f"Code {bm.booking_code(booking['number'])}.")


async def confirm(c: _Chat, who: str, start: datetime, seen: tuple[int, int]) -> bool:
    if who.startswith("b."):
        return await _confirm_move(c, who, start)
    number, service_id = _number(c.phone), who[2:]
    same = await c.io(_same_booking, number, service_id, start)
    if same:
        return await _already(c, same)
    target = await c.io(_target, c.phone, c.settings, who)
    now = await c.io(_money, target, c.settings, number)
    if now != seen:
        return await summary(c, who, start, note="The price has changed." if now[0] != seen[0] else "The advance has changed.")
    try:
        row, info = await bk.create_booking(
            c.db, c.tenant_id, service_id=service_id, resource_id="any", start_at=bk.iso(start), phone=number,
            customer_name=await c.io(_customer_name, c.lead_id), lead_id=c.lead_id, source="chat", in_chat=True)
    except BookingError as e:
        if await c.io(_same_booking, number, service_id, start):
            return True       # the other tap of a double tap won, and its confirmation is on the way
        if e.message in (bk.TAKEN, bk.NOT_FREE):
            return await times(c, who, bk.ist_date(start), note=f"{bk.TAKEN}.")
        if e.message == bk.CHAT_DAY:
            return await days(c, who, note=f"{e.message} Please pick another day.")
        if e.message == bk.CHAT_MAX:
            return await _too_many(c)
        if e.message == bk.NO_PAY_LINK:      # e.g. Razorpay isn't connected: trying again would never help
            return await c.buttons("Sorry, we couldn't make the payment link, so this is not booked yet. "
                                   "Our team can help you book it.", [TALK])
        raise
    if row["status"] == "held":
        return await _ask_advance(c, row, info["service"]["name"], info.get("payment_url"))
    return True               # booked: create_booking sent the usual confirmation


async def _confirm_move(c: _Chat, who: str, start: datetime) -> bool:
    booking = await c.io(_own_booking, c.phone, who[2:])
    if bk.parse_ts(booking["start_at"]) == start:
        return await c.say(f"Your booking is already on {bk.when_text(start)}.")
    try:
        if not bm.phone_ok(booking):
            booking = await bm.number_proved(c.db, c.tenant_id, booking, c.lead_id)
        await bk.move_booking(c.db, c.tenant_id, booking["id"], bk.iso(start), await c.io(_keep_staff, booking), by="customer",
                              seen_start=booking["start_at"])
    except BookingError as e:
        if e.message in (bk.TAKEN, bk.NOT_FREE):
            return await times(c, who, bk.ist_date(start), note=f"{bk.TAKEN}.")
        if e.message == bk.PUBLIC_CANT_BOOK:
            return await days(c, who, note=f"{bk.CHAT_DAY} Please pick another day.")
        if e.message == bk.CHANGED:
            now = await c.io(_own_booking, c.phone, booking["id"])
            if bk.parse_ts(now["start_at"]) == start:
                return True   # the other tap of a double tap moved it, and its message is on the way
            return await c.say("Your booking just changed. Please try again.")
        raise
    return True               # move_booking sent the "is moved to" message


# ── their own bookings ──────────────────────────────────────────────────────

async def _mine(c: _Chat, what: str, page: int = 0) -> bool:
    """Which booking to move, cancel or see. Only one = straight to it."""
    found = await c.io(bk.upcoming, _number(c.phone), bk._now())
    if not found:
        return await c.buttons("We couldn't find a booking coming up under your number.", [("bkc:s:0", "Book a time"), TALK])
    if len(found) == 1:
        return await _open(c, what, found[0]["id"])
    names = await c.io(bk.service_map)
    shown, more = _page(found, page, PAGE, ROOM)
    ids = {"move": "bkc:d:b.{}:0", "cancel": "bkc:x:{}"}
    rows = [_row(ids.get(what, "bkc:b:{}").format(b["id"]), bm.when_text(b["start_at"]),
                 f"{names.get(b['service_id'], {}).get('name') or 'Booking'} · {bm.booking_code(b['number'])}") for b in shown]
    if more:
        rows.append(_row(f"bkc:my:{what}:{more}", "More"))
    ask = {"move": "Which booking do you want to move?", "cancel": "Which booking do you want to cancel?"}
    return await c.rows(ask.get(what, "Your bookings:"), "Bookings", rows)


async def _open(c: _Chat, what: str, booking_id: str) -> bool:
    if what == "move":
        return await days(c, f"b.{booking_id}")
    booking = await c.io(_own_booking, c.phone, booking_id)
    name = (await c.io(bk.service_map)).get(booking["service_id"], {}).get("name") or "booking"
    when = bm.when_text(booking["start_at"])
    unproved = booking["status"] == "held" and not bm.phone_ok(booking)
    late = not bk.before_cutoff(booking, c.settings)
    if late and not (unproved and what == "show"):
        left = bm._hours_words(int(c.settings["cancel_cutoff_min"]))
        return await c.say(f"Your {name} is on {when}. It's less than {left} away, please call us to change it.")
    change = change_payloads(booking_id)
    if what == "cancel":
        return await c.buttons(f"Cancel your {name} on {when}?",
                               [(f"{bm.CANCEL_PREFIX}{booking_id}", "Yes, cancel it"), ("bkc:keep", "No, keep it")])
    buttons, held = [(change["move"], bm.MOVE_TITLE), (change["cancel"], bm.CANCEL_BOOKING_TITLE)], ""
    if unproved:
        held, buttons = " It isn't confirmed yet.", [(f"bkc:mine:{booking_id}", "Confirm it"), *([] if late else buttons)]
    elif booking["status"] == "held" and int(booking.get("advance_paise") or 0) > 0:
        held = " It is waiting for the advance."
    return await c.buttons(f"{name} on {when}. Code {bm.booking_code(booking['number'])}.{held}", buttons)


# ── the ways in ─────────────────────────────────────────────────────────────

async def _route(c: _Chat, payload: str) -> bool:
    verb, *args = payload[len(PREFIX):].split(":")
    a, b, d, e = (args + ["", "", "", ""])[:4]
    # A person, and cancelling, are never taken away: they work even after the owner turned the switch off.
    if verb == "talk":
        from app.services import shop_chat
        return await shop_chat._talk(c.db, c.tenant_id, c.lead_id, c.phone)
    if verb == "keep":
        return await c.say("Okay, your booking stays as it is.")
    if verb == "x":
        return await _open(c, "cancel", a)
    if c.settings.get("chat_on") is not True:
        return await _elsewhere(c, "Booking here in the chat is closed right now.")
    if not _number(c.phone):
        return await _elsewhere(c, "We can't see your phone number here, so we can't book it in this chat.")
    if verb == "d":
        return await days(c, a, _int(b))
    if verb == "t":
        return await times(c, a, bk.parse_day(b), _int(d))
    if verb == "c":
        return await summary(c, a, _start(b))
    if verb == "ok":
        return await confirm(c, a, _start(b), (_int(d), _int(e)))
    if verb == "my":
        return await _mine(c, a, _int(b))
    if verb == "b":
        return await _open(c, "show", a)
    if verb == "mine":
        booking = await c.io(_own_booking, c.phone, a)
        return await (_open(c, "show", a) if bm.phone_ok(booking) else _mine_confirmed(c, booking))
    return await services(c, _int(a) if verb == "s" else 0)


async def _run(c: _Chat, step) -> None:
    """Load the rules, run one step, and always answer: a refusal in plain words, or a sorry. Never raises."""
    try:
        c.settings = await c.io(bsetup.get_settings)
        try:
            await step(c)
        except _NoService as e:
            await services(c, note=e.message)
    except BookingError as e:
        await c.say(e.message if e.message.endswith(".") else f"{e.message}.")
    except Exception as e:
        logger.error("booking chat failed tenant=%s lead=%s: %s: %s", c.tenant_id, c.lead_id, type(e).__name__, e)
        await c.say(SORRY)


async def handle_tap(db, tenant_id: str, lead_id: str, phone: str, payload: str) -> None:
    """A tap on one of our rows or buttons. Something the customer asked for, so it works with Auto-Reply off, like
    the shop's taps. A blocked customer gets nothing and books nothing."""
    from app.services import blocked_guard
    if await blocked_guard.is_blocked(tenant_id, phone):
        return
    await _run(_Chat(db, tenant_id, lead_id, phone), lambda c: _route(c, payload))


async def handle_reminder_tap(db, tenant_id: str, lead_id: str, phone: str, payload: str) -> None:
    """A bk_yes: / bk_cancel: button. One whose booking isn't theirs, or that fails, is ours to answer, never the AI's."""
    from app.services import blocked_guard, booking_messages
    try:
        if await booking_messages.handle_booking_button(db, tenant_id, phone, payload):
            return
        words = GONE
    except Exception as e:
        logger.error("booking button failed tenant=%s lead=%s: %s: %s", tenant_id, lead_id, type(e).__name__, e)
        words = SORRY
    if not await blocked_guard.is_blocked(tenant_id, phone):
        await _Chat(db, tenant_id, lead_id, phone).say(words)


async def start(db, tenant_id: str, lead_id: str, phone: str, want: dict) -> None:
    """The AI (start_booking) or the customer's own short message opens the list. want = {"what", "service"}."""
    what, name = want.get("what") or "book", " ".join(str(want.get("service") or "").lower().split())

    async def step(c: _Chat) -> bool:
        if c.settings.get("chat_on") is not True or not _number(c.phone) or what != "book":
            return await _route(c, f"bkc:my:{what}:0")
        found = next((s for s in await c.io(_services) if s["name"].lower() == name), None) if name else None
        return await (days(c, f"s.{found['id']}") if found else services(c))
    await _run(_Chat(db, tenant_id, lead_id, phone), step)


def wanted(text: str) -> str | None:
    """"book" | "move" | "cancel" | "show" when the whole message is one of our short phrases."""
    return _WANTED.get(" ".join((text or "").lower().split()).rstrip(".! "))


def _may_start(db, tenant_id: str, lead_id: str, phone: str, what: str) -> bool:
    """Opening the list on a typed word is an automatic reply: the owner's switch, something to book, the same
    rules as the shop's words, and never in the middle of a paid intake."""
    from app.services.intake import get_in_progress_session
    from app.services.shop_chat import _automatic_allowed
    if not settings_if_on(db, tenant_id) or not _services(db, tenant_id):
        return False
    if what != "book" and not (_number(phone) and bk.upcoming(db, tenant_id, _number(phone), bk._now())):
        return False          # nothing of ours to change: it may be about an order or a course
    return _automatic_allowed(db, tenant_id, lead_id, phone) and not get_in_progress_session(lead_id, tenant_id, db=db)


async def handle_words(db, tenant_id: str, lead_id: str, phone: str, text: str) -> bool:
    """"book", "move my booking"... True = the list went out and the AI stays quiet. Never raises."""
    what = wanted(text)
    if not what:
        return False
    try:
        if not await asyncio.to_thread(_may_start, db, tenant_id, lead_id, phone, what):
            return False
    except Exception as e:
        logger.warning("booking chat: words left to the AI for lead %s: %s", lead_id, e)
        return False
    await start(db, tenant_id, lead_id, phone, {"what": what})
    return True
