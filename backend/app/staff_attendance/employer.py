"""The employer's side of the WhatsApp bot: for the Owner, HR and branch managers (a row of `users` with this WhatsApp number).
English only. What each of them may see and do is checked here and again in admin.py; a branch manager: their own office only.

  "Hi"     Today (who is in, late, on leave ...) · Approvals (all at once, or one by one) · Staff (add, remove, list)
  "menu"   the longer list: also the office location, rules, leave types, holidays, reports (Excel), features, language
  a file   an Excel / .csv with staff: a summary with the problem lines, then "Yes, add"
  a pin    a shared location: the office's map point

An employer who is also on staff reaches their own buttons with "me", "in", "out" and every staff button.
A conversation in steps is a row of `chats` (flow "em_..."), forgotten after 15 minutes. Every change goes through admin.py,
which writes the change log. Salaries are never shown in a message, only in the salary file."""
import base64
import hashlib
import re
from typing import NamedTuple
from urllib.parse import parse_qsl, urlencode

from app.staff_attendance import admin, audit, clock, days, db, excel, leave, links, requests, shifts, staffimport, wa
from app.staff_attendance.access import Ctx
from app.staff_attendance.clock import add_days, long_day, month_name, nice, num, weekday_of
from app.staff_attendance.flows import IDLE, parse_date
from app.staff_attendance.leave import pretty

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Buttons. Never rename an "em:" id: old chats keep their buttons.
CANCEL, HOME, MENU = ("em:x", "Cancel"), ("em:home", "Menu"), ("em:menu", "Menu")
TODAY, APPROVALS, ONE_BY_ONE = ("em:today", "Today"), ("em:appr", "Approvals"), ("em:one", "Review one by one")
ADD_STAFF, STAFF_LIST = ("em:add", "Add staff"), ("em:list", "Staff list")

# typed words that do the same as a tap
WORDS = {word: act for act, words in {
    "em:home": ["hi", "hello", "hey", "employer menu"],
    "em:menu": ["menu", "owner menu", "main menu"],
    "em:loc": ["set office location", "office location"],
    "em:rules": ["rules", "rules & shifts", "rules and shifts", "shifts"],
    "em:lt": ["leave types"],
    "em:hol": ["holidays", "holiday", "holiday list"],
    "em:holadd": ["add holiday"],
    "em:rep": ["reports", "report"],
    "em:rep:m": ["monthly report"],
    "em:rep:s": ["salary report"],
    "em:feat": ["features", "feature on/off", "feature on off"],
    "em:lang": ["language"],
    "em:today": ["today", "summary", "today summary"],
    "em:appr": ["approvals", "approval", "approve", "pending", "approve all"],
    "em:one": ["review one by one"],
    "em:staff": ["staff"],
    "em:add": ["add staff"],
    "em:rem": ["remove staff"],
    "em:list": ["staff list", "list staff"],
}.items() for word in words}
ME = {"me", "my menu", "staff menu", "my buttons"}


class Message(NamedTuple):
    """What came in, as the pages and steps below need it."""
    phone: str
    tapped: str | None   # the id of a button or list row
    raw: str             # typed text as it was written
    staff: dict | None   # their own staff row, when the employer is also on staff
    pin: dict | None     # a shared location {"lat", "lng"}
    document: dict | None


def who(company: dict, phone: str) -> Ctx | None:
    """The person with this WhatsApp number, None = not an employer."""
    u = db.user_by_phone(company["id"], phone)
    return Ctx(u, db.company_by_id(company["id"])) if u else None


def _word(typed: str) -> str | None:
    if typed in WORDS:
        return WORDS[typed]
    if re.fullmatch(r"hii+|good (morning|afternoon|evening)\b.*", typed, re.ASCII):
        return "em:home"
    return "em:addline" if re.match(r"add\b.*[0-9]{5}", typed, re.ASCII) else None  # "add Ravi 9876543210 Chennai" straight away


# ---------- small helpers ----------

def _buttons(body: str, *choices: tuple[str, str]) -> dict:
    return wa.buttons(body, [{"id": i, "title": title} for i, title in choices])


def _list(body: str, button: str, rows: list[tuple], title: str) -> dict:
    """rows: (id, title) or (id, title, description)"""
    return wa.menu(body, button, [dict(zip(("id", "title", "description"), r)) for r in rows], title)


def _office_note(ctx: Ctx) -> str:
    """ " · Chennai" for a branch manager: every number they see is about that office."""
    if not ctx.branch_id:
        return ""
    office = db.branch(ctx.company["id"], ctx.branch_id)
    return f" · {office['name'] if office else 'your branch'}"


def _save_chat(ctx: Ctx, m: Message, flow: str, step: str, data: dict | None = None) -> None:
    db.set_chat(ctx.company["id"], m.phone, flow, step, data or {}, clock.now())


def _on_off(value) -> str:
    return "ON" if value else "OFF"


def _people(n: int) -> str:
    return "person" if n == 1 else "people"


def _to_decide(ctx: Ctx) -> list[dict]:
    """Leave and requests waiting that THEY may decide."""
    return [it for it in admin.pending_items(ctx) if it["how"]]


# ---------- Hi, and "menu": the longer list ----------

def _greeting(ctx: Ctx, m: Message, waiting: int, question: str) -> str:
    return (f"Hi {ctx.user['name']}! {ctx.company['name']}{_office_note(ctx)}\n"
            + (f"📝 {waiting} waiting for your OK.\n" if waiting else "") + question
            + ("\n\nYour own check-in: type *me*." if m.staff else ""))


def _home(ctx: Ctx, m: Message) -> dict:
    return _buttons(_greeting(ctx, m, len(_to_decide(ctx)), "What do you want to see?"), TODAY, APPROVALS, ("em:staff", "Staff"))


def _menu(ctx: Ctx, m: Message) -> dict:
    """Rows a role may not use are left out (WhatsApp shows at most 10)."""
    waiting = len(_to_decide(ctx))
    rows = [
        ("em:today", "Today", "In · Late · On leave · Absent · Flags"),
        ("em:appr", "Approvals", f"{waiting} waiting for your OK" if waiting else "Leave and requests waiting for you"),
        ("em:staff", "Staff", "Add, remove, staff list, Excel import" if ctx.can("staff_add") else "Staff list"),
        ctx.can("offices") and ("em:loc", "Set office location", "Stand in the office and share your location"),
        ("em:rules", "Rules & shifts", "Shifts, late after, check-in rules"),
        ("em:lt", "Leave types", "Days a year, carry forward, loss of pay"),
        ("em:hol", "Holidays", 'See the list, add one ("25 Dec Christmas")' if ctx.can("holidays") else "Holidays coming up"),
        ("em:rep", "Reports", "Monthly report · Salary report (Excel)" if ctx.pay_ok() else "Monthly report (Excel)"),
        ctx.can("features") and ("em:feat", "Feature ON/OFF", "Surprise checks, office QR, selfie, staff salary view"),
        ("em:lang", "Language", "English / தமிழ்"),
    ]
    return _list(_greeting(ctx, m, waiting, "Pick what you need from the menu."), "Open menu", [r for r in rows if r], "Menu")


# ---------- Today ----------

def _today_rows(ctx: Ctx) -> list[dict]:
    return days.build_days(ctx.company, clock.today(), clock.today(), ctx.branch_id)


def _today(ctx: Ctx, _m: Message) -> dict:
    n = days.group_counts(_today_rows(ctx))
    body = (f"📊 *Today {nice(clock.now())}*{_office_note(ctx)}\n"
            f"In: {n['in']} · Late: {n['late']} · On leave: {n['leave']} · Absent: {n['absent']} · Flags: {n['flags']}\n"
            f"Not in yet (later shift): {n['notyet']} · Off today: {n['off']}\n\nTap *See names* to see who.")
    rows = [(f"em:t:{key}", f"{group['title']} ({n[key]})") for key, group in days.GROUPS.items()]
    return _list(body, "See names", [*rows, ("em:home", "Back to menu")], "Today")


def _flags_today(ctx: Ctx) -> dict[int, list[str]]:
    """Staff id → what is waiting for review."""
    out: dict[int, list[str]] = {}
    for mark in db.marks_between(ctx.company["id"], clock.today(), clock.today(), ctx.branch_id):
        if mark["review"] == "needs_review":
            out.setdefault(mark["staff_id"], []).append(mark["flags"] or "Needs review")
    return out


def _flag_line(r: dict, flags: dict[int, list[str]]) -> str:
    found = list(flags.get(r["staff"]["id"], ["Needs review"] if r["review"] else []))
    if r["long_break_min"]:
        found.append(f"Long break {r['long_break_min']} min")
    return ": " + " · ".join(dict.fromkeys(found))


# What stands behind a name in each group (flags: from _flags_today)
DETAIL = {
    "in": lambda r, flags: f" {nice(r['first_in'])}{' (late)' if r['status'] == 'Late' else ''}",
    "late": lambda r, flags: f" {nice(r['first_in'])} ({r['late_min']} min late)",
    "leave": lambda r, flags: f" – {r['status'].removeprefix('Leave (').removesuffix(')')}",
    "absent": lambda r, flags: "",
    "flags": _flag_line,
    "notyet": lambda r, flags: f" (due by {nice(r['due_by'])})",
    "off": lambda r, flags: f" – {r['status']}",
}


def _names(ctx: Ctx, m: Message, key: str) -> dict:
    if key not in days.GROUPS:
        return _today(ctx, m)
    group, detail = days.GROUPS[key], DETAIL[key]
    flags = _flags_today(ctx) if key == "flags" else {}
    rows = [r for r in _today_rows(ctx) if group["test"](r)]
    names = "\n".join(f"• {r['staff']['name']}{detail(r, flags)}" for r in rows[:80]) or "Nobody."
    more = f"\n… and {len(rows) - 80} more (see the panel)" if len(rows) > 80 else ""
    text = f"*{group['title']} today ({len(rows)})*{_office_note(ctx)}\n{names}{more}"
    return _buttons(text, TODAY, HOME) if len(text) <= 1000 else wa.text(wa.cut(text, 4000))


# ---------- Approvals ----------
# "Approve all" approves exactly the list it was shown with: its button carries a short fingerprint of that list, and only
# the button of the list saved last works. An older one says the list changed and shows it again.

LIST_CHANGED = "That list has changed (or was closed), so nothing was approved. Here it is now:\n\n"


def _fingerprint(keys: list[str]) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(",".join(keys).encode()).digest()).decode()[:10]


def _approvals(ctx: Ctx, m: Message, before: str = "") -> dict:
    items = admin.pending_items(ctx)
    can = [it for it in items if it["how"]]
    others = len(items) - len(can)
    note = f"\n{others} more waiting for someone else (your own, or the final OK from HR)." if others else ""
    if not can:
        return _buttons(f"{before}✅ Nothing waiting for you.{note}", TODAY, HOME)
    keys = [it["key"] for it in can]
    version = _fingerprint(keys)
    _save_chat(ctx, m, "em_appr", "pick", {"keys": keys, "v": version})
    body, shown = f"{before}📝 *{len(can)} pending*", 0
    for it in can:
        line = f"\n{shown + 1}. {it['staff']['name']} · {it['type']} · {it['when']}{' (your OK, then HR)' if it['how'] == 'first' else ''}"
        if len(body) + len(line) > 880:
            break
        body, shown = body + line, shown + 1
    if shown < len(can):
        body += f"\n… and {len(can) - shown} more"
    return _buttons(body + note, (f"em:all:{version}", f"Approve all ({len(can)})"), ONE_BY_ONE, HOME)


def _old_list(ctx: Ctx, m: Message) -> dict:
    return _approvals(ctx, m, LIST_CHANGED)


def _approve_all(ctx: Ctx, m: Message, _step: str, d: dict) -> dict | None:
    if not re.fullmatch(r"em:all(:[\w-]+)?", m.tapped or "", re.ASCII):
        return None
    if m.tapped != f"em:all:{d['v']}":
        return _old_list(ctx, m)
    db.end_chat(ctx.company["id"], m.phone)
    if not ctx.can("leave"):
        return _rights_gone()
    first = sum(it["how"] == "first" and it["key"] in d["keys"] for it in admin.pending_items(ctx))
    r = admin.approve_all(ctx, {"items": ",".join(d["keys"])})
    return _buttons(f"✅ Approved {r['done']}." + (f" ({first} sent on to HR for the final OK.)" if first else "")
                    + (f"\n{r['skipped']} could not be approved (already decided, or not yours to decide)." if r["skipped"] else ""),
                    APPROVALS, HOME)


def _card(ctx: Ctx, _m: Message, after: str | None = None, before: str = "") -> dict:
    """One item with Approve / Reject / Next. after: the key of the item shown last (Next). before: the result of that one."""
    can = _to_decide(ctx)
    if not can:
        return _buttons(f"{before}✅ Nothing more waiting for you.", TODAY, HOME)
    i = next((n + 1 for n, it in enumerate(can) if it["key"] == after), 0)
    if i >= len(can):
        return _buttons(f"{before}That was the last one. {len(can)} still waiting for you.", ("em:one", "Start again"), APPROVALS, HOME)
    it = can[i]
    body = (f"{before}*{it['staff']['name']}* · {it['type']}\n{it['when']}"
            + (f"\nReason: {it['reason']}" if it["reason"] else "")
            + (f"\nBalance: {it['bal']}" if it["bal"] and it["bal"] != "-" else "")
            + ("\nYour OK, then HR gives the final OK." if it["how"] == "first" else "") + f"\n({i + 1} of {len(can)})")
    return _buttons(body, (f"em:a:{it['key']}", "Approve"), (f"em:r:{it['key']}", "Reject"), (f"em:n:{it['key']}", "Next"))


def _decide(ctx: Ctx, m: Message, answer: str, key: str) -> dict:
    if answer == "n":
        return _card(ctx, m, after=key)
    return _card(ctx, m, before=f"{_decide_one(ctx, key, answer == 'a')}\n\n")


def _decide_one(ctx: Ctx, key: str, approve: bool) -> str:
    """Decide as this person (role, own office, never their own) → the result line."""
    kind, item_id = key[0], int(key[2:])
    it = next((x for x in admin.pending_items(ctx) if x["key"] == key), None)
    if not it:
        row = (db.leave_by_id if kind == "l" else db.request_by_id)(ctx.company["id"], item_id)
        if not row or (ctx.branch_id and row["branch_id"] != ctx.branch_id):
            return "Not found."
        return f"This was already {row['status']}{' by ' + row['decided_by'] if row['decided_by'] else ''}."
    if not it["how"]:
        return ("This is your own: someone else decides it." if it["own"]
                else "You already gave the first OK; it now waits for the final OK (HR).")
    decide = leave.decide if kind == "l" else requests.decide
    return decide(ctx.company, item_id, approve, ctx.by, role=ctx.user["role"], user=ctx.user)["message"]


# ---------- Staff: the menu, the list ----------

def _not_allowed() -> dict:
    return _buttons("Adding and removing staff is done by the owner or HR.", STAFF_LIST, HOME)


def _rights_gone() -> dict:
    return _buttons("This login can no longer do this (its rights changed). Nothing was saved.", HOME)


def _counts(ctx: Ctx) -> str:
    """ "45 staff · 2 offices" of the whole company, without those who are leaving."""
    staff = sum(not s["left_on"] for s in db.staff_list(ctx.company["id"], True))
    offices = len(db.branches(ctx.company["id"]))
    return f"{staff} staff · {offices} office{'' if offices == 1 else 's'}"


def _staff(ctx: Ctx, _m: Message) -> dict:
    if not ctx.can("staff_add"):
        n = len(db.staff_list(ctx.company["id"], True, ctx.branch_id))
        return _buttons(f"👥 *Staff*{_office_note(ctx)} · {n} people\nAdding and removing staff is done by the owner or HR.",
                        STAFF_LIST, HOME)
    return _buttons(f"👥 *Staff*{_office_note(ctx)}\n{_counts(ctx)}"
                    + ("\nYou can add and remove staff of your own office only." if ctx.branch_id else "")
                    + "\n\nTo add many at once, send an Excel file (.xlsx or .csv) here with the columns "
                      "Name, Phone, Branch, Team, Shift, Joined"
                    + (", Salary." if ctx.can("salary") else "."), ADD_STAFF, ("em:rem", "Remove staff"), STAFF_LIST)


def _staff_line(ctx: Ctx, s: dict) -> str:
    office = " · field" if s["field_staff"] else f" · {s['branch_name']}" if s["branch_name"] and not ctx.branch_id else ""
    return f"• {s['name']} · {staffimport.show_phone(s['phone'])}{office}{' · last day ' + pretty(s['left_on']) if s['left_on'] else ''}"


def _staff_list(ctx: Ctx, _m: Message) -> dict:
    everyone = db.staff_list(ctx.company["id"], True, ctx.branch_id)
    if not everyone:
        return _buttons(f"No staff yet{_office_note(ctx)}.", *([ADD_STAFF] if ctx.can("staff_add") else []), HOME)
    lines: dict[str, list[str]] = {}
    for s in everyone:
        lines.setdefault(s["team"] or "", []).append(_staff_line(ctx, s))
    if list(lines) == [""]:  # nobody has a team: no headings
        parts = lines[""]
    else:
        teams = sorted(lines, key=lambda team: (not team, team.casefold(), team.swapcase()))  # "No team" last
        parts = [f"\n*{team or 'No team'}*\n" + "\n".join(lines[team]) for team in teams]
    text = f"👥 *Staff ({len(everyone)})*{_office_note(ctx)}\n" + "\n".join(parts)
    if len(text) > 3900:
        text = text[:3800].rsplit("\n", 1)[0] + "\n… more on the panel (Staff & shifts)."
    return wa.text(text)


# ---------- Staff: add one, typed in one line ----------

def _start_add(ctx: Ctx, m: Message) -> dict:
    if not ctx.can("staff_add"):
        return _not_allowed()
    _save_chat(ctx, m, "em_add", "line")
    return _buttons("➕ *Add staff*\nType the person in one line: name, WhatsApp number, and if you like office, team and shift.\n"
                    "e.g. *Meena, 9876543210, Chennai, Sales, 9:30-6:30*\nor *Ravi 9876543210 Chennai branch*", CANCEL)


def _start_add_line(ctx: Ctx, m: Message) -> dict:
    return _read_line(ctx, m) if ctx.can("staff_add") else _not_allowed()


def _read_line(ctx: Ctx, m: Message) -> dict:
    r = staffimport.parse_line(ctx, m.raw)
    _save_chat(ctx, m, "em_add", "line")
    if "error" in r:
        return _buttons(f"❌ {r['error']}", CANCEL)
    p = r["person"]
    if p["errors"]:
        return _buttons("❌ " + "\n❌ ".join(p["errors"]) + "\n\nType the line again, or tap Cancel.", CANCEL)
    _save_chat(ctx, m, "em_add", "confirm", {"f": urlencode(p["f"]), "name": p["name"]})
    return _buttons(f"Add this person?\n\n{staffimport.describe(p)}", ("em:ok", "Yes, add"), ("em:again", "Change"), CANCEL)


def _add_step(ctx: Ctx, m: Message, _step: str, _d: dict) -> dict | None:
    if m.tapped == "em:again":
        _save_chat(ctx, m, "em_add", "line")
        return _buttons("Type the person again in one line, e.g. *Ravi 9876543210 Chennai*.", CANCEL)
    return None if m.tapped or not m.raw else _read_line(ctx, m)  # the line (or, at "Add this person?", a corrected line)


def _add(ctx: Ctx, d: dict) -> dict:
    f = dict(parse_qsl(d["f"], keep_blank_values=True))
    already = db.staff_by_phone(ctx.company["id"], f["phone"])
    if already and not already["left_on"]:
        return wa.text(f"❌ That number is already on staff as {already['name']}.")
    if error := admin.add_staff(ctx, f):
        return wa.text(f"❌ {error}")
    note = {
        "sent": f"Welcome message + consent sent to {d['name']}'s WhatsApp.",
        "failed": f"⚠️ The welcome message could not be sent (the WhatsApp template may not be approved yet). Ask {d['name']} to send *Hi* "
                  "to this WhatsApp number; they agree there.",
        None: f"{d['name']} has agreed before, so they can send *Hi* to check in.",
    }[next(iter(ctx.welcomes), None)]
    return _buttons(f"✅ {d['name']} added.\n{note}", ("em:add", "Add another"), STAFF_LIST, HOME)


# ---------- Staff: many from an Excel / .csv file ----------

def _read_document(ctx: Ctx, doc: dict) -> dict:
    """→ {"rows", "name"} or {"error"}: the text to show"""
    name, mime = (doc.get("filename") or "file")[:80], doc.get("mime_type") or ""
    is_csv = "csv" in mime.lower()
    if not re.search(r"\.(xlsx|csv)\Z", name, re.I) and not is_csv and "spreadsheetml" not in mime.lower():
        return {"error": '❌ This is an old Excel file (.xls). Open it in Excel and "Save as" .xlsx, then send it again.'
                if name.lower().endswith(".xls") else "To add staff from a file, send an Excel file (.xlsx) or a .csv file."}
    try:
        data = wa.media(ctx.company, doc["id"])
    except Exception as e:  # whatever went wrong between us and WhatsApp, they can only send it again
        return {"error": "❌ The file is too big (more than 5 MB)." if "too big" in str(e)
                else "❌ I could not download the file. Please send it again."}
    has_ending = re.search(r"\.\w+\Z", name, re.ASCII)
    r = staffimport.read_file(data, name if has_ending else f"{name}.{'csv' if is_csv else 'xlsx'}")
    return {"error": f"❌ {r['error']}"} if "error" in r else {"rows": r["rows"], "name": name}


def _file(ctx: Ctx, m: Message) -> dict | list[dict]:
    if not ctx.can("staff_add"):
        return wa.text("Adding staff from a file is done by the owner, HR or a branch manager.")
    f = _read_document(ctx, m.document)
    if "error" in f:
        return wa.text(f["error"])
    r = staffimport.check(ctx, f["rows"])
    if r.get("error"):
        return wa.text(f"❌ {r['error']}")
    people = r["people"]
    bad = [p for p in people if p["errors"]]
    good = len(people) - len(bad)
    body = f"📄 *{f['name']}*: {len(people)} {_people(len(people))}\n✅ {good} ready to add"
    if bad:
        body += f"\n❌ {len(bad)} with problems (not added):\n" + "\n".join(
            f"• Line {p['line']}{' (' + p['name'] + ')' if p['name'] else ''}: {'; '.join(p['errors'])}" for p in bad[:15])
    if len(bad) > 15:
        body += f"\n… and {len(bad) - 15} more"
    if not good:
        return wa.text(f"{body}\n\nFix the file and send it again.")
    _save_chat(ctx, m, "em_file", "confirm", f)
    yes = ("em:ok", f"Yes, add {good}")
    if len(body) > 960:
        return [wa.text(body), _buttons(f"Add the {good} ready {_people(good)}?", yes, CANCEL)]
    return _buttons(f"{body}\n\nAdd the {good}?", yes, CANCEL)


def _import(ctx: Ctx, d: dict) -> dict:
    r = staffimport.check(ctx, d["rows"])
    if r.get("error"):
        return wa.text(f"❌ {r['error']}")
    added = staffimport.save(ctx, r["people"], f"{d['name']} (WhatsApp)")["added"]
    not_added = len(r["people"]) - added
    welcomed = ctx.welcomes.count("sent")
    failed = len(ctx.welcomes) - welcomed
    return _buttons(
        f"✅ Added {added} staff from {d['name']}." + (f"\n{not_added} not added (fix them and send the file again)." if not_added else "")
        + (f"\nWelcome message + consent sent to {welcomed}." if welcomed else "")
        + (f"\n⚠️ {failed} could not get the welcome message (the WhatsApp template may not be approved yet): ask them to send *Hi* to this "
           "WhatsApp number." if failed else ""), STAFF_LIST, HOME)


# ---------- Staff: remove ----------

def _start_remove(ctx: Ctx, m: Message) -> dict:
    if not ctx.can("staff_add"):
        return _not_allowed()
    _save_chat(ctx, m, "em_remove", "who")
    return _buttons("➖ *Remove staff*\nType the name or WhatsApp number of the person who is leaving.", CANCEL)


def _remove_step(ctx: Ctx, m: Message, step: str, d: dict) -> dict | None:
    if step == "who":
        return _who_leaves(ctx, m)
    if step != "day":
        return None
    if m.tapped == "em:d0":
        return _confirm_remove(ctx, m, d, clock.today())
    if m.tapped == "em:dx":
        return _buttons("Type the last working day, e.g. *5 Dec* or *5/12*.", CANCEL)
    if m.tapped or not m.raw:
        return None
    day = parse_date(m.raw, clock.today())
    if not day:
        return _buttons("I could not read that date. Type it like *5 Dec* or *5/12*.", CANCEL)
    if day < add_days(clock.today(), -31):
        return _buttons("That is more than a month ago. Type a later date, or do it on the panel.", CANCEL)
    return _confirm_remove(ctx, m, d, day)


def _who_leaves(ctx: Ctx, m: Message) -> dict | None:
    people = [s for s in db.staff_list(ctx.company["id"], True, ctx.branch_id) if not s["left_on"] or s["left_on"] >= clock.today()]
    if picked := re.fullmatch(r"em:p:([0-9]+)", m.tapped or ""):
        s = next((s for s in people if s["id"] == int(picked[1])), None)
        return _ask_last_day(ctx, m, s) if s else _buttons("Not found. Type the name again.", CANCEL)
    if m.tapped or not m.raw:
        return None
    typed, digits = m.raw.strip(), re.sub(r"[^0-9]", "", m.raw)
    if len(digits) >= 4:
        found = [s for s in people if s["phone"].endswith(digits[-10:])]
    else:
        found = [s for s in people if typed.lower() in s["name"].lower()]
    exact = [s for s in found if s["name"].lower() == typed.lower()]
    hits = exact if len(exact) == 1 else found
    if not hits:
        return _buttons(f'Nobody called "{typed}" is on staff{_office_note(ctx)}. Type the name or number again.', CANCEL)
    if len(hits) == 1:
        return _ask_last_day(ctx, m, hits[0])
    if len(hits) > 10:
        return _buttons(f'{len(hits)} people match "{typed}". Type more of the name, or the number.', CANCEL)
    rows = [(f"em:p:{s['id']}", s["name"], staffimport.show_phone(s["phone"]) + (f" · {s['branch_name']}" if s["branch_name"] else ""))
            for s in hits]
    return _list(f"{len(hits)} people match. Who is leaving?", "Pick the person", rows, "Staff")


def _ask_last_day(ctx: Ctx, m: Message, s: dict) -> dict:
    _save_chat(ctx, m, "em_remove", "day", {"id": s["id"], "name": s["name"]})
    return _buttons(f"{s['name']}'s last working day?\nThey can check in up to that day. After it this number stops working for them. "
                    "Their records stay.", ("em:d0", "Today"), ("em:dx", "Another day"), CANCEL)


def _confirm_remove(ctx: Ctx, m: Message, d: dict, day: str) -> dict:
    _save_chat(ctx, m, "em_remove", "confirm", {**d, "day": day})
    return _buttons(f"Remove {d['name']}? Last working day: {pretty(day)}.", ("em:ok", "Yes, remove"), CANCEL)


def _remove(ctx: Ctx, d: dict) -> dict:
    if error := admin.remove_staff(ctx, d["id"], d["day"]):
        return wa.text(f"❌ {error}")
    return _buttons(f"✅ {d['name']} removed. Last working day: {pretty(d['day'])}.", STAFF_LIST, HOME)


# ---------- Set office location: a WhatsApp location pin → that office's map point (circle 1) ----------
# What we know so far: {"lat", "lng"} once they shared it, {"branchId"} once the office is known (0 = there is no office
# yet: this makes the first one).

def _pin_of(msg: dict) -> dict | None:
    if msg["type"] != "location":
        return None
    try:
        lat, lng = (float(msg["location"][key]) for key in ("latitude", "longitude"))
    except (KeyError, TypeError, ValueError):
        return None
    return {"lat": lat, "lng": lng} if abs(lat) <= 90 and abs(lng) <= 180 else None


def _location(ctx: Ctx, m: Message) -> dict:
    if not ctx.can("offices"):
        return _buttons("Office locations are set by the owner (as on the panel).", HOME)
    offices, d = db.branches(ctx.company["id"]), dict(m.pin or {})
    if len(offices) < 2:
        d["branchId"] = offices[0]["id"] if offices else 0
    return _next_location_step(ctx, m, d)


def _next_location_step(ctx: Ctx, m: Message, d: dict) -> dict:
    cid = ctx.company["id"]
    if "branchId" not in d:
        _save_chat(ctx, m, "em_loc", "which", d)
        rows = [(f"em:lb:{b['id']}", b["name"], f"Circle {b['radius_m']} m") for b in db.branches(cid)[:10]]
        return _list("📍 *Set office location*\nWhich office?", "Pick the office", rows, "Offices")
    b = db.branch(cid, d["branchId"]) if d["branchId"] else None
    name = b["name"] if b else "Main office"
    if "lat" not in d:
        _save_chat(ctx, m, "em_loc", "pin", d)
        return _buttons(f"📍 *Set office location: {name}*\nStand inside the office, then tap 📎 (attach) → *Location* → "
                        "*Send your current location*."
                        + ("" if b else "\nThis makes your first office, *Main office* (you can rename it on the panel)."), CANCEL)
    _save_chat(ctx, m, "em_loc", "confirm", d)
    lat, lng = d["lat"], d["lng"]
    moved = f"\nThat is {clock.pretty_distance(clock.distance_m(b['lat'], b['lng'], lat, lng))} from the point saved now." if b else ""
    return _buttons(f"Set *{name}* to this point?\n📍 {clock.fixed(lat, 5)}, {clock.fixed(lng, 5)}\n"
                    f"https://maps.google.com/?q={num(lat)},{num(lng)}{moved}\n"
                    f"Check-ins count within {b['radius_m'] if b else 150} m of it (change the circle on the panel, Offices).",
                    ("em:ok", "Yes, set it" if b else "Yes, add office"), CANCEL)


def _location_step(ctx: Ctx, m: Message, step: str, d: dict) -> dict | None:
    picked = re.fullmatch(r"em:lb:([0-9]+)", m.tapped or "")
    if step == "which" and picked and db.branch(ctx.company["id"], int(picked[1])):
        return _next_location_step(ctx, m, {**d, "branchId": int(picked[1])})
    return _next_location_step(ctx, m, {**d, **m.pin}) if m.pin else None


def _set_location(ctx: Ctx, d: dict) -> dict:
    if d["branchId"]:
        error = admin.set_branch_point(ctx, d["branchId"], d["lat"], d["lng"])
    else:
        error = admin.add_branch(ctx, {"name": "Main office", "latlng": f"{num(d['lat'])}, {num(d['lng'])}", "radius_m": "150"})
    if error:
        return _buttons(f"❌ {error}", HOME)
    name = db.branch(ctx.company["id"], d["branchId"])["name"] if d["branchId"] else "Main office"
    return _buttons(f"✅ {name}: office location saved. Check-ins are measured from this point from now on.", MENU)


# ---------- Rules & shifts, Leave types: shown here, changed on the panel ----------

def _shift_line(row: dict, default: dict | None) -> str:
    sh = shifts.shape(row)
    late_after = sh["win_end"] if sh["flexible"] else f"{sh['grace']} min"
    return (f"• {row['name']}{' (default)' if default and row['id'] == default['id'] else ''}: {sh['label']}"
            + (f" · late after {late_after}" if late_after else "") + f" · {row['people']} {_people(row['people'])}")


def _rules(ctx: Ctx, _m: Message) -> list[dict]:
    c = db.company_by_id(ctx.company["id"])
    default = db.default_shift(c["id"])
    surprise = f"ON (up to {c['surprise_per_day']} a shift, {c['surprise_answer_min']} min to answer)" if c["surprise_on"] else "OFF"
    settings = f" and {links.panel('/settings')} (rules)" if ctx.can("settings") else ""
    text = "\n".join([
        "⚙️ *Rules & shifts*", "", "*Shifts*", *(_shift_line(row, default) for row in db.shifts(c["id"])), "", "*Rules*",
        f"• Selfie at check-in: {_on_off(c['selfie_on'])} · Office WiFi check: {_on_off(c['wifi_check_on'])}",
        f"• Check-in surely outside the office: {'refused' if c['refuse_outside'] else 'marked and flagged'}",
        f"• Surprise checks: {surprise}",
        f"• Permission: at most {clock.hm((c['permission_max_min'] or 120) * 60)} · "
        f"Approvals: {'Manager → HR (two levels)' if c['two_level'] else 'one level'}",
        f"• Check-out reminder {c['remind_out_min']} min after the shift · \"Forgot check-out\" after {c['forgot_out_min']} min",
        f"• Working a weekly off pays {num(c['offday_pay_x'])}× extra, a holiday {num(c['holiday_pay_x'])}× (0× = comp-off)",
        "", f"To change these, open the panel: {links.panel('/staff')} (shifts){settings}."])
    return [wa.text(wa.cut(text, 4000)), _buttons("Anything else?", MENU)]


def _leave_type_line(t: dict) -> str:
    if t["kind"] == "comp_off":
        allowed = "earned by working a weekly off / holiday"
    elif t["per_year"]:
        allowed = f"{num(t['per_year'])} days a year" + (f", carry forward up to {num(t['carry_max'])}" if t["carry_max"] else "")
    else:
        allowed = "no yearly limit"
    return f"• {t['name']}: {allowed}{'' if t['paid'] else ' · loss of pay (unpaid)'}"


def _leave_types(ctx: Ctx, _m: Message) -> dict:
    lines = "\n".join(_leave_type_line(t) for t in db.leave_types(ctx.company["id"])) or "None yet."
    how = (f"To add or change one, open the panel: {links.panel('/leave')}" if ctx.can("leave_types")
           else "Leave types are set by the owner or HR.")
    return _buttons(f"📝 *Leave types*\n{lines}\n\n{how}", MENU)


# ---------- Holidays: the list; Owner / HR add one as "25 Dec Christmas", read back first ----------

def _holidays(ctx: Ctx, _m: Message) -> dict:
    """Only the TAP on "Add holiday" starts the typing step: just looking at the list must not turn the next typed words (an
    owner who is also staff typing "in" or "me") into a holiday."""
    coming = [h for h in db.holidays(ctx.company["id"]) if h["day"] >= clock.today()][:20]
    lines = "\n".join(f"• {weekday_of(h['day'])} {long_day(h['day'])}: {h['name']}" for h in coming) or "None coming up."
    body = f"🎉 *Holidays*\n{lines}"
    if not ctx.can("holidays"):
        return _buttons(body, MENU)
    return _buttons(f"{wa.cut(body, 900)}\n\nTo add one, tap *Add holiday*.", ("em:holadd", "Add holiday"), MENU)


def _start_holiday(ctx: Ctx, m: Message) -> dict:
    if not ctx.can("holidays"):
        return _buttons("Holidays are added by the owner or HR.", HOME)
    _save_chat(ctx, m, "em_hol", "add")
    return _buttons("Type the date and the name, like *25 Dec Christmas*.", CANCEL)


def parse_holiday(raw: str) -> dict | None:
    """ "25 Dec Christmas", "Dec 25 Christmas", "25/12 Christmas", "25 Dec 2026 Christmas" → {"day", "name"} """
    words, today = raw.split(), clock.today()
    for k in range(min(3, len(words) - 1), 0, -1):
        typed = " ".join(words[:k])
        day = parse_date(typed, today)
        if not day:
            continue
        # no year typed: a holiday is the NEXT one ("25 Dec" in May = this December; parse_date picks the closest, which
        # can be last December). A typed year is taken as it is.
        if day < today and not re.search(r"[0-9]{4}", typed):
            this_year = int(today[:4])
            coming = (parse_date(f"{typed} {year}", today) for year in (this_year, this_year + 1))
            day = next((d for d in coming if d and d >= today), day)
        return {"day": day, "name": wa.cut(" ".join(words[k:]), 40)}
    return None


def _holiday_step(ctx: Ctx, m: Message, _step: str, _d: dict) -> dict | None:
    if m.tapped or not m.raw:
        return None
    h = parse_holiday(m.raw)
    if not h:
        return _buttons("I could not read that. Type the date and the name, like *25 Dec Christmas*.", CANCEL)
    was = db.holiday(ctx.company["id"], h["day"])
    _save_chat(ctx, m, "em_hol", "confirm", h)
    replaces = f'\n(It replaces "{was["name"]}" on that day.)' if was else ""
    return _buttons(f"Add the holiday *{h['name']}* on {weekday_of(h['day'])} {long_day(h['day'])}?{replaces}\n"
                    "Nobody is marked absent that day; anyone who works gets the holiday pay.", ("em:ok", "Yes, add"), CANCEL)


def _add_holiday(ctx: Ctx, d: dict) -> dict:
    if error := admin.add_holiday(ctx, d):
        return _buttons(f"❌ {error}", HOME)
    return _buttons(f"✅ Holiday added: {d['name']}, {weekday_of(d['day'])} {long_day(d['day'])}. Staff see it in Menu → Holiday list.",
                    ("em:hol", "Holidays"), MENU)


# ---------- Reports: the Excel file as a WhatsApp document. kind: "m" monthly, "s" salary ----------

def _months() -> tuple[str, str]:
    """This month and the one before."""
    this = clock.today()[:7]
    return this, add_days(f"{this}-01", -1)[:7]


def _no_report(ctx: Ctx, kind: str) -> dict | None:
    """Why this person can't have it. Asked again when the month is picked: an old button must not open a salary file."""
    if kind == "m":
        return None if ctx.can("excel") else _buttons("Reports are not open to this login.", HOME)
    if not ctx.can("salary"):
        return _buttons("Salary reports are for the owner and HR only.", HOME)
    return None if ctx.pay_ok() else _buttons("Salary is switched off for your company (panel → Features ON/OFF).", HOME)


def _reports(ctx: Ctx, m: Message) -> dict:
    if not ctx.pay_ok():  # a branch manager, or salary switched off: the monthly report only
        return _pick_month(ctx, m, "m")
    return _buttons("📊 *Reports* (Excel file here on WhatsApp)\nMonthly report: days present, late, absent, leave, hours per person.\n"
                    "Salary report: the salary file (Owner / HR only).", ("em:rep:m", "Monthly report"), ("em:rep:s", "Salary report"), HOME)


def _pick_month(ctx: Ctx, _m: Message, kind: str) -> dict:
    this, last = _months()
    return _no_report(ctx, kind) or _buttons(
        f"{'💰 *Salary report*' if kind == 's' else '📊 *Monthly report*'}{_office_note(ctx)}\nWhich month?",
        (f"em:r{kind}:{last}", month_name(last)), (f"em:r{kind}:{this}", f"{month_name(this)} (so far)"), HOME)


def _send_report(ctx: Ctx, m: Message, kind: str, month: str) -> dict | list[dict]:
    this, _ = _months()
    if not clock.is_month(month) or month > this:
        return _pick_month(ctx, m, kind)
    if refused := _no_report(ctx, kind):
        return refused
    salary, name = kind == "s", month_name(month)
    filename = f"{'Salary' if salary else 'Attendance'}-{name.replace(' ', '-')}.xlsx"
    data = excel.excel(ctx, "salary", f"{month}-01") if salary else excel.monthly_xlsx(ctx, month)
    media_id = wa.upload(ctx.company, data, XLSX, filename)
    if not media_id:
        return wa.text(f"❌ The file could not be sent just now. Download it from the panel: {links.panel()}")
    if salary:
        audit.log(ctx.company["id"], ctx.by, "Salary report sent on WhatsApp", name, "", f"to {m.phone}")
    caption = f"{'Salary report' if salary else 'Monthly attendance'} · {name}{' (so far)' if month == this else ''}{_office_note(ctx)}"
    return [wa.doc(media_id, filename, caption), _buttons("Anything else?", ("em:rep", "Reports"), HOME)]


# ---------- Feature ON/OFF (Owner / HR): three switches and each office's QR; the others are on the panel only ----------

FEATURE_INFO = {  # key in admin.FEATURES → name, what it does
    "surprise": ("Surprise checks", 'random "are you in the office?" checks during the shift'),
    "selfie": ("Selfie at check-in", "a selfie with the front camera at check-in and check-out"),
    "salary": ("Staff salary view", "staff see their own salary in WhatsApp Menu → Salary details"),
}
QR_INFO = ("staff scan the QR on the office screen at check-in and check-out (without it the mark is flagged, never refused). "
           "It needs a screen showing the QR page (panel → Offices)")


def _features(ctx: Ctx, _m: Message) -> dict:
    if not ctx.can("features"):
        return _buttons("Features are switched on or off by the owner or HR.", HOME)
    c = db.company_by_id(ctx.company["id"])
    offices = db.branches(c["id"])
    switches = [  # id, title of the row, name in the text, on?
        *((f"em:f:{key}", name, "Staff see their own salary" if key == "salary" else name, c[admin.FEATURES[key]])
          for key, (name, _) in FEATURE_INFO.items()),
        *((f"em:f:qr:{b['id']}", f"QR · {b['name']}", f"Office QR · {b['name']}", b["qr_on"]) for b in offices[:7])]  # a list has 10 rows
    body = ["🔀 *Feature ON/OFF*", *(f"• {name}: {_on_off(on)}" for _, _, name, on in switches),
            *(["More offices: panel → Offices."] if len(offices) > 7 else []), "", "Tap *Switch* to change one.",
            "More switches (leave, permission, correction, other requests, breaks, overtime, salary) on the panel → Features ON/OFF."]
    rows = [(i, title, "ON now · tap to turn OFF" if on else "OFF now · tap to turn ON") for i, title, _, on in switches]
    return _list("\n".join(body), "Switch", rows, "Features")


def _ask_feature(ctx: Ctx, m: Message, key: str) -> dict:
    cid = ctx.company["id"]
    qr = re.fullmatch(r"qr:([0-9]+)", key)
    office = db.branch(cid, int(qr[1])) if qr else None
    if not ctx.can("features") or not (office or key in FEATURE_INFO):
        return _features(ctx, m)
    if office:
        name, what, is_on = f"Office QR · {office['name']}", QR_INFO, office["qr_on"]
    else:
        (name, what), is_on = FEATURE_INFO[key], db.company_by_id(cid)[admin.FEATURES[key]]
    _save_chat(ctx, m, "em_feat", "confirm", {"key": key, "on": not is_on, "name": name})
    turn = _on_off(not is_on)
    return _buttons(f"Turn *{name}* {turn}?\n({name}: {what}.)", ("em:ok", f"Yes, turn {turn}"), CANCEL)


def _set_feature(ctx: Ctx, d: dict) -> dict:
    if error := admin.set_feature(ctx, d["key"], d["on"]):
        return _buttons(f"❌ {error}", HOME)
    return _buttons(f"✅ {d['name']} is now {_on_off(d['on'])}.", ("em:feat", "Feature ON/OFF"), MENU)


# ---------- Language: this menu is English; an owner who is also staff picks for their own messages ----------

def _language(_ctx: Ctx, m: Message) -> dict | list[dict]:
    note = ("The owner menu is in English for now. Each staff member picks English or தமிழ் on their first Hi, and can change it in "
            "Menu → Language.")
    if not m.staff:
        return _buttons(note, MENU)
    return [wa.text(note), _buttons("Your own staff messages (check-in, leave …): which language?",
                                    ("lang:en", "English"), ("lang:ta", "தமிழ்"))]


# ---------- what a tap or a word opens ----------

PAGES = {  # "em:" id → page(ctx, message)
    "em:home": _home, "em:menu": _menu, "em:today": _today, "em:appr": _approvals, "em:one": _card,
    "em:staff": _staff, "em:list": _staff_list, "em:add": _start_add, "em:addline": _start_add_line, "em:rem": _start_remove,
    "em:file": _file, "em:loc": _location, "em:rules": _rules, "em:lt": _leave_types, "em:hol": _holidays, "em:holadd": _start_holiday,
    "em:rep": _reports, "em:feat": _features, "em:lang": _language,
}
PAGES_WITH_VALUES = [  # what is in the brackets is given to the page
    (r"em:rep:([ms])", _pick_month), (r"em:r([ms]):(.+)", _send_report), (r"em:f:(.+)", _ask_feature), (r"em:t:(\w+)", _names),
    (r"em:all(?::[\w-]+)?", _old_list), (r"em:([arn]):([lr]:[0-9]+)", _decide),
]


def _open(ctx: Ctx, m: Message, act: str) -> dict | list[dict]:
    if act in PAGES:
        return PAGES[act](ctx, m)
    for pattern, page in PAGES_WITH_VALUES:
        if found := re.fullmatch(pattern, act, re.ASCII):
            return page(ctx, m, *found.groups())
    return _home(ctx, m)  # a button of a conversation that has ended


# ---------- an open conversation ----------

STEPS = {"em_appr": _approve_all, "em_add": _add_step, "em_remove": _remove_step, "em_loc": _location_step, "em_hol": _holiday_step}
FINAL = {  # "Yes": the right it needs, and what it does
    "em_add": ("staff_add", _add), "em_remove": ("staff_add", _remove), "em_file": ("staff_add", _import),
    "em_loc": ("offices", _set_location), "em_hol": ("holidays", _add_holiday), "em_feat": ("features", _set_feature),
}


def _step(ctx: Ctx, m: Message, chat: dict) -> dict | None:
    """One answer → the reply, or None when this message is not an answer here."""
    if chat["step"] == "confirm" and m.tapped == "em:ok":
        db.end_chat(ctx.company["id"], m.phone)
        right, do = FINAL[chat["flow"]]
        # checked again: a role lowered in the middle of a conversation can't still finish it
        return do(ctx, chat["data"]) if ctx.can(right) else _rights_gone()
    step = STEPS.get(chat["flow"])
    return step(ctx, m, chat["step"], chat["data"]) if step else None


# ---------- one message in ----------

def handle(company: dict, ctx: Ctx, msg: dict, *, tapped: str | None, typed: str, raw: str, staff: dict | None,
           is_staff_word) -> bool:
    """True = answered here. False = something an employer who is also on staff does as staff (check-in, their own Menu, their
    own request in the middle ...): bot.py goes on as for anyone."""
    m = Message(msg["from"], tapped, raw, staff, _pin_of(msg), msg["document"] if msg["type"] == "document" else None)
    answer = _answer(ctx, m, typed, is_staff_word)
    for message in [answer] if isinstance(answer, dict) else answer or []:
        wa.send(company, m.phone, message)
    return answer is not None


def _answer(ctx: Ctx, m: Message, typed: str, is_staff_word) -> dict | list[dict] | None:
    cid, word, is_file = ctx.company["id"], None if m.tapped else _word(typed), m.document is not None
    ours = m.tapped if (m.tapped or "").startswith("em:") else None
    act = ours or word or ("em:file" if is_file else "em:loc" if m.pin else None)
    staff_word = m.staff and not m.tapped and (typed in ME or is_staff_word(typed))  # "me", "in", "leave" ...: their own buttons
    chat = db.chat(cid, m.phone)

    # an open conversation: this message answers it, unless it means something else (a word, a file, another tap)
    if chat and chat["flow"].startswith("em_"):
        if clock.now() - chat["at"] <= IDLE:
            if m.tapped == "em:x" or typed in ("cancel", "stop"):
                db.end_chat(cid, m.phone)
                return _buttons("OK, stopped. Nothing was saved.", HOME)
            if not word and not is_file and not staff_word and (ours or not m.tapped) and (reply := _step(ctx, m, chat)):
                return reply
        db.end_chat(cid, m.phone)
        chat = None

    if m.staff and not act and (m.tapped or chat or staff_word):
        return None
    if chat and act:
        db.end_chat(cid, m.phone)  # an employer action ends their own staff conversation
    return _open(ctx, m, act or "em:home")
