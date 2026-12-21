"""Staff conversations on WhatsApp for requests: Permission (1-2 hrs), Correction request, Raise a request.
Each is a few short steps: buttons where there are few choices (day, what to fix), typed text for times and reasons.
Where the person is lives in the `chats` table (one open conversation per number). It is forgotten after 15 minutes of
silence, on "cancel", or as soon as they tap / type anything that is not an answer (Hi, Menu, Check-in ...).
The request itself is checked and saved by requests.create: the same rules whatever asks."""
import re
from datetime import date

from app.staff_attendance import clock, db, i18n, requests, shifts, wa
from app.staff_attendance.clock import add_days, nice
from app.staff_attendance.leave import pretty
from app.staff_attendance.requests import ampm, mins

IDLE = 15 * 60
MONTHS = [m.lower() for m in clock.MONTHS]
DAY_WORDS = {"today": 0, "இன்று": 0, "இன்னைக்கு": 0, "tomorrow": 1, "tmrw": 1, "நாளை": 1, "நாளைக்கு": 1,
             "yesterday": -1, "நேற்று": -1, "நேத்து": -1}


# ---------- reading what they type ----------

def parse_time(s: str, hint: str | None = None) -> str | None:
    """ "9:02", "9.02 am", "3pm", "15:00", "09:00" → "HH:MM". hint "am" / "pm" fills in a missing AM / PM.
    None = can't be read; "ampm" = could be either (e.g. "3" with no AM / PM)."""
    m = re.fullmatch(r"([0-9]{1,2})(?:[:.]([0-9]{2}))?\s*(am|pm|a\.m\.?|p\.m\.?)?", s.strip().lower())
    if not m:
        return None
    hour, minute, ap = m[1], int(m[2] or 0), m[3] and m[3][0] + "m"
    h = int(hour)
    if minute > 59 or h > 23:
        return None
    on_a_clock = 1 <= h <= 12
    if ap and not on_a_clock:
        return None
    if on_a_clock and (ap or not re.match("0[0-9]", hour)):  # "09:00" is the 24-hour way of writing
        if not (ap or hint):
            return "ampm"  # "3" or "9:30": morning or evening?
        h = h % 12 + (12 if (ap or hint) == "pm" else 0)
    return f"{h:02}:{minute:02}"


def _ap_of(s: str) -> str | None:
    m = re.search(r"([ap])\.?m\.?\s*$", s)
    return m and m[1] + "m"


def _other(ap: str) -> str:
    return "pm" if ap == "am" else "am"


def parse_range(s: str) -> dict:
    """ "3 pm - 4 pm", "3-4pm", "11 to 1 pm", "15:00–16:30" → {"from", "to"} or {"error": "read" / "ampm"} """
    parts = [p for p in re.split(r"\s*(?:-|–|—|\bto\b)\s*", s.strip().lower()) if p]
    if len(parts) != 2:
        return {"error": "read"}
    a, b = parts
    start, end = parse_time(a), parse_time(b)
    if end == "ampm" and _ap_of(a):  # "10 am - 12": the second takes the first's AM / PM, unless that puts it before
        end = parse_time(b, _ap_of(a))
        if start and end <= start:
            end = parse_time(b, _other(_ap_of(a)))
    if not end or end == "ampm":
        return {"error": end or "read"}
    if start and not _ap_of(a) and _ap_of(b):  # "3-4pm": the first takes the second's AM / PM, unless that puts it after
        start = parse_time(a, _ap_of(b))
        if start >= end:
            start = parse_time(a, _other(_ap_of(b)))
    if not start or start == "ampm":
        return {"error": start or "read"}
    return {"from": start, "to": end}


def _day_month_year(x: str) -> tuple[int, int, int] | None:
    """The numbers in a typed date; year 0 = not typed."""
    if m := re.fullmatch(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})", x):
        return int(m[3]), int(m[2]), int(m[1])
    if m := re.fullmatch(r"([0-9]{1,2})[/.\- ]([0-9]{1,2})(?:[/.\- ]([0-9]{2}|[0-9]{4}))?", x):
        year = m[3] or "0"
        return int(m[1]), int(m[2]), int(f"20{year}" if len(year) == 2 else year)
    if m := re.fullmatch(r"([0-9]{1,2})(?:st|nd|rd|th)? ?([a-z]{3,})\.?(?: ([0-9]{4}))?", x):
        day, word = m[1], m[2]
    elif m := re.fullmatch(r"([a-z]{3,})\.? ([0-9]{1,2})(?:st|nd|rd|th)?(?: ([0-9]{4}))?", x):
        day, word = m[2], m[1]
    else:
        return None
    return (int(day), MONTHS.index(word[:3]) + 1, int(m[3] or 0)) if word[:3] in MONTHS else None


def parse_date(s: str, today: str) -> str | None:
    """ "today", "tomorrow", "yesterday", "28 Nov", "Nov 28", "28/11", "28-11-2026", "2026-11-28" → "YYYY-MM-DD" """
    x = re.sub(r"\s+", " ", s.strip().lower().replace(",", " "))
    if x in DAY_WORDS:
        return add_days(today, DAY_WORDS[x])
    typed = _day_month_year(x)
    if not typed:
        return None
    day, month, year = typed
    this_year = int(today[:4])
    options = [f"{y:04}-{month:02}-{day:02}" for y in ([year] if year else range(this_year - 1, this_year + 2))]
    options = [d for d in options if clock.is_day(d)]  # 31 Feb is not a day
    # no year typed: the one closest to today (late December: January is next year)
    return min(options, key=lambda d: abs(date.fromisoformat(d) - date.fromisoformat(today)), default=None)


# ---------- the steps ----------

CANCEL, SKIP = ("x", "fl.cancel"), ("skip", "fl.skip")
IN, OUT, BOTH = ("in", "fl.btn.in"), ("out", "fl.btn.out"), ("both", "fl.btn.both")
TODAY, ANOTHER = ("d0", "fl.today"), ("dx", "fl.another")


def _ask(staff: dict, body: str, *choices: tuple[str, str]) -> dict:
    """A question, or what was wrong with the answer, with its buttons (only Cancel by default)."""
    tr = i18n.of(staff)
    return wa.buttons(body, [{"id": f"fl:{answer}", "title": tr(key)} for answer, key in choices or [CANCEL]])


def _longest(company: dict) -> int:
    return company["permission_max_min"] or 120


def start(company: dict, staff: dict, flow: str) -> dict:
    tr = i18n.of(staff)
    db.set_chat(company["id"], staff["phone"], flow, "text" if flow == "other" else "day", {}, clock.now())
    if flow == "permission":
        return _ask(staff, tr("fl.perm.start", max=mins(_longest(company))), TODAY, ("d1", "fl.tomorrow"), ANOTHER)
    if flow == "correction":
        return _ask(staff, tr("fl.fix.start"), TODAY, ("d-1", "fl.yesterday"), ANOTHER)
    return wa.text(tr("fl.other.start"))


def step(company: dict, staff: dict, chat: dict, *, tapped: str | None = None, text: str = "") -> dict | None:
    """One answer. → the reply, or None when the reply was already sent."""
    if chat["step"] in ("day", "date"):
        return _day_step(company, staff, chat, tapped, text)
    answer = {"permission": _permission_step, "correction": _correction_step, "other": _other_step}[chat["flow"]]
    return answer(company, staff, chat, tapped, text)


def _save(company: dict, staff: dict, chat: dict, next_step: str, **answers) -> None:
    db.set_chat(company["id"], staff["phone"], chat["flow"], next_step, {**chat["data"], **answers}, clock.now())


def _finish(company: dict, staff: dict, f: dict) -> dict | None:
    db.end_chat(company["id"], staff["phone"])
    r = requests.create(company, staff, f)  # sends the "request sent" message itself
    return None if r["ok"] else wa.text(i18n.of(staff)("fl.failed", msg=r["message"]))


def _day_step(company: dict, staff: dict, chat: dict, tapped: str | None, text: str) -> dict:
    """ "Today" / "Yesterday" / a typed date count from the shift day: at 01:00 on a night shift, "Today" is the shift that
    started last evening, not the one starting tonight (requests.create agrees)."""
    tr, first = i18n.of(staff), chat["step"] == "day"
    if first and tapped == "fl:dx":
        _save(company, staff, chat, "date")
        return _ask(staff, tr("fl.typeDate"))
    shift_today = shifts.day_at(company, staff, clock.now())
    button = first and re.fullmatch(r"fl:d(-?[0-9])", tapped or "")
    day = add_days(shift_today, int(button[1])) if button else parse_date(text, shift_today)
    if not day:
        return _ask(staff, tr("fl.tapDay" if first else "fl.badDate"))
    if chat["flow"] == "permission":
        if not shift_today <= day <= add_days(shift_today, 30):
            return _ask(staff, tr("fl.perm.range"))
        _save(company, staff, chat, "time", day=day)
        return _ask(staff, tr("fl.perm.time", day=pretty(day), help=tr("fl.timeHelp")))
    today = clock.today()
    if not add_days(today, -7) <= day <= today:
        return _ask(staff, tr("fl.fix.range"))
    _save(company, staff, chat, "what", day=day)
    marks = [m for m in db.marks_of_day(company["id"], staff["id"], day) if m["review"] != "rejected"]
    ins, outs = ([nice(m["at"]) for m in marks if m["kind"] == kind] for kind in ("in", "out"))
    if not ins:
        return _ask(staff, tr("fl.fix.what", marks=tr("fl.noIn", day=pretty(day))), IN, BOTH, CANCEL)
    has = tr("fl.has", day=pretty(day), in_t=ins[0], out_t=outs[-1] if outs else None)
    return _ask(staff, tr("fl.fix.what", marks=has), IN, OUT, BOTH)


def _permission_step(company: dict, staff: dict, chat: dict, tapped: str | None, text: str) -> dict | None:
    tr, d = i18n.of(staff), chat["data"]
    if chat["step"] == "time":
        r, help_text = parse_range(text), tr("fl.timeHelp")
        if "error" in r:
            return _ask(staff, tr("fl.ampm" if r["error"] == "ampm" else "fl.badTime", help=help_text))
        longest = _longest(company)
        length = requests.permission_span(company, staff, d["day"], r["from"], r["to"])  # a night shift may cross midnight
        if length <= 0:
            return _ask(staff, tr("fl.toAfter", help=help_text))
        if length > longest:
            return _ask(staff, tr("fl.tooLong", max=mins(longest), asked=mins(length)))
        _save(company, staff, chat, "reason", **r)
        times = {"from": ampm(r["from"]), "to": ampm(r["to"])}
        return _ask(staff, tr("fl.perm.reason", day=pretty(d["day"]), **times), SKIP, CANCEL)
    skipped = tapped == "fl:skip"
    if not text and not skipped:
        return _ask(staff, tr("fl.fewWords"), SKIP, CANCEL)
    return _finish(company, staff, {"kind": "permission", "day": d["day"], "from_time": d["from"], "to_time": d["to"],
                                    "reason": "" if skipped else text})


def _correction_step(company: dict, staff: dict, chat: dict, tapped: str | None, text: str) -> dict | None:
    tr, d, now_at = i18n.of(staff), chat["data"], chat["step"]
    if now_at == "what":
        which = {"fl:in": "in", "fl:out": "out", "fl:both": "both"}.get(tapped)
        if not which:
            return _ask(staff, tr("fl.fix.tapWhat"), IN, OUT, BOTH)
        _save(company, staff, chat, "out" if which == "out" else "in", which=which)
        return _ask(staff, tr("fl.fix.typeTime", which=which, day=pretty(d["day"])))
    if now_at in ("in", "out"):
        typed = parse_time(text)
        if typed == "ampm":
            return _ask(staff, tr("fl.fix.ampm"))
        if not typed:
            return _ask(staff, tr("fl.fix.badTime", ex="6:30 pm" if now_at == "out" else "9:02 am"))
        if now_at == "in" and d["which"] == "both":
            _save(company, staff, chat, "out", **{"in": typed})
            return _ask(staff, tr("fl.fix.nowOut", time=ampm(typed)))
        _save(company, staff, chat, "reason", **{now_at: typed})
        return _ask(staff, tr("fl.fix.why"))
    if not text:
        return _ask(staff, tr("fl.fix.needWhy"))
    return _finish(company, staff, {"kind": "correction", "day": d["day"], "from_time": d.get("in"), "to_time": d.get("out"),
                                    "reason": text})


def _other_step(company: dict, staff: dict, _chat: dict, _tapped: str | None, text: str) -> dict | None:
    if not text:
        return wa.text(i18n.of(staff)("fl.other.empty"))
    return _finish(company, staff, {"kind": "other", "day": clock.today(), "reason": text})


# ---------- is there a conversation ----------

def current(company: dict, staff: dict, *, tapped: str | None, typed: str, is_word) -> dict | None:
    """The open conversation this message answers. None = no: the bot handles the message as usual.
    A typed word that means something else (Hi, Menu, In ...) and any tap that is not ours end the conversation; so does
    an employer's own step (flow "em_...", employer.py) once we get here."""
    chat = db.chat(company["id"], staff["phone"])
    if not chat:
        return None
    something_else = not tapped.startswith("fl:") if tapped else is_word(typed)
    if chat["flow"].startswith("em_") or clock.now() - chat["at"] > IDLE or something_else:
        db.end_chat(company["id"], staff["phone"])
        return None
    return chat


def cancel(company: dict, staff: dict) -> dict:
    db.end_chat(company["id"], staff["phone"])
    return wa.text(i18n.of(staff)("fl.stopped"))
