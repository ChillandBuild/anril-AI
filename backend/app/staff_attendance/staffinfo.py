"""A staff member's own information on WhatsApp: My day, My attendance, My week & holidays, Holiday list, Salary details.
Everything here is about the person who asked and nobody else. Salary: their own line only, worked out like the salary
file (salary.py); the owner / HR file stays the official one."""
import re

from app.staff_attendance import clock, db, i18n, shifts
from app.staff_attendance.clock import hm, nice, weekday_of
from app.staff_attendance.days import build_days, worked_time
from app.staff_attendance.leave import pretty
from app.staff_attendance.salary import month_salary


def day_state(company: dict, staff: dict, t: int | None = None) -> str:
    """Where the person is today: "none" (not checked in yet), "in" (checked in now), "brk" (checked in, on a break),
    "done" (checked out for today). "Today" is their shift day, so a night shift that ended at 6 AM is still "done" then."""
    t = clock.now() if t is None else t
    cid, sid = company["id"], staff["id"]
    if checked_in := db.open_check_in(cid, sid, t):
        return "brk" if db.open_break(cid, sid, checked_in["id"]) else "in"
    marks = db.marks_of_day(cid, sid, shifts.day_at(company, staff, t))
    return "done" if any(m["kind"] == "out" and m["review"] != "rejected" for m in marks) else "none"


def _status_word(tr, r: dict) -> str:
    return tr("status", status=r["status"], late_min=r["late_min"])


def _short(day: str) -> str:
    return f"{weekday_of(day)} {pretty(day)}"


def _mark_line(tr, lang: str, m: dict) -> str:
    """The stored English status and flag words in their language; "late" is in the status line below, so not here."""
    status = "" if m["status"] in ("Present", "Field", "Late") or not m["status"] else f" · {i18n.mark_status(lang, m['status'])}"
    flags = f" 🟠{' ' + i18n.flags_text(lang, m['flags']) if m['flags'] else ''}" if m["review"] == "needs_review" else ""
    return f"{tr('mark.in' if m['kind'] == 'in' else 'mark.out')} {nice(m['at'])}{status}{flags}"


def my_day_text(company: dict, staff: dict) -> str:
    """ "My day": today's check-ins and check-outs, hours, status """
    tr, t = i18n.of(staff), clock.now()
    cid, sid = company["id"], staff["id"]
    day = shifts.day_at(company, staff, t)
    sh = shifts.plan(company, staff, day)["sh"]  # the roster's shift that day, if set
    marks = [m for m in db.marks_of_day(cid, sid, day) if m["review"] != "rejected"]
    row = next(iter(build_days(company, day, day, None, sid)), None)
    lines = [tr("myday.head", day=_short(day)), tr("myday.shift", label=sh["label"]), ""]
    if not marks:
        lines.append(_status_word(tr, row) if row and row["status"] != "Not yet" else tr("myday.notIn"))
        return "\n".join(lines)
    lines += [_mark_line(tr, i18n.lang_of(staff), m) for m in marks[-10:]]
    checked_in = db.open_check_in(cid, sid, t)
    on_break = checked_in and db.open_break(cid, sid, checked_in["id"])
    if on_break:
        lines.append(tr("myday.onBreak", time=nice(on_break["start_at"])))
    # worked so far: the open check-in counts up to now, breaks taken off (days.worked_time, like the Attendance page)
    ins, outs = ([m for m in marks if m["kind"] == kind] for kind in ("in", "out"))
    leave = db.leave_on(cid, sid, day)
    tm = shifts.times(sh, day, leave=leave, first_in=ins[0]["at"] if ins else None)
    wt = worked_time(sh, tm, ins, outs, db.breaks_between(cid, day, day, sid), until=t, half_day=bool(leave and leave["half_day"]))
    lines += ["", tr("myday.worked", h=hm(wt["worked"]), of=hm(row["need_sec"] if row else 0) if sh["flexible"] else None, still=bool(checked_in))]
    if wt["break_sec"]:
        lines.append(tr("myday.break", h=hm(wt["break_sec"]), long=wt["long_break_min"] > 0))
    if row and row["overtime_sec"]:
        lines.append(tr("myday.ot", h=hm(row["overtime_sec"])))
    if row:
        lines.append(tr("myday.status", s=_status_word(tr, row), short=row["short_hours"]))
    if any(m["review"] == "needs_review" for m in marks):
        lines.append(tr("myday.review"))
    return "\n".join(lines)


def attendance_text(company: dict, staff: dict) -> str:
    """ "My attendance": this month so far, then the last 7 days one by one """
    tr, today = i18n.of(staff), clock.today()
    month = today[:7]
    rows = build_days(company, f"{month}-01", today, None, staff["id"])
    head = tr("att.head", month=clock.month_name(month), up_to=pretty(today))
    if not rows:
        return f"{head}\n{tr('att.none')}"
    statuses = [r["status"] for r in rows]
    counts = [
        ("att.ontime", statuses.count("Present")),
        ("att.late", statuses.count("Late")),
        ("att.leave", sum(s.startswith("Leave") for s in statuses)),
        ("att.absent", statuses.count("Absent")),
        ("att.offwork", statuses.count("Off-day work")),
        ("att.off", sum(s == "Weekly off" or s.startswith("Holiday") for s in statuses)),
    ]
    return "\n".join([head, *(f"{tr(key)}: {tr('days', n=n)}" for key, n in counts if n), tr("att.worked", h=hm(sum(r["worked_sec"] for r in rows))),
                      "", tr("att.last"), *(_day_line(tr, r) for r in reversed(rows[-7:]))])


def _day_line(tr, r: dict) -> str:
    times = f" · {nice(r['first_in'])}{' – ' + nice(r['last_out']) if r['last_out'] else ''}" if r["first_in"] else ""
    return f"• {_short(r['day'])}: {_status_word(tr, r)}{times}{' (' + hm(r['worked_sec']) + ')' if r['worked_sec'] else ''}"


def holiday_text(company: dict, staff: dict | None = None) -> str:
    """ "Holiday list": the company's holidays from today on """
    tr, today = i18n.of(staff), clock.today()
    coming = [h for h in db.holidays(company["id"]) if h["day"] >= today][:25]
    lines = [f"• {weekday_of(h['day'])} {clock.long_day(h['day'])}: {h['name']}" for h in coming]
    return "\n".join([tr("hol.head"), *(lines or [tr("hol.none")])])


def week_text(company: dict, staff: dict) -> str:
    """ "My week & holidays": this week Mon–Sun, each day's shift from the weekly roster (or their usual shift), weekly
    off, holiday or approved leave; then the holidays coming up."""
    tr, cid = i18n.of(staff), company["id"]
    today = shifts.day_at(company, staff, clock.now())
    monday = clock.add_days(today, -((clock.WEEK.index(weekday_of(today)) + 6) % 7))
    week = [clock.add_days(monday, n) for n in range(7)]
    plan_of = shifts.planner(company, week[0], week[6], staff)
    leaves = db.approved_leaves_of(staff["id"], cid, week[0], week[6])
    lines = [tr("wk.head", **{"from": _short(week[0]), "to": _short(week[6])})]
    for day in week:
        holiday, plan = db.holiday(cid, day), plan_of(staff, day)
        lv = next((x for x in leaves if x["from_day"] <= day <= x["to_day"]), None)
        on_leave = lv and tr("wk.leave", type=lv["type"])
        if holiday:
            what = tr("wk.hol", name=holiday["name"])
        elif lv and not lv["half_day"]:
            what = on_leave
        elif plan["off"]:
            what = tr("wk.off")
        else:
            what = " · ".join(x for x in (plan["sh"]["name"], plan["sh"]["label"], on_leave) if x)
        lines.append(f"• {_short(day)}: {what}{' ' + tr('wk.today') if day == today else ''}")
    return "\n".join(lines) + f"\n\n{holiday_text(company, staff)}"


def _rupees(x: float) -> str:
    """1234567.4 → "₹12,34,567" """
    return "₹" + re.sub(r"\B(?=(\d\d)*\d{3}$)", ",", str(clock.half_up(x)))


def salary_text(company: dict, staff: dict) -> str:
    """ "Salary details": their OWN salary only, last month and this month so far """
    tr = i18n.of(staff)
    why_not = ("feat.off" if company["salary_on"] == 0 else  # salary switched off altogether (Features ON/OFF)
               "sal.off" if not company["staff_salary_on"] else  # not shown to staff
               "sal.notSet" if staff["monthly_salary"] is None else None)
    if why_not:
        return f"{tr('sal.head')}\n{tr(why_not)}"
    month = clock.today()[:7]
    last_month = clock.add_days(f"{month}-01", -1)[:7]
    parts = [_month_text(company, staff, tr, last_month, False), _month_text(company, staff, tr, month, True)]
    return "\n\n".join([tr("sal.head"), *(p for p in parts if p), tr("sal.note")])


def _month_text(company: dict, staff: dict, tr, month: str, so_far: bool) -> str | None:
    """Last month only once Owner / HR have finalised it (Attendance > Salary); this month = an estimate so far."""
    rows = month_salary(company, month, None, staff["id"])["rows"]
    if not rows:
        return None
    if not so_far and not db.salary_month(company["id"], month):
        return tr("sal.notFinal", month=clock.month_name(month))
    r = rows[0]
    lines = [f"*{clock.month_name(month)}*{tr('sal.upTo', day=pretty(clock.today())) if so_far else ''}",
             tr("sal.days", paid=r["paid_days"], not_paid=r["not_paid"])]
    if r["overtime_sec"]:
        lines.append(tr("sal.ot", h=hm(r["overtime_sec"]), amt=_rupees(r["overtime_pay"])))
    if r["extra_pay"]:
        lines.append(tr("sal.extra", amt=_rupees(r["extra_pay"])))
    return "\n".join([*lines, f"{tr('sal.soFar' if so_far else 'sal.total')}: {_rupees(r['total'])}"])
