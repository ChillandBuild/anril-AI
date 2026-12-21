"""The staff member's own dashboard, without a password. WhatsApp Menu → My attendance (or typed "dashboard") sends a one-time
link (links table, kind "dash"). Its page shows one button; pressing it uses the link up and gives the browser a session: a
sealed text only this server can read, good for SESSION_MIN minutes and for these pages only.
What they see: their own month calendar and day details, leave balance, their leave and requests (cancel what is still
waiting), and their own salary only when the company shows it. Everything is looked up by the staff id in the session;
nothing here takes another person's id."""
from app.staff_attendance import calendar, clock, db, i18n, leave, links, requests, selfies, staffinfo, tokens, wa
from app.staff_attendance.checkin import LEAVE_LINK_MIN

DASH_LINK_MIN = 5  # the WhatsApp link works this long, once
SESSION_MIN = 30   # the dashboard stays open this long
PURPOSE = "staff-dashboard"
WORDS = ("dash.title", "dash.cal", "dash.bal", "dash.lv", "dash.rq", "dash.salary", "dash.apply", "dash.applyP", "dash.cancel",
         "dash.logout", "dash.none", "dash.type", "dash.left", "dash.taken", "dash.dates", "dash.st", "dash.what", "dash.ended",
         "cal.prev", "cal.next", "day.pick", "day.marks", "day.map", "day.selfie", "day.flags", "day.breaks", "day.sc", "day.req")


def _shows_salary(company: dict) -> bool:
    """The staff salary view is on, and salary is not switched off altogether (Features ON / OFF)."""
    return bool(company["staff_salary_on"]) and company["salary_on"] != 0


def _allowed(company: dict | None, staff: dict | None) -> bool:
    """May this person use the dashboard right now?"""
    return bool(company and staff and company["status"] != "suspended" and company["staff_dash_on"] and staff["active"]
                and not (staff["left_on"] and staff["left_on"] < clock.today()) and staff["consent_at"])


# ---------- the WhatsApp link ----------

def new_link(company: dict, staff: dict) -> str:
    token = tokens.new()
    db.add_link(token, company["id"], staff["id"], "dash", clock.now() + DASH_LINK_MIN * 60)
    return links.url("me", token)


def link_message(company: dict, staff: dict) -> dict:
    """The message with the link button, or "switched off"."""
    tr = i18n.of(staff)
    if not company["staff_dash_on"]:
        return wa.text(tr("dash.off"))
    body = tr("dash.link", sal=tr("dash.sal") if _shows_salary(company) else "", min=DASH_LINK_MIN)
    return wa.link_button(body, tr("dash.btn"), new_link(company, staff))


def _works(link: dict | None) -> bool:
    return bool(link) and link["kind"] == "dash" and not link["used_at"] and clock.now() <= link["expires_at"]


def link_page(token: str) -> dict:
    """What the link shows: one button, whose press opens the session (a link preview must not use the link up).
    state   ready: title, hello, text, button · ended: title, text (used, too old, unknown, or the dashboard is not open to them
            any more) · paused: title, text
    lang    the person's own; a field the state does not have is "" """
    link = db.link(token)
    staff = db.staff_by_id(link["company_id"], link["staff_id"]) if link else None
    tr = i18n.of(staff)
    page = {"state": "ended", "lang": i18n.lang_of(staff), "title": tr("dash.ended"), "hello": "",
            "text": tr("dash.endedP", min=SESSION_MIN), "button": ""}
    if not _works(link):
        return page
    company = db.company_by_id(link["company_id"])
    if company["status"] == "suspended":
        return {**page, "state": "paused", "title": tr("dash.title"), "text": tr("paused", company=company["name"])}
    if not _allowed(company, staff):  # else the button would only fail
        return page
    return {**page, "state": "ready", "title": tr("dash.title"), "hello": tr("dash.hi", name=staff["name"]), "text": tr("dash.openP"),
            "button": tr("dash.open")}


# ---------- the session ----------

def open_session(token: str) -> str | None:
    """Uses the link up (once) → the session text for the browser, or None: used, too old, or not allowed (any more)."""
    link = db.link(token)
    if not _works(link):
        return None
    company, staff = db.company_by_id(link["company_id"]), db.staff_by_id(link["company_id"], link["staff_id"])
    if not _allowed(company, staff) or not db.use_link(token, clock.now()):  # two taps at once: only one wins
        return None
    return tokens.seal({"company": company["id"], "staff": staff["id"]}, PURPOSE, SESSION_MIN * 60)


def from_session(text: str | None) -> dict | None:
    """The person behind a session: {company, staff, tr, lang}. Checked again at every request, so switching the dashboard off,
    pausing the company or removing the person closes it at once."""
    who = tokens.unseal(text, PURPOSE)
    if not who:
        return None
    company, staff = db.company_by_id(who["company"]), db.staff_by_id(who["company"], who["staff"])
    if not _allowed(company, staff):
        return None
    return {"company": company, "staff": staff, "tr": i18n.of(staff), "lang": i18n.lang_of(staff)}


# ---------- what the page shows ----------

def home(sv: dict, month: str | None = None, day: str | None = None) -> dict:
    """Everything on the page, in their language. day: the picked one; its month is then shown whatever `month` says."""
    company, staff, tr = sv["company"], sv["staff"], sv["tr"]
    today = clock.today()
    day = day if clock.is_day(day) and "2000" <= day < "2100" else None
    month = day[:7] if day else month if clock.is_month(month) and "2000" <= month < "2100" else today[:7]
    return {
        "lang": sv["lang"], "company": company["name"], "name": staff["name"], "hello": tr("dash.hi", name=staff["name"]),
        "note": f"{tr('dash.sub', company=company['name'])} · {clock.long_day(today)}",
        "month": month, "day": day,
        "calendar": calendar.month_grid(company, staff, month, tr=tr),
        "detail": calendar.day_detail(company, staff, day, tr=tr, lang=sv["lang"], selfies=True) if day else None,
        "balance": _balance(company, staff, tr, today), "can_apply": company["leave_on"] != 0,
        "leaves": _leaves(sv, today[:4]), "requests": _requests(sv),
        # the WhatsApp text without its bold marks (same rules: last month only once final, this month an estimate)
        "salary": staffinfo.salary_text(company, staff).replace("*", "") if _shows_salary(company) else None,
        "texts": {**{key: tr(key) for key in WORDS}, "dash.endedP": tr("dash.endedP", min=SESSION_MIN)},
    }


def _balance(company: dict, staff: dict, tr, today: str) -> dict:
    """This year: types with an allowance (left None = no limit), comp-off, and whatever was taken."""
    rows = [{"type": name, "left": b["left"], "taken": b["taken"]} for name, b in leave.balances(company, staff).items()
            if b["allowed"] is not None or b["taken"] or b["kind"] == "comp_off"]
    unpaid = leave.lop_in_month(company, staff, today[:7])
    return {"year": today[:4], "rows": rows, "loss_of_pay": tr("dash.lop", n=unpaid) if unpaid else ""}


def _leaves(sv: dict, year: str) -> list[dict]:
    mine = [lv for lv in db.leaves(sv["company"]["id"], staff_id=sv["staff"]["id"])
            if lv["status"] == "pending" or lv["to_day"] >= f"{year}-01-01"]
    return [{"id": lv["id"], "type": lv["type"], "dates": leave.dates(lv, sv["lang"]), **_status(sv, lv)} for lv in mine[:30]]


def _requests(sv: dict) -> list[dict]:
    return [{"id": r["id"], "what": requests.label(r, sv["lang"]), "reason": r["reason"] or "", **_status(sv, r)}
            for r in db.requests(sv["company"]["id"], staff_id=sv["staff"]["id"])[:30]]


def _status(sv: dict, item: dict) -> dict:
    return {"status": item["status"], "status_text": sv["tr"](f"rs.{item['status']}"), "can_cancel": item["status"] == "pending"}


# ---------- what they can do there ----------

def leave_link(sv: dict) -> str:
    """The leave form, the same page as WhatsApp → Leave → Apply leave: a fresh one-time link."""
    token = tokens.new()
    db.add_link(token, sv["company"]["id"], sv["staff"]["id"], "leave", clock.now() + LEAVE_LINK_MIN * 60)
    return links.url("l", token)


def cancel_leave(sv: dict, leave_id: int) -> str:
    """Their own, still waiting (leave.py checks). → what to tell them"""
    return leave.cancel(sv["company"], sv["staff"], leave_id)


def cancel_request(sv: dict, request_id: int) -> str:
    return requests.cancel(sv["company"], sv["staff"], request_id)


def selfie(sv: dict, mark_id: int) -> bytes | None:
    """Their own only."""
    mark = db.mark(sv["company"]["id"], mark_id)
    return selfies.load(sv["company"], mark) if mark and mark["staff_id"] == sv["staff"]["id"] else None
