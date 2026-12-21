"""One WhatsApp message to the client's attendance number → the answer.

First time: pick the language, then agree to what is recorded (welcome.py). Until they agree, every message gets the consent
message back (they can still change the language and agree).
Hi → buttons that fit their day:   not in yet    Check-in · Leave · Menu
                                   checked in    Check-out · Leave · Menu (a shift with a break rule: Check-out · Break · Menu)
                                   on a break    End break · Check-out · Menu
                                   done          My day · Leave · Menu
Check-in / Check-out → a one-time link to the camera page. Leave → apply (one-time link to a form) · balance · status.
Menu → a list: their attendance, day, week, salary, language, and the requests, which are short conversations (flows.py).
Approvers tap Approve / Reject on the leave or request they received.
An Owner / HR / Branch manager with this WhatsApp number gets the employer menu instead (employer.py); if they are also staff,
"me" and every staff button reach their own buttons.
Every text a staff member reads comes from i18n.py in their language; what approvers and employers read stays English."""
import logging
import re

from app.staff_attendance import (
    approval, breaks, clock, db, employer, flows, i18n, leave, links, location, officeqr, requests, staffinfo, staffview,
    tokens, wa, welcome,
)
from app.staff_attendance.checkin import CHECK_LINK_MIN, LEAVE_LINK_MIN

logger = logging.getLogger(__name__)

# A message sent more than 24 hours ago is ignored: the ids we have seen are forgotten after 7 days, so an old signed webhook
# sent again later would otherwise be handled again.
OLD_MESSAGE = 24 * 3600
# Never answered: a 👍 on "Checked in ✅" (or taking it back), WhatsApp's own notes, types the API can't show us.
IGNORE = {"reaction", "system", "unsupported", "ephemeral", "unknown"}
# One short line instead of the whole menu. Documents are not here: an employer sends the staff Excel as a document.
MEDIA = {"image", "sticker", "audio", "video"}

# Button ids stay short and never change: reminders (jobs.py) and old chats send "in" / "out" too. Titles: i18n "btn.<id>".
SMART = {"none": ["in", "leave", "menu"], "in": ["out", "leave", "menu"], "done": ["day", "leave", "menu"],
         "brk": ["bkend", "out", "menu"]}
ON_A_BREAK_SHIFT = ["out", "brk", "menu"]  # WhatsApp allows 3 buttons, so Leave is typed then
# A feature switched off (Features ON / OFF): its buttons and menu rows are gone, its typed words and old buttons say so.
# What is already waiting is not touched: it can still be decided or cancelled, and a running break can be ended.
SWITCH_OF = {"leave": "leave_on", "lv:ask": "leave_on", "me:perm": "permission_on", "me:fix": "correction_on",
             "me:req": "other_requests_on", "brk": "breaks_on", "me:sal": "salary_on"}
# typed words that do the same as a tap
WORDS = {word: act for act, words in {
    "menu": ["menu", "மெனு"],
    "me:day": ["my day", "today"],
    "me:att": ["my attendance", "attendance"],
    "me:hol": ["holiday", "holidays", "holiday list"],
    "me:sal": ["salary", "my salary", "salary details"],
    "leave": ["leave", "லீவு"],
    "lv:ask": ["apply leave"],
    "lv:bal": ["leave balance", "balance"],
    "lv:my": ["leave status"],
    "me:perm": ["permission"],
    "me:fix": ["correction", "correction request"],
    "me:req": ["raise a request", "request"],
    "me:rqs": ["my requests"],
    "me:wk": ["my week", "my shifts", "shifts", "my shift", "week"],
    "me:dash": ["dashboard", "my dashboard", "web login"],
    "brk": ["break", "lunch", "break start", "start break", "lunch break", "இடைவேளை"],
    "bkend": ["break end", "end break", "break over", "back from break", "இடைவேளை முடிவு"],
    "me:lang": ["language", "change language", "மொழி"],
    "lang:en": ["english"],
    "lang:ta": ["tamil", "தமிழ்"],
    welcome.AGREE: ["i agree", "agree", "சம்மதம்"],
}.items() for word in words}
CHECK = {"in": "in", "check in": "in", "checkin": "in", "out": "out", "check out": "out", "checkout": "out"}
CODE = re.compile(r"(in|check ?in|out|check ?out|code)\s*([0-9]{6})")
GOOD = re.compile(r"good (morning|afternoon|evening)")


def is_word(typed: str) -> bool:
    """Typed words that end a conversation in the middle (flows.py) instead of being taken as its answer.
    "today" is left out: it is an answer to "Which day?"."""
    return bool((typed in WORDS and typed != "today") or typed in CHECK or typed in ("hello", "hey", "my leave", "வணக்கம்")
                or re.fullmatch("hi+", typed) or GOOD.match(typed) or CODE.fullmatch(typed))


# ---------- one message in ----------

def handle(company: dict, msg: dict) -> None:
    if str(msg.get("timestamp") or "").isdigit() and clock.now() - int(msg["timestamp"]) > OLD_MESSAGE:
        logger.warning("attendance: message %s for company %s ignored: over 24 hours old", str(msg["id"])[:80], company["id"])
        return
    if db.already_seen(msg["id"]) or msg["type"] in IGNORE:  # Meta can send the same message twice
        return
    phone = msg["from"]
    db.touch_contact(company["id"], phone, clock.now())  # whoever writes to us can get free-text replies for 24 hours
    if company["status"] == "suspended":  # one line back, nothing recorded, the data stays
        lang = i18n.lang_of(db.staff_by_phone(company["id"], phone))
        wa.send(company, phone, wa.text(i18n.t(lang, "paused", company=company["name"])), even_if_paused=True)
        return
    answer = _answer(company, phone, msg) or []
    for message in [answer] if isinstance(answer, dict) else answer:
        wa.send(company, phone, message)


def _tapped(msg: dict) -> str | None:
    """The id of the button or list row; the payload of a template's button (Approve / Reject, I agree / Language)."""
    if msg["type"] == "button":
        return msg["button"].get("payload")
    tap = msg["interactive"] if msg["type"] == "interactive" else {}
    return tap[tap["type"]]["id"] if tap.get("type") in ("button_reply", "list_reply") else None


def _answer(company: dict, phone: str, msg: dict) -> dict | list[dict] | None:
    """The message or messages to send back; None = nothing, or already sent."""
    tapped, text = _tapped(msg), msg["text"]["body"].strip() if msg["type"] == "text" else ""
    typed, raw = text.lower(), text[:300]

    # an approver, who may or may not be staff
    if decision := re.fullmatch(r"(lv|rq):([ar]):([0-9]+)", tapped or ""):
        decide = leave.decide if decision[1] == "lv" else requests.decide
        who = approval.decider_name(company, phone)
        return wa.text(decide(company, int(decision[3]), decision[2] == "a", who, phone)["message"])

    # after their last working day staff are like an unknown number (records and selfies stay)
    found = db.staff_by_phone(company["id"], phone)
    staff = None if found and found["left_on"] and found["left_on"] < clock.today() else found
    boss = employer.who(company, phone)
    lang = i18n.lang_of(found)  # someone who left still reads the language they picked
    if msg["type"] in MEDIA and (found or boss):
        return wa.text(i18n.t(lang, "media.hi"))
    if boss and employer.handle(company, boss, msg, tapped=tapped, typed=typed, raw=raw, staff=staff, is_staff_word=is_word):
        return None
    if not staff:
        return wa.text(i18n.t(lang, "notStaff", company=company["name"]))
    staff["last_msg_at"] = clock.now()
    db.set_staff(company["id"], staff["id"], {"last_msg_at": staff["last_msg_at"]})

    act = tapped or WORDS.get(typed)
    if not_ready := _first_time(company, staff, act, typed):
        return not_ready
    if chat := flows.current(company, staff, tapped=tapped, typed=typed, is_word=is_word):  # in the middle of a request
        if tapped == "fl:x" or typed in ("cancel", "stop", "ரத்து"):
            return flows.cancel(company, staff)
        return flows.step(company, staff, chat, tapped=tapped, text=raw)
    if act and act.startswith("fl:"):  # a button of a conversation that has ended
        return greet(company, staff)
    if _switched_off(company, act):
        return wa.text(i18n.of(staff)("feat.off"))
    if act in ACTIONS:
        return ACTIONS[act](company, staff)
    if act == "menu":
        return menu(company, staff, bool(boss))
    if take_back := re.fullmatch(r"(lv|rq):c:([0-9]+)", act or ""):
        return wa.text((leave if take_back[1] == "lv" else requests).cancel(company, staff, int(take_back[2])))
    if typed == "my leave":
        return _waiting_leave(company, staff, leave.my_leave_text(company, staff))
    return _check(company, staff, act, typed)


def _first_time(company: dict, staff: dict, act: str | None, typed: str) -> dict | None:
    """Language, then consent. Also any time later: Menu → Language, the welcome's buttons."""
    if act in ("lang:en", "lang:ta"):
        lang = act[5:]
        welcome.set_lang(company, staff, lang)
        done = i18n.t(lang, "lang.set")
        return greet(company, staff, before=done) if staff["consent_at"] else welcome.consent_message(company, staff, done)
    if act in ("me:lang", welcome.LANG):
        db.end_chat(company["id"], staff["phone"])
        return welcome.lang_picker()
    if act == welcome.AGREE:
        welcome.agree(company, staff)
        return greet(company, staff, before=i18n.of(staff)("consent.thanks"))
    if not staff["lang"]:
        return welcome.lang_picker()
    if not staff["consent_at"]:
        checking_in = act in ("in", "out") or re.match(r"(in|check ?in|out|check ?out|code)\b", typed, re.ASCII)
        return welcome.consent_message(company, staff, i18n.of(staff)("consent.first") if checking_in else "")
    return None


# ---------- the buttons ----------

def _btns(tr, ids: list[str]) -> list[dict]:
    return [{"id": i, "title": tr(f"btn.{i}")} for i in ids]


def _switched_off(company: dict, act: str | None) -> bool:
    return act in SWITCH_OF and not company[SWITCH_OF[act]]


def _with_leave(company: dict, ids: list[str]) -> list[str]:
    return ids if company["leave_on"] else [i for i in ids if i != "leave"]


def _smart(company: dict, staff: dict, state: str) -> list[dict]:
    """The buttons that fit where they are in their day (staffinfo.day_state)."""
    breaks_now = state == "in" and company["breaks_on"] and breaks.allowed(company, staff, clock.now())
    return _btns(i18n.of(staff), ON_A_BREAK_SHIFT if breaks_now else _with_leave(company, SMART[state]))


def greet(company: dict, staff: dict, typed: str = "", before: str = "") -> dict:
    """ "Hi", or anything we don't understand. before: a line above it."""
    tr, state, good = i18n.of(staff), staffinfo.day_state(company, staff), GOOD.match(typed)
    body = tr("greet.done" if state == "done" else "greet.ask", hello=tr("hello", part=good and good[1]), name=staff["name"])
    return wa.buttons(f"{before}\n\n{body}" if before else body, _smart(company, staff, state))


def menu(company: dict, staff: dict, boss: bool = False) -> dict:
    """The Menu list. An employer who is also staff gets one more row, back to Today · Approvals · Staff."""
    tr = i18n.of(staff)
    ids = [i for i in ("att", "day", "perm", "fix", "wk", "sal", "req", "rqs", "lang")
           if not _switched_off(company, f"me:{i}") and (i != "sal" or company["staff_salary_on"])]
    rows = [(f"me:{i}", f"menu.{i}") for i in ids] + ([("em:home", "menu.boss")] if boss else [])
    return wa.menu(tr("menu.body"), tr("menu.button"), [{"id": i, "title": tr(key), "description": tr(f"{key}.d")} for i, key in rows])


def _cancel_picker(tr, items: list[dict]) -> dict:
    """Up to 3 cancel buttons. WhatsApp needs different titles, so when two would read the same (two requests of one kind on one
    day), or there are more than 3, the same choices come as a numbered list. items: [{"id", "title", "description"}]"""
    if len(items) <= 3 and len({wa.cut(i["title"], 20) for i in items}) == len(items):
        return wa.buttons(tr("cancel.ask"), items)
    rows = [{**item, "title": f"{n}. {item['title']}"} for n, item in enumerate(items, 1)]
    return wa.menu(tr("cancel.ask"), tr("cancel.pick"), rows, tr("cancel.pick"))


# ---------- their own information, and asking ----------

def _attendance(company: dict, staff: dict) -> list[dict]:
    """The month as text, then the link to their own dashboard (the Menu list has no room for a row of its own)."""
    month = wa.text(staffinfo.attendance_text(company, staff))
    return [month, staffview.link_message(company, staff)] if company["staff_dash_on"] else [month]


def _my_day(company: dict, staff: dict) -> dict:
    tr, state = i18n.of(staff), staffinfo.day_state(company, staff)
    again = [{"id": "in", "title": tr("btn.inAgain")}, *_btns(tr, _with_leave(company, ["leave", "menu"]))]
    return wa.buttons(staffinfo.my_day_text(company, staff), again if state == "done" else _smart(company, staff, state))


def _break(what, company: dict, staff: dict) -> dict:
    r = what(company, staff, clock.now())  # no selfie, no location: breaks.py
    return wa.buttons(r["text"], _smart(company, staff, r["state"]))


def _short_time(hhmm: str) -> str:
    """ "15:30" → "3:30pm", "09:00" → "9am" (a cancel button has 20 characters)"""
    h, m = hhmm.split(":")
    return f"{int(h) % 12 or 12}{'' if m == '00' else f':{m}'}{'am' if int(h) < 12 else 'pm'}"


def _my_requests(company: dict, staff: dict) -> list[dict]:
    tr, mine = i18n.of(staff), requests.status_text(company, staff)

    def item(r: dict) -> dict:
        time = _short_time(r["from_time"]) if r["kind"] == "permission" and r["from_time"] else ""
        return {"id": f"rq:c:{r['id']}", "title": tr("cancel.req", kind=r["kind"], day=leave.pretty(r["day"]), time=time),
                "description": requests.label(r, i18n.lang_of(staff))}

    return [wa.text(mine["text"]), *([_cancel_picker(tr, [item(r) for r in mine["pending"]])] if mine["pending"] else [])]


def _waiting_leave(company: dict, staff: dict, mine: dict) -> list[dict]:
    """mine: {text, pending} of leave.status_text or my_leave_text."""
    tr = i18n.of(staff)
    items = [{"id": f"lv:c:{lv['id']}", "title": tr("cancel.leave", day=leave.pretty(lv["from_day"])),
              "description": lv["type"] + (tr("half", half=lv["half"]) if lv["half_day"] else "")} for lv in mine["pending"]]
    return [wa.text(mine["text"]), *([_cancel_picker(tr, items)] if items else [])]


def _leave_menu(_company: dict, staff: dict) -> dict:
    tr = i18n.of(staff)
    return wa.buttons(tr("leave.menu"), [{"id": i, "title": tr(key)} for i, key in
                                         (("lv:ask", "leave.apply"), ("lv:bal", "leave.balance"), ("lv:my", "leave.status"))])


def _leave_form(company: dict, staff: dict) -> dict:
    tr, limited = i18n.of(staff), any(b["allowed"] is not None for b in leave.balances(company, staff).values())
    link = _new_link(company, staff, "leave", LEAVE_LINK_MIN)
    return wa.link_button(tr("leave.link", bal=limited, min=LEAVE_LINK_MIN), tr("leave.linkBtn"), link)


ACTIONS = {
    "me:perm": lambda company, staff: flows.start(company, staff, "permission"),
    "me:fix": lambda company, staff: flows.start(company, staff, "correction"),
    "me:req": lambda company, staff: flows.start(company, staff, "other"),
    "me:rqs": _my_requests,
    "me:att": _attendance,
    "me:day": _my_day, "day": _my_day,
    "me:dash": staffview.link_message,
    "me:hol": lambda company, staff: wa.text(staffinfo.holiday_text(company, staff)),
    "me:wk": lambda company, staff: wa.text(staffinfo.week_text(company, staff)),
    "me:sal": lambda company, staff: wa.text(staffinfo.salary_text(company, staff)),
    "brk": lambda company, staff: _break(breaks.start, company, staff),
    "bkend": lambda company, staff: _break(breaks.end, company, staff),
    "leave": _leave_menu,
    "lv:ask": _leave_form,
    "lv:bal": lambda company, staff: wa.text(leave.balance_text(company, staff)),
    "lv:my": lambda company, staff: _waiting_leave(company, staff, leave.status_text(company, staff)),
}


# ---------- check in / out ----------

def _new_link(company: dict, staff: dict, kind: str, minutes: int, qr_ok: bool = False) -> str:
    token = tokens.new()
    db.add_link(token, company["id"], staff["id"], kind, clock.now() + minutes * 60, qr_ok)
    return links.url("l" if kind == "leave" else "c", token)


def _check(company: dict, staff: dict, tapped: str | None, typed: str) -> dict:
    """The link to the camera page, or the greeting when it is not about checking in or out. "CODE 482913" = the code from the
    office screen (scanning its QR types this in for them): it checks them in, or out when they are checked in. "IN 482913" and
    "OUT 482913" typed by hand work too."""
    tr, t, cid = i18n.of(staff), clock.now(), company["id"]
    scanned = CODE.fullmatch(typed)
    word, code = (scanned[1], scanned[2]) if scanned else (tapped or typed, None)
    checked_in = db.open_check_in(cid, staff["id"], t)
    kind = ("out" if checked_in else "in") if scanned and word == "code" else CHECK.get(word)
    if not kind:
        return greet(company, staff, typed)
    office = location.office_for(company, staff)
    qr_mode = bool(office and office["qr_on"]) and not staff["field_staff"]
    if qr_mode and code and not officeqr.check(company, staff, code, t):
        return wa.text(tr("qr.bad"))
    if kind == "in" and checked_in:
        state = staffinfo.day_state(company, staff)
        return wa.buttons(tr("already.in", time=clock.nice(checked_in["at"])), _smart(company, staff, state))
    if kind == "out" and not checked_in:
        last = db.last_mark(cid, staff["id"])
        if last and last["kind"] == "out" and t - last["at"] < 12 * 3600:
            again = [{"id": "in", "title": tr("btn.inAgain")}, *_btns(tr, ["day", "menu"])]
            return wa.buttons(tr("already.out", time=clock.nice(last["at"])), again)
    qr_ok = qr_mode and code is not None  # the code was checked above
    body = tr("checkLink", kind=kind, selfie=bool(company["selfie_on"]), wifi=bool(company["wifi_check_on"]), qr_ok=qr_ok,
              qr_mode=qr_mode, min=CHECK_LINK_MIN)
    return wa.link_button(body, tr(f"checkBtn.{kind}"), _new_link(company, staff, kind, CHECK_LINK_MIN, qr_ok))
