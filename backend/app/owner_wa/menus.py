"""Menus mode: the owner taps through lists, types a number or their own words, and says Yes on the same card
as before. No AI is called. The fields are collected here; prepare(), the card, Undo and the business check are
the actions' own, so a change made from a menu is the same change as one typed in AI mode.

Ids: ow:m:home, ow:m:a:<area>, ow:m:do:<area>:<n>, ow:m:v:<value>, ow:m:c:<choice n>, ow:m:more, ow:m:r:<report>.
While the owner is part way through, links.awaiting holds {"kind": "menu", "area", "n", "args", "at", "page"}."""
import asyncio
import logging
import math
from dataclasses import dataclass, field
from datetime import timedelta

from app.owner_wa import links
from app.owner_wa.actions import ACTIONS, check, parts_in_use
from app.owner_wa.actions import bookings, chats, listings, shop
from app.owner_wa.actions.base import Ask, Owner, plain, plain_error, rupees
from app.owner_wa.send import ROW_TITLE_MAX, Say
from app.services.reports_common import today_ist
from app.services.wa_identity import lead_label

logger = logging.getLogger(__name__)

PAGE = 9                      # rows a page, and a tenth for "More"
AWAIT_MINUTES = 30
HOME = ("ow:m:home", "Main menu")
AI_ONLY = {"move_booking"}    # a new time needs typing in a sentence: AI mode only for now


@dataclass(frozen=True)
class Field:
    """One thing to collect. kind: a list to pick from (item, order, customer, waiting, booking, property,
    batch), "number", "words", or "choice" (up to 3 buttons: (value, title))."""
    param: str
    kind: str
    ask: str = ""
    choices: tuple = ()
    when_asked: bool = False      # only collected if prepare() asks for it (back in stock, when it was counted)


@dataclass(frozen=True)
class Entry:
    action: str
    title: str
    fields: tuple = ()
    fixed: dict = field(default_factory=dict)
    rows: str = ""                # which rows a list shows: "in_stock", "sold_out", "to_move", "owed"


@dataclass(frozen=True)
class Area:
    title: str
    part: str
    entries: tuple


ORDER = Field("order", "order", "Which order?")
ITEM = Field("item", "item", "Which item? Tap one, or type part of its name.")
CUSTOMER = Field("customer", "customer", "Which customer? Tap one, or type part of their name.")
DAY = (("today", "Today"), ("tomorrow", "Tomorrow"))

AREAS: dict[str, Area] = {
    "orders": Area("Orders", "orders", (
        Entry("open_orders", "Open orders"),
        Entry("order_ready", "Mark ready", (ORDER,), rows="to_move"),
        Entry("order_shipped", "Sent by courier", (ORDER, Field("courier", "words",
              "Which courier? Type its name, and the tracking number if you have it. For example: DTDC 12345. "
              "Type *cancel* to stop.")), rows="to_move"),
        Entry("order_delivered", "Mark delivered", (ORDER,), rows="to_move"),
        Entry("payment_received", "Payment received", (ORDER, Field("method", "choice", "How did they pay?",
              (("cash", "Cash"), ("upi", "UPI"), ("card", "Card")))), rows="owed"),
        Entry("send_pay_link", "Send a pay link", (ORDER,), rows="owed"),
        Entry("payment_reminder", "Payment reminder", (ORDER,), rows="owed"),
        Entry("order_stage", "Move to next stage", (ORDER,), rows="to_move"),    # last: a tap id is a place in this list
    )),
    "stock": Area("Stock & prices", "stock", (
        Entry("mark_sold_out", "Mark sold out", (ITEM,), rows="in_stock"),
        Entry("back_in_stock", "Back in stock", (ITEM, Field("quantity", "number", "How many now? Type a number.",
              when_asked=True)), rows="sold_out"),
        Entry("set_stock", "Set the stock", (ITEM, Field("quantity", "number", "How many are there now? Type a number."))),
        Entry("add_stock", "New stock came", (ITEM, Field("quantity", "number", "How many came? Type a number."))),
        Entry("set_price", "Change a price", (ITEM, Field("rupees", "number", "New price? Type the rupees, for example 25."))),
    )),
    "bookings": Area("Bookings", "bookings", (
        Entry("day_bookings", "See bookings", (Field("day", "choice", "Which day?", DAY),)),
        Entry("cancel_booking", "Cancel a booking", (Field("customer", "booking", "Which booking?"),)),
        Entry("close_day", "Close a day", (Field("day", "choice", "No new bookings for which day?", DAY),)),
    )),
    "chats": Area("Chats", "chats", (
        Entry("who_is_waiting", "Who is waiting"),
        Entry("reply_to_customer", "Reply to a customer", (CUSTOMER, Field("message", "words",
              "Type your reply. It goes word for word, after your Yes. Type *cancel* to stop."))),
        Entry("mark_done", "Mark done", (Field("customer", "waiting", "Who was helped?"),)),
        Entry("ai_for_customer", "AI on or off", (CUSTOMER, Field("on", "choice", "AI replies for them:",
              ((True, "On"), (False, "Off"))))),
        Entry("add_note", "Add a note", (CUSTOMER, Field("note", "words", "Type the note. Type *cancel* to stop."))),
        Entry("teach_answer", "Teach an answer", (Field("question", "words", "What do customers ask? Type the question. Type *cancel* to stop."),
              Field("answer", "words", "Now type the answer Anril AI should give."))),
    )),
    "property": Area("Property", "property", (
        Entry("property_units", "Units left", (Field("property", "property", "Which property?"),
              Field("units", "number", "How many units are left? Type a number."))),
        Entry("property_price", "Property price", (Field("property", "property", "Which property?"),
              Field("rupees_from", "number", "New price in rupees? For example 4500000."))),
    )),
    "courses": Area("Courses", "courses", (
        Entry("course_batch", "Batch open or full", (Field("batch", "batch", "Which batch?"),
              Field("status", "choice", "Mark it:", (("open", "Open"), ("full", "Full"), ("closed", "Closed"))))),
    )),
}
# name -> (title, the part a business must use, the permission it takes)
REPORTS = {"sales_today": ("Sales today", "orders", "deals.view"), "sales_week": ("Sales this week", "orders", "deals.view"),
           "leads_week": ("New leads this week", "", "leads.view")}


# ── what a list shows ─────────────────────────────────────────────────────────

def _row(value: str, name: str, detail: str = "") -> tuple[str, str, str]:
    """A name too long for the row's title is given whole in its second line."""
    small = f"{name} · {detail}" if len(name) > ROW_TITLE_MAX and detail else name if len(name) > ROW_TITLE_MAX else detail
    return f"ow:m:v:id:{value}", name, small


def _item_detail(r: dict) -> str:
    stock = "not counted" if r.get("stock_quantity") is None else f"stock {r['stock_quantity']}"
    return f"{rupees(r['price_paise'])} · {stock}" if r.get("price_paise") else stock


def _order_rows(o: Owner, which: str) -> list[dict]:
    rows = [r for r in shop._orders(o) if shop._is_open(r) and r.get("stage") in ("won", "awaiting_payment")]
    if which == "owed":
        return [r for r in rows if shop._owed(r) > 0]
    if which == "to_move":
        return [r for r in rows if r.get("delivery_status") != "delivered" and r.get("handover") != "taken"]
    return rows


def _leads(o: Owner, ids: list[str] | None = None) -> list[dict]:
    q = o.scoped(o.db.table("leads").select(chats.LEAD).eq("tenant_id", o.tenant_id).is_("deleted_at", "null"))
    if ids is not None:
        found = {r["id"]: r for r in (q.in_("id", ids[:50]).execute().data or [])} if ids else {}
        return [found[i] for i in ids if i in found]
    return q.order("last_inbound_at", desc=True, nullsfirst=False).limit(50).execute().data or []


def rows_for(o: Owner, kind: str, which: str = "") -> list[tuple[str, str, str]]:
    """Every row the owner can pick from, this business's own only."""
    if kind == "item":
        items = sorted(shop._items(o), key=lambda r: (r.get("name") or "").lower())   # A to Z, as owners look
        if which == "in_stock":
            items = [r for r in items if r.get("stock_quantity") is None or r["stock_quantity"] > 0]
        elif which == "sold_out":
            items = [r for r in items if r.get("stock_quantity") is not None and r["stock_quantity"] <= 0]
        return [_row(r["id"], r.get("name") or "Item", _item_detail(r)) for r in items]
    if kind == "order":
        return [_row(r["id"], f"{shop._label(r)} {r['who']}", f"{r['who']} · {rupees(r.get('total_paise'))}")
                for r in _order_rows(o, which)]
    if kind in ("customer", "waiting"):
        ids = list(dict.fromkeys(h["lead_id"] for h in chats.pending(o))) if kind == "waiting" else None
        return [_row(r["id"], lead_label(r), chats._detail(r)) for r in _leads(o, ids)]
    if kind == "booking":
        from app.services import bookings as booked
        today = today_ist()
        found = booked.bookings_on(o.db, o.tenant_id, today, today + timedelta(days=bookings.LOOK_AHEAD),
                                   statuses=("held", "booked"))
        return [_row(b["id"], bookings._who(b), bookings._when(b)) for b in found]
    if kind == "property":
        from app.services import properties
        return [_row(r["id"], r.get("name") or "Property", " · ".join(str(x) for x in (r.get("project"), r.get("bhk")) if x))
                for r in properties.list_properties(o.db, o.tenant_id, show_money=True)]
    if kind == "batch":
        from app.services import courses
        return [_row(b["id"], f"{c['name']} - {b['name']}", f"{b['seats_left']} seats left · {b['status']}")
                for c in courses.list_courses(o.db, o.tenant_id, show_money=False) for b in c["batches"]]
    return []


def resolve(o: Owner, kind: str, wanted: str) -> tuple[str, str]:
    """(id, name) of the one row a tap or typed name means. Several, none, or another business's: Ask."""
    if kind == "item":
        r = shop.find_item(o, wanted)
        return r["id"], r.get("name") or "Item"
    if kind == "order":
        r = shop.find_order(o, wanted)
        return r["id"], f"Order {shop._label(r)} ({r['who']})"
    if kind in ("customer", "waiting"):
        r = chats.find_customer(o, wanted)
        return r["id"], lead_label(r)
    if kind == "booking":
        r = bookings.find_booking(o, {"customer": wanted})
        return r["id"], f"{bookings._who(r)}, {bookings._when(r)}"
    if kind == "property":
        r = listings._property(o, {"property": wanted})
        return r["id"], r.get("name") or "Property"
    r = listings._batch(o, {"batch": wanted})
    return r["id"], r["name"]


# ── the menus ─────────────────────────────────────────────────────────────────

def main_menu(o: Owner, lead: str = "What would you like to do?") -> Say:
    rows = [(f"ow:m:a:{key}", area.title, "") for key, area in AREAS.items() if _allowed(o, key)]
    return Say(lead, rows=rows + [("ow:m:a:reports", "Reports", "")], rows_button="Menu")


def _allowed(o: Owner, key: str) -> list[int]:
    """The entries of this area the business uses and this person's role allows (their places in the area)."""
    area = AREAS.get(key)
    parts = parts_in_use(o)
    if not area or area.part not in parts:
        return []
    return [n for n, e in enumerate(area.entries) if ACTIONS[e.action].part in parts and o.can(ACTIONS[e.action].needs)]


def _reports(o: Owner) -> dict:
    parts = parts_in_use(o)
    return {name: title for name, (title, part, needs) in REPORTS.items() if (not part or part in parts) and o.can(needs)}


def _index(text: str) -> int:
    """A list position from a tap id; -1 for anything else (a tap id can be made up, e.g. '²')."""
    return int(text) if text.isascii() and text.isdigit() else -1


def _area_menu(o: Owner, key: str) -> Say:
    if key == "reports":
        rows = [(f"ow:m:r:{name}", title, "") for name, title in _reports(o).items()]
        return Say("Which report?", rows=rows + [(*HOME, "")], rows_button="Reports")
    allowed = _allowed(o, key)
    if not allowed:
        return main_menu(o)
    area = AREAS[key]
    rows = [(f"ow:m:do:{key}:{n}", area.entries[n].title, "") for n in allowed]
    return Say(f"{area.title}: what would you like to do?", rows=rows + [(*HOME, "")], rows_button=area.title[:20])


# ── collecting the fields ─────────────────────────────────────────────────────

def _entry(st: dict) -> Entry | None:
    area = AREAS.get(st.get("area") or "")
    n = st.get("n")
    return area.entries[n] if area and isinstance(n, int) and 0 <= n < len(area.entries) else None


def state(link: dict) -> dict | None:
    waiting = link.get("awaiting")
    if not isinstance(waiting, dict) or waiting.get("kind") != "menu":
        return None
    until = links.parse(waiting.get("until"))
    return waiting if until and until > links.now_utc() and _entry(waiting) else None


def _keep(o: Owner, link: dict, st: dict | None) -> None:
    if st is not None:
        st = {**st, "until": (links.now_utc() + timedelta(minutes=AWAIT_MINUTES)).isoformat()}
    links.set_awaiting(o.db, link["id"], st)
    link["awaiting"] = st


def _words(e: Exception) -> str:
    words = e.text if isinstance(e, Ask) else plain_error(e)
    if words is None:
        logger.error("owner_wa: a menu step failed", exc_info=e)
    return words or "Something went wrong. Nothing was changed. Please try again."


async def _ask(o: Owner, link: dict, st: dict, f: Field) -> list[Say]:
    head = f"*{st['named']}*\n" if st.get("named") else ""
    if f.kind == "choice":
        return [Say(head + f.ask, buttons=[(f"ow:m:c:{i}", title) for i, (_, title) in enumerate(f.choices)])]
    if f.kind in ("number", "words"):
        return [Say(head + f.ask)]
    rows = await asyncio.to_thread(rows_for, o, f.kind, _entry(st).rows)
    if not rows:
        await asyncio.to_thread(_keep, o, link, None)
        return [Say("There is nothing to choose from right now.", rows=[(*HOME, "")])]
    start = st.get("page", 0) * PAGE
    page = rows[start:start + PAGE + 1]
    if len(rows) > start + PAGE + 1:
        page = rows[start:start + PAGE] + [("ow:m:more", "More", f"{len(rows) - start - PAGE} more")]
    return [Say(f.ask, rows=page or rows[:PAGE])]


async def _next(o: Owner, link: dict, st: dict, change) -> list[Say]:
    """Ask for the next field, or, with all of them in, show the card (a look just answers)."""
    entry = _entry(st)
    action = ACTIONS[entry.action]
    try:
        check(o, entry.action)                          # a made-up tap id can name an entry that was not shown
    except Exception as e:
        await asyncio.to_thread(_keep, o, link, None)
        return [Say(_words(e))]
    while st["at"] < len(entry.fields):
        f = entry.fields[st["at"]]
        if f.param in st["args"]:
            st["at"] += 1
            continue
        if f.when_asked:
            try:
                await asyncio.to_thread(action.prepare, o, {**entry.fixed, **st["args"]})
            except Ask as ask:
                if ask.choices and ask.param and ask.param not in st["args"]:   # a size or colour first
                    st["choose"] = ask.param
                    await asyncio.to_thread(_keep, o, link, st)
                    return [Say(ask.text, rows=[(f"ow:m:x:{v}", title, small) for v, title, small in ask.choices])]
                if not ask.choices:
                    await asyncio.to_thread(_keep, o, link, st)
                    return [Say(ask.text.split(" For example")[0] + " Type a number.")]
            except Exception:
                pass                                    # the card step says what is wrong
            st["at"] += 1
            continue
        await asyncio.to_thread(_keep, o, link, st)
        return await _ask(o, link, st, f)
    await asyncio.to_thread(_keep, o, link, None)
    args = {**entry.fixed, **st["args"]}
    if not action.prepare:
        try:
            return [await action.run(o, args)]
        except Exception as e:
            return [Say(_words(e))]
    return await change(o, link, [(entry.action, args)])


def _number(text: str) -> int | float | None:
    raw = text.lower().replace("₹", "").replace("rs.", "").replace("rs", "").replace(",", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return None
    if not math.isfinite(value):                       # "nan", "inf", "1e999": not a number an owner means
        return None
    return int(value) if value == int(value) else value


def _courier(text: str) -> dict:
    words = text.split()
    if len(words) > 1 and any(c.isdigit() for c in words[-1]):
        return {"courier": " ".join(words[:-1]), "tracking_id": words[-1]}
    return {"courier": text}


async def _fill(o: Owner, link: dict, st: dict, f: Field, wanted: str, change) -> list[Say]:
    """A tapped row or a typed name for a list field: the one row it means, or a shorter list."""
    try:
        row_id, name = await asyncio.to_thread(resolve, o, f.kind, wanted)
    except Ask as ask:
        if ask.choices:
            await asyncio.to_thread(_keep, o, link, st)
            return [Say(ask.text, rows=[(f"ow:m:v:{v}", title, small) for v, title, small in ask.choices])]
        return [Say(f"{ask.text} Or tap Main menu.", buttons=[HOME])]
    except Exception as e:
        return [Say(_words(e))]
    st["args"][f.param] = f"id:{row_id}"
    st["named"], st["page"] = name, 0
    return await _next(o, link, st, change)


async def tap(o: Owner, link: dict, value: str, change) -> list[Say]:
    """value is what follows ow:m: in the tapped id."""
    verb, _, rest = value.partition(":")
    if verb == "home":
        await asyncio.to_thread(_keep, o, link, None)
        return [await asyncio.to_thread(main_menu, o)]
    if verb == "a":
        await asyncio.to_thread(_keep, o, link, None)
        return [await asyncio.to_thread(_area_menu, o, rest)]
    if verb == "r":
        return [await report(o, rest)]
    if verb == "do":
        key, _, n = rest.partition(":")
        st = {"kind": "menu", "area": key, "n": _index(n), "args": {}, "at": 0, "page": 0}
        if not _entry(st) or AREAS[key].part not in parts_in_use(o):
            return [Say("That menu is too old.", buttons=[HOME])]
        return await _next(o, link, st, change)
    st = state(link)
    f = _entry(st).fields[st["at"]] if st and st["at"] < len(_entry(st).fields) else None
    if not f:
        return [Say("That list is too old.", buttons=[HOME])]
    if verb == "x" and st.get("choose") and rest:     # the size or colour prepare() asked for
        st["args"][st.pop("choose")] = rest
        return await _next(o, link, st, change)
    if verb == "more" and f.kind not in ("number", "words", "choice"):
        st["page"] = st.get("page", 0) + 1
        await asyncio.to_thread(_keep, o, link, st)
        return await _ask(o, link, st, f)
    if verb == "v" and f.kind not in ("number", "words", "choice"):
        return await _fill(o, link, st, f, rest, change)
    if verb == "c" and f.kind == "choice" and 0 <= _index(rest) < len(f.choices):
        chosen = f.choices[_index(rest)][0]
        if f.param == "day":
            chosen = (today_ist() + timedelta(days=1 if chosen == "tomorrow" else 0)).isoformat()
        st["args"][f.param] = chosen
        return await _next(o, link, st, change)
    return [Say("That list is too old.", buttons=[HOME])]


async def typed(o: Owner, link: dict, st: dict, text: str, change, *, known_word: bool,
                stop_word: bool = False) -> list[Say] | None:
    """Typed while a menu waits. None: it wasn't for the menu (the flow is dropped and the message read as usual).
    stop_word (yes, no, ok, cancel): the menu stops there, so it never answers an older Yes / No card."""
    entry = _entry(st)
    f = entry.fields[st["at"]] if st["at"] < len(entry.fields) else None
    if stop_word and not (f and f.kind == "words" and plain(text) != "cancel"):
        await asyncio.to_thread(_keep, o, link, None)
        return [Say("Okay, stopped. Nothing was changed.", buttons=[HOME])]
    if f and f.kind == "words":
        st["args"].update(_courier(text.strip()) if f.param == "courier" else {f.param: text.strip()})
        return await _next(o, link, st, change)
    if f and f.kind == "number" and _number(text) is not None:
        st["args"][f.param] = _number(text)
        return await _next(o, link, st, change)
    if f and f.kind not in ("number", "words", "choice") and not known_word:
        return await _fill(o, link, st, f, text.strip()[:100], change)
    await asyncio.to_thread(_keep, o, link, None)
    return None


# ── reports: fixed sentences from the Reports page's own numbers ──────────────

def _sales(o: Owner, period: str) -> str:
    from app.services import deals_reports
    data = deals_reports.sales_summary(o.tenant_id, period, db=o.db)
    n = int(data.get("sales_count") or 0)
    lines = [f"Sales {'today' if period == 'today' else 'this week (since Monday)'}: {n} order{'s' if n != 1 else ''}, "
             f"{rupees(round(float(data.get('sales_total_rupees') or 0) * 100))}."]
    top = data.get("top_items_by_quantity") or []
    if top:
        lines.append("Most sold: " + ", ".join(f"{t['name']} ×{t['qty']}" for t in top[:3]) + ".")
    unpaid = data.get("unpaid_payment_links") or []
    if unpaid:
        owed = round(sum(float(u.get("amount_rupees") or 0) for u in unpaid) * 100)
        lines.append(f"Waiting for payment: {len(unpaid)} order{'s' if len(unpaid) != 1 else ''}, {rupees(owed)}.")
    return "\n".join(lines)


def _new_leads(o: Owner) -> str:
    from datetime import datetime, time
    from app.services.reports_common import IST
    today = today_ist()
    monday = datetime.combine(today - timedelta(days=today.weekday()), time(0), tzinfo=IST).isoformat()
    found = (o.scoped(o.db.table("leads").select("id", count="exact").eq("tenant_id", o.tenant_id)).is_("deleted_at", "null")
             .gte("created_at", monday).limit(1).execute())      # an exact count: a list stops at 1,000 rows
    return f"New leads this week (since Monday): {int(found.count or 0):,}."


async def report(o: Owner, name: str) -> Say:
    if name not in _reports(o):
        return Say("That report is not here.", buttons=[HOME])
    try:
        words = await asyncio.to_thread(_new_leads, o) if name == "leads_week" else \
            await asyncio.to_thread(_sales, o, "today" if name == "sales_today" else "this_week")
    except Exception:
        logger.exception("owner_wa: a menu report failed")
        words = "I couldn't get that just now. Please try again in a minute."
    return Say(words, buttons=[("ow:m:a:reports", "More reports"), HOME])
