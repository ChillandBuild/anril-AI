"""The report files: attendance per month and per day, every mark, leave, requests, the change log, salary. Each is a real .xlsx:
a bold title ("<Company> · <office> · <report>"), a line saying what is in it, an empty line, the bold heading, the rows.
Team is the last column. A branch manager's file holds their own office only; salary is for the Owner and HR.

Nothing here asks the database per person: a month of 500 people is a handful of questions."""
import re

from app.staff_attendance import audit, clock, days, db, leave, links, notify, salary, sheets, wa
from app.staff_attendance.access import Ctx
from app.staff_attendance.admin import office_name, team_ids, view_branch
from app.staff_attendance.clock import ist, nice
from app.staff_attendance.wa import show_phone

EXCEL_TYPES = ["monthly", "daily", "marks", "leave", "requests", "log"]  # and "salary"
REQUEST_KIND = {"permission": "Permission", "correction": "Correction", "other": "Other request"}

MONTHLY = ["Name", "WhatsApp", "Working days", "Present days", "Late days", "Absent days", "Leave days", "Weekly offs", "Holidays",
           "Worked on off day", "Total hours", "Overtime hours", "Long breaks", "Forgot check-out", "Days waiting for review", "Team"]
DAILY = ["Date", "Name", "WhatsApp", "Shift", "Status", "First in", "Last out", "Hours", "Break (h)", "Overtime (h)", "Short hours",
         "Late (min)", "Long break (min)", "Forgot check-out", "Waiting for review", "Roster", "Team"]
MARKS = ["Work day", "Name", "WhatsApp", "Office", "In/Out", "Time", "Status", "Distance (m)", "GPS accuracy (m)", "Office WiFi",
         "Latitude", "Longitude", "Why flagged", "Review", "Reviewed by", "Selfie link", "Team"]
LEAVE = ["Name", "WhatsApp", "Type", "From", "To", "Half day", "Days", "Reason", "Status", "Decided by", "Asked on", "Source",
         "Cancel reason", "Team"]
REQUESTS = ["Name", "WhatsApp", "Kind", "Day", "From", "To", "Reason", "Status", "Decided by", "Asked on", "Team"]
LOG = ["Date", "Time", "Who", "What changed", "About", "Old", "New"]


def _hours(sec: float) -> float:
    return clock.number(clock.hours(sec))


def _yes(value) -> str:
    return "Yes" if value else ""


def _file(ctx: Ctx, sheet: str, title: str, sub: str, head: list[str], rows: list[list]) -> bytes:
    office = office_name(ctx.company["id"], view_branch(ctx))
    top = " · ".join(x for x in (ctx.company["name"], office, title) if x)
    return sheets.write([{"sheet": sheet, "freeze_rows": 4, "rows": [
        [{"v": top, "s": "bold"}], [sub], [], [{"v": h, "s": "bold"} for h in head], *rows]}])


def book(ctx: Ctx, sheet: str, title: str, sub: str, head: list[str], rows: list[list]) -> bytes:
    if ctx.company["overtime_on"] == 0:  # overtime switched off: no overtime column in any file
        keep = [i for i, h in enumerate(head) if not h.startswith("Overtime")]
        head, rows = [head[i] for i in keep], [[r[i] for i in keep] for r in rows]
    return _file(ctx, sheet, title, sub, head, rows)


@db.scope()
def excel(ctx: Ctx, kind: str, from_day: str, to_day: str | None = None, team: str = "") -> bytes | None:
    """The .xlsx of one kind (EXCEL_TYPES or "salary": that one is for the month of from_day). team: only that team's people.
    None = not allowed. The monthly and daily files cover 62 days at most (days.days_between): the route refuses more."""
    if kind == "salary":
        return _salary(ctx, from_day[:7], team)
    sub = f"From {from_day} to {to_day}"
    if kind == "log":  # the whole company, nothing hidden, oldest first
        return book(ctx, "Change log", "Change log", sub, LOG, _log_rows(ctx, from_day, to_day)) if ctx.can("log") else None
    sub += f" · Team {team}" if team else ""
    if kind == "daily":
        return book(ctx, "Daily", "Daily attendance", sub, DAILY, [_daily_row(r) for r in _days(ctx, from_day, to_day, team)])
    if kind == "monthly":
        return book(ctx, "Attendance", "Attendance summary", *monthly_rows(ctx, from_day, to_day, team))
    sheet, title, head, make = {
        "marks": ("Every mark", "Every mark", MARKS, _marks_rows), "leave": ("Leave", "Leave list", LEAVE, _leave_rows),
        "requests": ("Requests", "Requests (permission, correction, other)", REQUESTS, _request_rows)}[kind]
    people = {s["id"]: s for s in db.staff_list(ctx.company["id"], False, view_branch(ctx)) if not team or s["team"] == team}
    return book(ctx, sheet, title, sub, head, make(ctx, from_day, to_day, people))


# ---------- attendance ----------

def _days(ctx: Ctx, from_day: str, to_day: str, team: str) -> list[dict]:
    only = team_ids(ctx, team)
    return [r for r in days.build_days(ctx.company, from_day, to_day, view_branch(ctx)) if only is None or r["staff"]["id"] in only]


def monthly_rows(ctx: Ctx, from_day: str, to_day: str, team: str = "") -> tuple[str, list[str], list[list]]:
    """One line per person: (what is in it, the heading, the rows). The same totals as the Reports page."""
    rows = [[a["s"]["name"], show_phone(a["s"]["phone"]), a["work"], a["present"], a["late"], a["absent"], a["leave"], a["off"], a["hol"],
             a["off_work"], _hours(a["hrs"]), _hours(a["ot"]), a["long_breaks"], a["forgot"], a["review"], a["s"]["team"] or ""]
            for a in days.totals(_days(ctx, from_day, to_day, team)).values()]
    return f"From {from_day} to {to_day}{f' · Team {team}' if team else ''}", MONTHLY, rows


@db.scope()
def monthly_xlsx(ctx: Ctx, month: str) -> bytes:
    """WhatsApp "Monthly report": "2026-11", up to today for the month that is running."""
    last = min(f"{month}-{clock.days_in_month(month)}", clock.today())
    return book(ctx, f"Attendance {month}", f"Attendance {clock.month_name(month)}", *monthly_rows(ctx, f"{month}-01", last))


def _daily_row(r: dict) -> list:
    s, sh = r["staff"], r["shift"]
    return [r["day"], s["name"], show_phone(s["phone"]), f"{sh['name']} {sh['label'].replace(' 🌙', '')}".strip(), r["status"],
            nice(r["first_in"]) if r["first_in"] else "", nice(r["last_out"]) if r["last_out"] else "",
            *(_hours(r[k]) if r[k] else "" for k in ("worked_sec", "break_sec", "overtime_sec")),
            f"Yes (need {clock.hours(r['need_sec'])})" if r["short_hours"] else "", r["late_min"] if r["status"] == "Late" else "",
            r["long_break_min"] or "", _yes(r["forgot_out"]), _yes(r["review"]), _yes(r["rostered"]), s["team"] or ""]


# ---------- the lists ----------

def _marks_rows(ctx: Ctx, from_day: str, to_day: str, people: dict) -> list[list]:
    def selfie(m):
        if m["selfie_deleted"]:
            return "deleted (old)"
        return links.panel(f"/selfie/{m['id']}") if m["selfie_file"] or m["drive_file_id"] else ""

    return [[m["shift_day"], m["staff_name"], show_phone(m["phone"]), m["branch_name"], "In" if m["kind"] == "in" else "Out", nice(m["at"]),
             m["status"], m["distance_m"], m["accuracy_m"], {1: "Yes", 0: "No"}.get(m["wifi_ok"]), m["lat"], m["lng"], m["flags"],
             m["review"], m["reviewed_by"], selfie(m), people[m["staff_id"]]["team"]]
            for m in reversed(db.marks_between(ctx.company["id"], from_day, to_day, view_branch(ctx))) if m["staff_id"] in people]


def _leave_rows(ctx: Ctx, from_day: str, to_day: str, people: dict) -> list[list]:
    found = [lv for lv in db.leaves(ctx.company["id"], branch_id=view_branch(ctx), from_day=from_day, to_day=to_day) if lv["staff_id"] in people]
    with db.crew({lv["staff_id"] for lv in found}):
        return [[lv["staff_name"], show_phone(lv["phone"]), lv["type"], lv["from_day"], lv["to_day"], days.half_name(lv) if lv["half_day"] else "",
                 leave.leave_days(ctx.company, people[lv["staff_id"]], lv), lv["reason"], lv["status"], lv["decided_by"],
                 ist(lv["requested_at"])["day"], "Admin panel" if lv["source"] == "admin" else "WhatsApp", lv["cancel_reason"],
                 people[lv["staff_id"]]["team"]] for lv in found]


def _request_rows(ctx: Ctx, from_day: str, to_day: str, people: dict) -> list[list]:
    return [[r["staff_name"], show_phone(r["phone"]), REQUEST_KIND[r["kind"]], r["day"], r["from_time"], r["to_time"], r["reason"],
             r["status"], r["decided_by"], ist(r["requested_at"])["day"], people[r["staff_id"]]["team"]]
            for r in db.requests(ctx.company["id"], branch_id=view_branch(ctx), from_day=from_day, to_day=to_day) if r["staff_id"] in people]


def _log_rows(ctx: Ctx, from_day: str, to_day: str) -> list[list]:
    found = db.changes_between(ctx.company["id"], clock.unix_at(from_day, "00:00"), clock.unix_at(clock.add_days(to_day, 1), "00:00"))
    return [[ist(c["at"])["day"], nice(c["at"]), c["who"], c["what"], c["target"], c["old_value"], c["new_value"]] for c in found]


# ---------- salary ----------

def _salary(ctx: Ctx, month: str, team: str) -> bytes | None:
    if not ctx.pay_ok():
        return None
    sh = salary.salary_sheet(ctx.company, month, show_phone, view_branch(ctx), team_ids(ctx, team))
    rows = [[{"v": v, "s": "money"} if money and v != "" else v for v, money in zip(r, sh["money"])] for r in sh["rows"]]
    return _file(ctx, f"Salary {month}", f"{sh['title']}{f' · Team {team}' if team else ''}", sh["note"], sh["head"], rows)


def send_salary(ctx: Ctx, f: dict) -> dict:
    """ "Send to my WhatsApp": the salary file to this login's own number. Only within 24 hours of a message from that number: a
    document can't be a template. → {"month", "team", "msg"} or {"month", "team", "error"}"""
    this_month = clock.today()[:7]
    month = f["month"] if clock.is_month(f.get("month")) and f["month"] <= this_month else this_month
    team = (f.get("team") or "").strip()
    return {"month": month, "team": team, **_send_salary(ctx, month, team, month == this_month)}


def _send_salary(ctx: Ctx, month: str, team: str, so_far: bool) -> dict:
    if not ctx.pay_ok():
        return {"error": "Only the owner or HR can do this."}
    phone = re.sub(r"[^0-9]", "", ctx.user["phone"] or "")
    if not phone:
        return {"error": "This login has no WhatsApp number. The owner adds it on the Logins page; then press again."}
    company = db.company_by_id(ctx.company["id"])
    if not notify.in_window(company, phone):
        number = f" (+{company['wa_number']})" if company["wa_number"] else ""
        return {"error": f"Send Hi to the attendance number{number} from +{phone} first, then press again."}
    name = f"Salary-{clock.month_name(month).replace(' ', '-')}{'-' + re.sub(r'[^A-Za-z0-9_-]+', '_', team) if team else ''}.xlsx"
    file_id = wa.upload(company, excel(ctx, "salary", f"{month}-01", team=team), sheets.TYPE, name)
    office = office_name(company["id"], view_branch(ctx))
    where = "".join(f" · {x}" for x in (office, f"Team {team}" if team else "") if x)
    caption = f"Salary report · {clock.month_name(month)}{' (so far)' if so_far else ''}{where}"
    if not file_id or not wa.send(company, phone, wa.doc(file_id, name, caption)):
        return {"error": "The file could not be sent just now. Try again, or use Download Excel."}
    audit.log(company["id"], ctx.by, "Salary report sent on WhatsApp", f"{clock.month_name(month)}{where}", "", f"to {phone} (panel)")
    return {"msg": f"Sent to your WhatsApp (+{phone}): {name}"}
