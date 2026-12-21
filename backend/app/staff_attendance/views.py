"""What each screen of the Staff Attendance page shows, as plain data with the texts ready: the screens hold no rules.
f(ctx, q) → dict (None = not found); q = the screen's filters, as texts. In every answer: `at` = unix time beside its India-time
text ("" = none); where = "North · Sales"; can_... = a button this person may press now (the server checks again); kind = a day's
colour (present, late, absent, offwork, leave, off, holiday, notyet); choices = [{"value", "label"}]. A branch manager gets only
their own office; salaries only with ctx.pay_ok(); every list costs a fixed number of queries, however many people."""
import re
from collections import Counter

from app.staff_attendance import (
    admin, approval, clock, db, drive, i18n, jobs, leave as leaves, netaddr, officeqr, requests, roster as rosters, salary as salaries,
    shifts, templates, weeklyoff, welcome,
)
from app.staff_attendance.access import ROLE_NAME, Ctx
from app.staff_attendance.admin import FEATURES, view_branch
from app.staff_attendance.calendar import day_detail, kind_of, month_grid
from app.staff_attendance.clock import add_days, hm, hours, num
from app.staff_attendance.days import GROUPS, build_days, group_counts, totals
from app.staff_attendance.wa import show_phone

EN = i18n.of(None)  # the page is in English
OFF_PRESETS = ["Sun", "Sun, 2nd and 4th Saturday", "Sun, alternate Saturday", "Sat, Sun", "none"]
LEVEL_NAME = {"staff": "Staff", "branch_manager": "Branch manager", "hr": "HR"}
RADIUS = {"min": 30, "max": 5000, "usual": 150}
FILES = [("monthly", "Monthly attendance summary (1 row per person)"), ("daily", "Daily (1 row per person per day)"),
         ("marks", "Every mark (with selfie links)"), ("leave", "Leave list"), ("requests", "Requests (permission, correction, other)")]


# ---------- small helpers ----------

def _id(q: dict, key: str) -> int:
    return int(clock.number(q.get(key)))


def _text(q: dict, key: str) -> str:
    return (q.get(key) or "").strip()


def _day(typed: str | None, instead: str) -> str:
    return typed if clock.is_day(typed) and "2000" <= typed < "2100" else instead


def _month(typed: str | None, instead: str) -> str:
    return typed if clock.is_month(typed) and "2000" <= typed < "2100" else instead


def _time(t: int | None) -> str:
    return clock.nice(t) if t else ""


def _when(t: int | None) -> str:
    return f"{clock.ist(t)['day']} {clock.nice(t)}" if t else ""


def _line(*parts) -> str:
    return " · ".join(p for p in parts if p)


def _where(s: dict) -> str:
    return _line(s["branch_name"], s["team"])


def _map(lat: float | None, lng: float | None) -> str | None:
    return None if lat is None else f"https://maps.google.com/?q={num(lat)},{num(lng)}"


def _choices(pairs) -> list[dict]:
    return [{"value": value, "label": label} for value, label in pairs]


def _names(rows: list[dict]) -> list[dict]:
    return _choices((r["id"], r["name"]) for r in rows)


def _by_name(name: str) -> tuple:
    """By name whatever the capitals."""
    return name.casefold(), name.swapcase()


def _overtime(ctx: Ctx) -> bool:
    return ctx.company["overtime_on"] != 0


def _files(ctx: Ctx) -> list[dict]:
    """The Excel files this person may download; none without the right."""
    if not ctx.can("excel"):
        return []
    return _choices(FILES + ([("log", "Change log")] if ctx.can("log") else []))


# ---------- Today ----------

CHECK = {  # a surprise check: its text, and whether that is good news
    "scheduled": ("Planned", ""), "sent": ("Waiting for answer", "wait"), "confirmed": ("Confirmed", "good"),
    "failed": ("Failed", "bad"), "missed": ("Missed", "bad"), "skipped": ("Not sent", ""),
}


def today(ctx: Ctx, q: dict) -> dict:
    """q: from (the day), show ("all" | "review"), team.
    day, show, team; teams: [name] to filter by; overtime: show that column
    counts    [{key, label, n}]: in, late, leave, absent, flags, notyet, off (the same numbers as the WhatsApp Today button and
              the 10:30 summary), forgot, long_breaks, checks_missed, needs_review
    waiting   leave and other requests waiting (the whole office, whatever the team)
    alerts    {total, more: how many are not in the list, list: [{staff_id, at, who, what}]}, oldest first, 30 at most;
              each opens that person's day in the calendar
    people    [{id, name, where, status, kind, in, out ("06:31 PM" | "on shift" | "Forgot" | ""), hours "8.50", short: "" or
              "need 9.00", break "45 min", long_break: "" or "Long break: 75 min", overtime "1 h 5 min", shift, roster: set in
              the roster, checks: the first check-in's GPS distance, office internet, selfie and QR in one line}]
              show = review: only those with a flag
    marks     every check-in / check-out, newest first [{id, staff_id, selfie: "yes" (/selfie/<id>) | "deleted" | "", name, office,
              in: true = check-in, at, time, status, map: link or None, distance, gps "GPS ±12 m", wifi: "Office" | "Not office" |
              "", qr: scanned, flags: why flagged, review: ok | needs_review | approved | rejected, reviewed "approved by Priya
              (HR)", can_review}]
    surprise  {on: the feature is on, list: [{staff_id, name, office, sent, result, tone: good | bad | wait | "", answered, map,
              distance, note}]}
    files     choices for the download; files_from, files_to: its dates to start with"""
    company, cid, office = ctx.company, ctx.company["id"], view_branch(ctx)
    day, team = _day(q.get("from"), clock.today()), _text(q, "team")
    review_only = q.get("show") == "review"
    only = admin.team_ids(ctx, team)

    def mine(staff_id: int) -> bool:
        return only is None or staff_id in only

    people = [r for r in build_days(company, day, day, office) if mine(r["staff"]["id"])]
    marks = [m for m in db.marks_between(cid, day, day, office) if mine(m["staff_id"])]
    checks = db.surprises_between(cid, day, day, office)
    flagged = [m for m in marks if m["review"] == "needs_review"]
    missed = [c for c in checks if c["status"] in ("missed", "failed")]
    qr_offices = {b["id"] for b in db.branches(cid) if b["qr_on"]}
    first_in: dict[int, dict] = {}
    for m in marks:
        had = first_in.get(m["staff_id"])
        if m["kind"] == "in" and m["review"] != "rejected" and (not had or m["at"] < had["at"]):
            first_in[m["staff_id"]] = m
    counts = [(key, GROUPS[key]["title"], n) for key, n in group_counts(people).items()] + [
        ("forgot", "Forgot check-out", sum(r["forgot_out"] for r in people)),
        ("long_breaks", "Long breaks", sum(r["long_break_min"] > 0 for r in people)),
        ("checks_missed", "Quick checks missed / failed", len(missed)), ("needs_review", "Needs review", len(flagged))]
    alerts = _alerts(people, flagged, [c for c in missed if mine(c["staff_id"])])
    return {
        "day": day, "show": "review" if review_only else "all", "team": team, "teams": admin.team_filter(ctx), "overtime": _overtime(ctx),
        "counts": [{"key": key, "label": label, "n": n} for key, label, n in counts],
        "waiting": len(db.leaves(cid, status="pending", branch_id=office)) + len(db.requests(cid, status="pending", branch_id=office)),
        "alerts": {"total": len(alerts), "more": max(0, len(alerts) - 30), "list": alerts[:30]},
        "people": [_person_now(r, first_in.get(r["staff"]["id"]), qr_offices) for r in people if not review_only or GROUPS["flags"]["test"](r)],
        "marks": [_mark(ctx, m) for m in (flagged if review_only else marks)],
        "surprise": {"on": bool(company["surprise_on"]), "list": [_check(c) for c in checks if c["status"] != "scheduled"]},
        "files": _files(ctx), "files_from": f"{day[:8]}01", "files_to": day,
    }


def _alerts(people: list[dict], flagged: list[dict], missed: list[dict]) -> list[dict]:
    found = [(m["at"], m["staff_id"], f"{m['staff_name']} · {_time(m['at'])} {'check-in' if m['kind'] == 'in' else 'check-out'}",
              m["flags"] or "Needs review") for m in flagged]
    found += [(r["last_out"] or r["first_in"], r["staff"]["id"], f"{r['staff']['name']} · break",
               f"Long break: {r['long_break_min']} min ({r['shift']['break_min']} min allowed)") for r in people if r["long_break_min"]]
    for c in missed:
        at, what = c["sent_at"] or c["due_at"], "not answered" if c["status"] == "missed" else "failed"
        found.append((at, c["staff_id"], f"{c['staff_name']} · {_time(at)}", f"Surprise check {what}{': ' + c['note'] if c['note'] else ''}"))
    return [dict(zip(("at", "staff_id", "who", "what"), x)) for x in sorted(found, key=lambda x: x[0])]


def _person_now(r: dict, first: dict | None, qr_offices: set[int]) -> dict:
    s, sh = r["staff"], r["shift"]
    return {
        "id": s["id"], "name": s["name"], "where": _where(s), "status": r["status"], "kind": kind_of(r["status"]), "in": _time(r["first_in"]),
        "out": _time(r["last_out"]) or ("on shift" if r["still_in"] else "Forgot" if r["forgot_out"] else ""),
        "hours": hours(r["worked_sec"]) if r["worked_sec"] else "", "short": f"need {hours(r['need_sec'])}" if r["short_hours"] else "",
        "break": hm(r["break_sec"]) if r["break_sec"] else "",
        "long_break": f"Long break: {r['long_break_min']} min" if r["long_break_min"] else "",
        "overtime": hm(r["overtime_sec"]) if r["overtime_sec"] else "", "shift": _line(sh["name"], sh["label"]), "roster": r["rostered"],
        "checks": _checks(first, s["branch_id"] in qr_offices and not s["field_staff"]),
    }


def _has_selfie(m: dict) -> bool:
    return bool(m["selfie_file"] or m["drive_file_id"])


def _checks(m: dict | None, qr_on: bool) -> str:
    """ "GPS 40 m · Office internet ✓ · Selfie ✓ · QR ✗": the first check-in of the day. QR only where it is on."""
    if not m:
        return ""
    gps = clock.pretty_distance(m["distance_m"]) or ("–" if m["lat"] is None else "✓")
    return _line(f"GPS {gps}", f"Office internet {({1: '✓', 0: '✗'}).get(m['wifi_ok'], '–')}",
                 f"Selfie {'✓' if _has_selfie(m) or m['selfie_deleted'] else '–'}",
                 f"QR {'✓' if m['qr_ok'] else '✗'}" if qr_on or m["qr_ok"] else "")


def _mark(ctx: Ctx, m: dict) -> dict:
    by = f" by {m['reviewed_by']}" if m["reviewed_by"] else ""
    return {
        "id": m["id"], "staff_id": m["staff_id"], "selfie": "deleted" if m["selfie_deleted"] else "yes" if _has_selfie(m) else "",
        "name": m["staff_name"], "office": m["branch_name"] or "", "in": m["kind"] == "in", "at": m["at"], "time": _time(m["at"]),
        "status": m["status"], "map": _map(m["lat"], m["lng"]), "distance": clock.pretty_distance(m["distance_m"]),
        "gps": f"GPS ±{m['accuracy_m']} m" if m["accuracy_m"] else "", "wifi": {1: "Office", 0: "Not office"}.get(m["wifi_ok"], ""),
        "qr": bool(m["qr_ok"]), "flags": m["flags"], "review": m["review"],
        "reviewed": f"{m['review']}{by}" if m["review"] not in ("ok", "needs_review") else "",
        "can_review": m["review"] == "needs_review" and ctx.can("review"),
    }


def _check(c: dict) -> dict:
    result, tone = CHECK[c["status"]]
    return {"staff_id": c["staff_id"], "name": c["staff_name"], "office": c["branch_name"] or "", "sent": _time(c["sent_at"] or c["due_at"]),
            "result": result, "tone": tone, "answered": _time(c["answered_at"]), "map": _map(c["lat"], c["lng"]),
            "distance": clock.pretty_distance(c["distance_m"]), "note": c["note"] or ""}


# ---------- Calendar: one person's month, and one day of it ----------

def calendar(ctx: Ctx, q: dict) -> dict:
    """q: staff (id), month, day (a picked day; its month is then shown).
    people  choices: active first, then who left ("Asha (left) · North"). Someone of another office who was asked for by a link
            is put on top when this person may see them.
    staff   the one shown: id, or None when there is nobody yet (then month_grid and detail are None too)
    month, day; grid: calendar.month_grid (title, weekdays, lead, cells, legend, prev, next)
    detail  calendar.day_detail (title, lines, marks, breaks, checks, requests, note), None = no day picked. A mark with
            selfie = true has its photo at /selfie/<id>"""
    cid, asked, this_day = ctx.company["id"], _id(q, "staff"), clock.today()
    people = db.staff_list(cid, False, view_branch(ctx))
    if asked and all(s["id"] != asked for s in people):
        people = [s for s in db.staff_list(cid, False, ctx.branch_id) if s["id"] == asked] + people
    picked = next((s for s in people if s["id"] == asked), None) or next((s for s in people if s["active"]), None) or next(iter(people), None)
    day = _day(q.get("day"), "") or None
    month = day[:7] if day else _month(q.get("month"), this_day[:7])
    out = {"people": _choices((s["id"], _line(s["name"] + ("" if s["active"] else " (left)"), s["branch_name"])) for s in people),
           "staff": picked and picked["id"], "month": month, "day": day, "grid": None, "detail": None}
    if picked:
        out["grid"] = month_grid(ctx.company, picked, month, tr=EN, status_title=lambda r: r["status"])
        out["detail"] = day_detail(ctx.company, picked, day, tr=EN, selfies=True) if day else None
    return out


# ---------- Reports: totals per person over some days, and the printable month ----------

_SUMMED = ("work", "present", "late", "absent", "leave", "off", "hol", "hrs", "ot", "short", "review", "unpaid")


def _office_picked(ctx: Ctx, q: dict, offices: list[dict]) -> int | None:
    """The report's own office filter (q "branch", empty = all), else the office picked for the whole page."""
    if ctx.branch_id:
        return ctx.branch_id
    if "branch" in q:
        return next((b["id"] for b in offices if b["id"] == _id(q, "branch")), None)
    return ctx.view


def _people_totals(company: dict, rows: list[dict], from_day: str, to_day: str) -> list[dict]:
    """days.totals by name, each with its loss-of-pay days ("unpaid": leave beyond the balance, or of an unpaid type)."""
    by = sorted(totals(rows).values(), key=lambda a: _by_name(a["s"]["name"]))
    years = range(int(from_day[:4]), int(to_day[:4]) + 1)
    with db.crew(a["s"]["id"] for a in by):
        for a in by:
            a["unpaid"] = sum(n for y in years for d, n in leaves.lop_days(company, a["s"], y).items() if from_day <= d <= to_day)
    return by


def _numbers(a: dict) -> dict:
    return {"work": a["work"], "present": a["present"], "late": a["late"], "absent": a["absent"], "leave": a["leave"], "unpaid": a["unpaid"],
            "off": a["off"], "holidays": a["hol"], "hours": hours(a["hrs"]), "overtime": hours(a["ot"]), "short": a["short"],
            "flagged": a["review"]}


def _total_row(a: dict) -> dict:
    s = a["s"]
    return {"id": s["id"], "name": s["name"], "left": not s["active"], "where": _where(s), **_numbers(a)}


def reports(ctx: Ctx, q: dict) -> dict:
    """q: from, to (62 days at most, not after today), branch ("" = all offices), team.
    from, to, branch (id or None), team; offices: choices (a branch manager: none); teams: [name]; overtime: show that column
    people    [{id, name, left, where, and the numbers}], by name. Numbers: work (working days), present, late, absent, leave,
              unpaid (loss-of-pay days), off, holidays, hours "168.50", overtime "3.25" (hours), short (days with short hours),
              flagged (days waiting for review)
    late      the ten most often late [{id, name, late, percent: length of the bar}]
    weekly    last week's Monday alert {title, text: None = nothing for last week yet}; None for a branch manager
    files     choices of /file/excel (type); it takes the same from, to and team, and office = branch
    salary_month  the month of the salary file, None = not allowed
    print_month   the month of the printable report (the screen "person": staff = one person, each = 1: everyone)"""
    company, cid, this_day = ctx.company, ctx.company["id"], clock.today()
    to_day = min(_day(q.get("to"), this_day), this_day)
    from_day = min(_day(q.get("from"), f"{this_day[:7]}-01"), to_day)
    to_day = min(to_day, add_days(from_day, 61))
    offices = [] if ctx.branch_id else db.branches(cid)
    office, team = _office_picked(ctx, q, offices), _text(q, "team")
    rows = [r for r in build_days(company, from_day, to_day, office) if not team or r["staff"]["team"] == team]
    people = _people_totals(company, rows, from_day, to_day)
    late = sorted((a for a in people if a["late"]), key=lambda a: -a["late"])[:10]
    return {
        "from": from_day, "to": to_day, "branch": office, "team": team, "overtime": _overtime(ctx),
        "offices": _names(offices), "teams": db.teams(cid, office),
        "people": [_total_row(a) for a in people],
        "late": [{"id": a["s"]["id"], "name": a["s"]["name"], "late": a["late"], "percent": clock.half_up(a["late"] / late[0]["late"] * 100)}
                 for a in late],
        "weekly": None if ctx.branch_id else _last_week(company),
        "files": _files(ctx), "salary_month": to_day[:7] if ctx.can("excel") and ctx.pay_ok() else None, "print_month": to_day[:7],
    }


def _last_week(company: dict) -> dict:
    """The Monday alert as the owner / HR got it: the whole company."""
    monday = add_days(rosters.monday(None), -7)
    sunday = add_days(monday, 6)
    return {"title": f"{clock.weekday_of(monday)} {monday} to {sunday}", "text": jobs.weekly_text(company, monday, sunday)}


def person(ctx: Ctx, q: dict) -> dict | None:
    """The monthly report to print; no salary on it. The same numbers as Reports.
    q: month, staff (one person) or nobody = everyone, then also: branch, team, each ("1" = every person's days too).
    company, month, month_name; so_far: "1 to 23, so far" while the month runs, else ""; about: "North · Team Sales"
    made      "2026-11-23 09:02 AM by Priya (HR)"; overtime: show that column
    summary   {rows: people as in reports(), total: {people, and the numbers added up} or None for one person or nobody};
              None when one person was asked for
    people    [{id, name, about: office, team and phone, the numbers, days: [{day, weekday, status "Late (12 min)", kind, in, out,
              hours, break, overtime ("8.50" or ""), notes}]}]: the one person, or everyone with each = 1, else []
    None when that person is not one this login may see."""
    company, cid, this_day = ctx.company, ctx.company["id"], clock.today()
    month = _month(q.get("month"), this_day[:7])
    from_day, last = f"{month}-01", f"{month}-{clock.days_in_month(month)}"
    to_day = min(last, this_day)
    offices = db.branches(cid, ctx.branch_id)
    office, team = _office_picked(ctx, q, offices), _text(q, "team")
    one = next((s for s in db.staff_list(cid, False, ctx.branch_id) if s["id"] == _id(q, "staff")), None)
    if q.get("staff") and not one:
        return None
    rows = build_days(company, from_day, to_day, None if one else office, one and one["id"])
    if team and not one:
        rows = [r for r in rows if r["staff"]["team"] == team]
    everyone = _people_totals(company, rows, from_day, to_day)
    days: dict[int, list[dict]] = {}
    for r in rows:
        days.setdefault(r["staff"]["id"], []).append(r)
    if one:
        shown = everyone or [{"s": one, **dict.fromkeys(_SUMMED, 0)}]
        about = _line(one["branch_name"], one["name"])
    else:
        shown = everyone if q.get("each") == "1" else []
        about = _line(next((b["name"] for b in offices if b["id"] == office), "") if office else "All offices", team and f"Team {team}")
    total = {k: sum(a[k] for a in everyone) for k in _SUMMED}
    return {
        "company": company["name"], "month": month, "month_name": clock.month_name(month),
        "so_far": f"1 to {to_day[8:]}, so far" if from_day <= to_day < last else "", "about": about,
        "made": f"{_when(clock.now())} by {ctx.by}", "overtime": _overtime(ctx),
        "summary": None if one else {"rows": [_total_row(a) for a in everyone],
                                     "total": {"people": len(everyone), **_numbers(total)} if len(everyone) > 1 else None},
        "people": [{"id": a["s"]["id"], "name": a["s"]["name"], "about": _line(_where(a["s"]), f"+{a['s']['phone']}"), **_numbers(a),
                    "days": [_printed_day(r) for r in days.get(a["s"]["id"], [])]} for a in shown],
    }


def _printed_day(r: dict) -> dict:
    late = f" ({r['late_min']} min)" if r["status"] == "Late" else ""
    return {
        "day": r["day"], "weekday": clock.weekday_of(r["day"]), "status": r["status"] + late, "kind": kind_of(r["status"]),
        "in": _time(r["first_in"]), "out": _time(r["last_out"]),
        **{key: hours(r[sec]) if r[sec] else "" for key, sec in (("hours", "worked_sec"), ("break", "break_sec"), ("overtime", "overtime_sec"))},
        "notes": _line("Needs review" if r["review"] else "", r["long_break_min"] and f"Long break {r['long_break_min']} min",
                       "Forgot check-out" if r["forgot_out"] else "", r["short_hours"] and f"Short hours (need {hours(r['need_sec'])})",
                       "Permission" if r["permissions"] else "", "Roster" if r["rostered"] else ""),
    }


# ---------- Leave & requests ----------

LEAVE_TABS = ("pending", "approved", "rejected", "cancelled", "all")


def leave(ctx: Ctx, q: dict) -> dict:
    """q: status (pending | approved | rejected | cancelled | all), staff (id).
    pending    everything waiting, oldest first [{key "l:12" / "r:5", id, request: false = leave (leave-decide), true =
               request-decide, staff_id, name, type, when, reason, balance, step: "First OK by Mano" | "Your OK, then HR" | "",
               can_decide, approve: the text of its Approve button, why_not}]
    approve_all  the keys for the button "Approve all" (items = joined with commas); empty = no button
    tabs       [{key, n}] of the leave list (all: n = None); status, staff: what is picked
    leaves     [{id, staff_id, name, type, dates, days, reason, status, from "WhatsApp" | "Added in panel", decided: "by Priya
               (HR)" or who cancelled it and why, can_decide, can_cancel (needs a reason of 3 letters or more)}]
    requests   permission, correction, other, 200 at most [{id, staff_id, name, kind, when, reason, status, decided}]
    people     active staff [{value, label, can_add: leave may be put in for them}], for the filter and for "Add leave"
    types      the leave types to pick from (names)
    balances   {year, types: [names of the columns], rows: [{id, name, left: [days, None = no limit], unpaid: loss-of-pay days
               this month}]}
    leave_types  every type [{id, name, comp_off, per_year (0 = no limit), carry_max, paid, active}]; None = may not change them
    holidays     [{day, name, label "Mon 11 Jan 2027"}]; None = may not change them"""
    company, cid, office = ctx.company, ctx.company["id"], view_branch(ctx)
    status = q.get("status") if q.get("status") in LEAVE_TABS else "pending"
    staff_id = _id(q, "staff") or None
    everyone = {s["id"]: s for s in db.staff_list(cid, False, office)}
    items, every = admin.pending_items(ctx), db.leaves(cid, branch_id=office)
    found = [lv for lv in every if status in ("all", lv["status"]) and staff_id in (None, lv["staff_id"])]
    asked = db.requests(cid, status=None if status == "all" else status, staff_id=staff_id, branch_id=office)[:200]
    may_decide = {it["key"] for it in items if it["how"]}
    counts = Counter(lv["status"] for lv in every)
    with db.crew(everyone):
        shown = [_leave_row(ctx, lv, everyone[lv["staff_id"]], may_decide) for lv in found]
        balances = _balances(company, [s for s in everyone.values() if s["active"]])
    return {
        "pending": [_waiting(it) for it in items], "approve_all": [it["key"] for it in items if it["how"]],
        "tabs": [{"key": key, "n": None if key == "all" else counts[key]} for key in LEAVE_TABS],
        "status": status, "staff": staff_id, "leaves": shown,
        "requests": [_request_row(r) for r in asked],
        "people": [{"value": s["id"], "label": s["name"], "can_add": _may_add(ctx, s)} for s in everyone.values() if s["active"]],
        "types": leaves.type_names(company), "balances": balances,
        "leave_types": [_leave_type(t) for t in db.leave_types(cid, True)] if ctx.can("leave_types") else None,
        "holidays": [{"day": h["day"], "name": h["name"], "label": f"{clock.weekday_of(h['day'])} {clock.long_day(h['day'])}"}
                     for h in db.holidays(cid)] if ctx.can("holidays") else None,
    }


def _waiting(it: dict) -> dict:
    row, first = it["row"], it["how"] == "first"
    return {
        "key": it["key"], "id": row["id"], "request": it["key"][0] == "r", "staff_id": row["staff_id"], "name": it["staff"]["name"],
        "type": it["type"], "when": it["when"], "reason": it["reason"] or "", "balance": it["bal"],
        "step": f"First OK by {row['first_by']}" if row["level"] == 2 else "Your OK, then HR" if first else "",
        "can_decide": bool(it["how"]), "approve": "Approve (send to HR)" if first else "Approve",
        "why_not": "" if it["how"] else "Your own: someone else decides" if it["own"] else "Waiting for the final OK (HR)",
    }


def _leave_row(ctx: Ctx, lv: dict, st: dict, may_decide: set[str]) -> dict:
    by = f"by {lv['decided_by']}" if lv["decided_by"] else ""
    cancelled = lv["status"] == "cancelled" and lv["cancelled_by"]
    return {
        "id": lv["id"], "staff_id": st["id"], "name": lv["staff_name"], "type": lv["type"], "dates": leaves.dates(lv),
        "days": leaves.leave_days(ctx.company, st, lv), "reason": lv["reason"], "status": lv["status"],
        "from": "Added in panel" if lv["source"] == "admin" else "WhatsApp",
        "decided": f"cancelled by {lv['cancelled_by']}: {lv['cancel_reason']}" if cancelled else by,
        "can_decide": lv["status"] == "pending" and f"l:{lv['id']}" in may_decide,
        "can_cancel": lv["status"] == "approved" and not approval.is_self(ctx.company, st, user=ctx.user),
    }


def _request_row(r: dict) -> dict:
    return {
        "id": r["id"], "staff_id": r["staff_id"], "name": r["staff_name"], "kind": requests.KIND_NAME[r["kind"]], "when": requests.when(r),
        "reason": r["reason"], "status": r["status"],
        "decided": f"by {r['decided_by']}" if r["decided_by"] else f"first OK by {r['first_by']}" if r["level"] == 2 else "",
    }


def _may_add(ctx: Ctx, st: dict) -> bool:
    """The same rule as admin.add_leave: never their own; a branch manager only for ordinary staff."""
    return not approval.is_self(ctx.company, st, user=ctx.user) and not (ctx.user["role"] == "branch_manager" and st["level"] != "staff")


def _balances(company: dict, people: list[dict]) -> dict:
    """This year's balances of the paid types that have one."""
    names = [t["name"] for t in leaves.types(company) if t["paid"] and (t["per_year"] > 0 or t["kind"] == "comp_off")]
    this_month, rows = clock.today()[:7], []
    for s in people:
        have = leaves.balances(company, s)
        rows.append({"id": s["id"], "name": s["name"], "left": [have[n]["left"] for n in names],
                     "unpaid": leaves.lop_in_month(company, s, this_month)})
    return {"year": this_month[:4], "types": names, "rows": rows}


def _leave_type(t: dict) -> dict:
    return {"id": t["id"], "name": t["name"], "comp_off": t["kind"] == "comp_off", "per_year": t["per_year"], "carry_max": t["carry_max"],
            "paid": bool(t["paid"]), "active": bool(t["active"])}


# ---------- Staff & shifts ----------

def staff(ctx: Ctx, q: dict) -> dict:
    """q: team. Everyone this person may see, whatever office is picked for the page.
    team, teams: [name] (filter, and suggestions for a person's team)
    can_add      may add, import, remove, add back, set a team, send the welcome; can_shifts: may change shifts
    shows_salary the monthly salary is in the answer (only then: each person's salary and salary_text)
    people       active first [{id, name, phone, phone_text, level (name), tamil, consent: {ok, text "Agreed" / where the welcome is,
                 when}, can_welcome, office ("Field staff" for them), team, can_team, shift, shift_label, weekly_off "Sun (company
                 rule)", joined_on, left_on (days or ""), active, can: "remove" (staff-active on=0, last_day) | "keep" (they leave
                 after left_on: on=1) | "add_back" (they are gone: on=1, joined_on) | "", edit: what the form starts with for
                 staff-add with the same phone: name, phone, branch_id, shift_id (None = the default), team, field_staff, level,
                 weekly_off (text to type: "Sun,Sat2", "none", "default" = company / shift rule), joined_on, monthly_salary}]
    form         for "Add": offices: choices ("" = first office; a branch manager only their own), shifts: choices ("" = the
                 default), levels: choices, weekly_offs: suggestions, company_weekly_off: the rule in words
    shifts       [{id, name, default, flexible, times, split "14:00" or "", split_middle: not set, so the middle, late "10 min" |
                 "after 11:00" | "never", break, weekly_off "" = the company's rule, people, can_edit, can_default, can_remove,
                 edit: the fields of shift-save}]
    today        for the date fields (last working day, joins again on)"""
    company, cid, team = ctx.company, ctx.company["id"], _text(q, "team")
    rows = db.shifts(cid)
    usual = db.default_shift(cid)
    usual_id = usual["id"] if usual else None
    shapes = {r["id"]: shifts.shape(r) for r in db.shifts(cid, True)}  # a removed shift too: people may still be on it

    def shift_of(s: dict) -> dict:
        return shapes.get(s["shift_id"]) or shapes.get(usual_id) or shifts.of(cid, s)

    offices = _names(db.branches(cid, ctx.branch_id))
    everyone = db.staff_list(cid, False, ctx.branch_id)
    if ctx.branch_id:  # how many are on each shift: in their own office only
        here = Counter(s["shift_id"] or usual_id for s in everyone if s["active"])
        rows = [{**r, "people": here[r["id"]]} for r in rows]
    levels = [(k, v) for k, v in LEVEL_NAME.items() if not (ctx.branch_id and k == "hr")]
    usual_text = f"{usual['name']} · {shifts.shape(usual)['label']} (default)" if usual else "Company default"
    return {
        "team": team, "teams": db.teams(cid, ctx.branch_id), "can_add": ctx.can("staff_add"), "can_shifts": ctx.can("staff_edit"),
        "shows_salary": ctx.pay_ok(), "today": clock.today(),
        "people": [_person(ctx, s, shift_of(s)) for s in everyone if not team or s["team"] == team],
        "form": {
            "offices": offices if ctx.branch_id else [*_choices([("", "First office")]), *offices],
            "shifts": _choices([("", usual_text),
                                *((r["id"], f"{r['name']} · {shifts.shape(r)['label']}") for r in rows if r["id"] != usual_id)]),
            "levels": _choices(levels), "weekly_offs": OFF_PRESETS, "company_weekly_off": weeklyoff.describe(company["weekly_off"]),
        },
        "shifts": [_shift(ctx, r, r["id"] == usual_id) for r in rows],
    }


def _person(ctx: Ctx, s: dict, sh: dict) -> dict:
    company, may_change = ctx.company, ctx.can("staff_add")
    gone = admin.gone(s)
    if s["weekly_off"] != "default":
        off = weeklyoff.describe(s["weekly_off"])
    else:
        off = f"{weeklyoff.describe(shifts.rule_of(company, s, sh))} ({'company' if sh['weekly_off'] is None else 'shift'} rule)"
    edit = {"name": s["name"], "phone": s["phone"], "branch_id": s["branch_id"], "shift_id": s["shift_id"], "team": s["team"] or "",
            "field_staff": bool(s["field_staff"]), "level": s["level"], "weekly_off": s["weekly_off"] or "none",
            "joined_on": s["joined_on"] or ""}
    pay = {}
    if ctx.pay_ok():
        edit["monthly_salary"] = s["monthly_salary"]
        pay = {"salary": s["monthly_salary"], "salary_text": "" if s["monthly_salary"] is None else f"₹{num(s['monthly_salary'])}"}
    return {
        "id": s["id"], "name": s["name"], "phone": s["phone"], "phone_text": show_phone(s["phone"]), "level": LEVEL_NAME[s["level"]],
        "tamil": s["lang"] == "ta", "consent": {**welcome.status_line(s), "when": _when(s["consent_at"])},
        "can_welcome": may_change and bool(s["active"]) and not s["consent_at"],
        "office": "Field staff" if s["field_staff"] else s["branch_name"] or "First office", "team": s["team"] or "",
        "can_team": may_change and bool(s["active"]), "shift": sh["name"], "shift_label": sh["label"], "weekly_off": off,
        "joined_on": s["joined_on"] or "", "left_on": s["left_on"] or "", "active": bool(s["active"]),
        "can": "" if not may_change else "add_back" if gone else "keep" if s["left_on"] else "remove", **pay, "edit": edit,
    }


def _shift(ctx: Ctx, row: dict, is_default: bool) -> dict:
    sh, may_change = shifts.shape(row), ctx.can("staff_edit")
    flexible = sh["flexible"]
    late = (f"after {sh['win_end']}" if sh["win_end"] else "never") if flexible else f"{sh['grace']} min"
    edit = {key: "" if row[key] is None else row[key] for key in (
        "id", "name", "kind", "start_time", "end_time", "split_time", "grace_min", "hours_needed", "window_start", "window_end", "break_mode",
        "break_min")}
    own_rule = row["weekly_off"] is not None
    return {
        "id": row["id"], "name": row["name"], "default": is_default, "flexible": flexible, "times": sh["label"], "split": sh["split"] or "",
        "split_middle": not flexible and not sh["split_set"], "late": late, "break": shifts.break_label(sh),
        "weekly_off": weeklyoff.describe(row["weekly_off"]) if own_rule else "", "people": row["people"],
        "can_edit": may_change, "can_default": may_change and not is_default, "can_remove": may_change and not is_default,
        "edit": {**edit, "weekly_off": (row["weekly_off"] or "none") if own_rule else ""},
    }


def roster(ctx: Ctx, q: dict) -> dict:
    """The week's grid: see roster.view."""
    return rosters.view(ctx, q.get("week"), q)


# ---------- Salary (Owner / HR; the route checks pay_ok) ----------

_COLUMNS = [  # (the sheet's column, the screen's name)
    ("Monthly salary", "Monthly salary"), ("Days in month", "Days in month"), ("Daily rate", "Daily rate"), ("Paid days", "Paid days"),
    ("Not paid days", "Not paid (loss of pay) days"), ("Overtime hours", "Overtime (h)"), ("Overtime pay", "Overtime pay"),
    ("Extra pay (off day / holiday work)", "Off-day / holiday extra pay"), ("Salary", "Salary"),
]


def _rupees(x: float | str) -> str:
    """1234567.4 → "₹12,34,567.40", nothing → "–"."""
    if x == "":
        return "–"
    whole, part = clock.fixed(x, 2).split(".")
    return "₹" + re.sub(r"\B(?=(\d\d)*\d{3}$)", ",", whole) + "." + part


def salary(ctx: Ctx, q: dict) -> dict | None:
    """The same rows as the salary Excel file. q: month (this month at the latest), team.
    month, month_name, max_month, team, teams: [name]; title, note: how it is counted, in words
    columns    their names, after the person's
    rows       [{name, where, cells: [text, one per column], not_paid "absent 1 · unpaid leave 0.5"}]
    total      {label "Total (12 people)", cells ("" where a sum means nothing)}, None = nobody
    final      None = not final yet, else {when, by}; can_final / can_reopen: the button to offer (salary-month: month, do = final |
               reopen); estimate: the month has not ended, the numbers are so far
    phone      where "Send to my WhatsApp" goes ("" = this login has no number: the owner adds it under Logins)
    finalised  the last 12 final months [{month, name, when, by}]; last_month: the one to offer for "Mark as final" """
    if not ctx.pay_ok():
        return None
    company, cid, this_month = ctx.company, ctx.company["id"], clock.today()[:7]
    month, team = min(_month(q.get("month"), this_month), this_month), _text(q, "team")
    sheet = salaries.salary_sheet(company, month, lambda phone: phone, view_branch(ctx), admin.team_ids(ctx, team))
    at = {name: i for i, name in enumerate(sheet["head"])}
    shown = [(at[name], title, sheet["money"][at[name]]) for name, title in _COLUMNS if name in at]

    def cell(value, money: bool) -> str:
        return _rupees(value) if money else num(value)

    def total(i: int) -> float:
        return clock.half_up(sum(r[i] for r in sheet["rows"] if r[i] != "") * 100) / 100

    no_sum = {at["Days in month"], at["Daily rate"]}
    n, final, done = len(sheet["rows"]), db.salary_month(cid, month), db.salary_months(cid)
    return {
        "month": month, "month_name": clock.month_name(month), "max_month": this_month, "team": team, "teams": admin.team_filter(ctx),
        "title": sheet["title"], "note": sheet["note"], "columns": [title for _, title, _ in shown],
        "rows": [{"name": r[at["Name"]], "where": _line(r[at["Office"]], r[at["Team"]]), "cells": [cell(r[i], money) for i, _, money in shown],
                  "not_paid": f"absent {num(r[at['Absent days']])} · unpaid leave {num(r[at['Unpaid leave']])}"} for r in sheet["rows"]],
        "total": {"label": f"Total ({n} {'person' if n == 1 else 'people'})",
                  "cells": ["" if i in no_sum else cell(total(i), money) for i, _, money in shown]} if n else None,
        "final": {"when": _when(final["finalised_at"]), "by": final["finalised_by"]} if final else None,
        "can_final": not final and month < this_month, "can_reopen": bool(final), "estimate": not final and month == this_month,
        "phone": show_phone(ctx.user["phone"]),
        "finalised": [{"month": m["month"], "name": clock.month_name(m["month"]), "when": _when(m["finalised_at"]), "by": m["finalised_by"]}
                      for m in done[:12]],
        "last_month": add_days(f"{this_month}-01", -1)[:7],
    }


# ---------- Features ON / OFF ----------

SWITCHES = [  # (key of FEATURES, label, what it does)
    ("surprise", "Surprise checks", 'A random "confirm you are in the office" message during the shift'),
    ("selfie", "Live selfie at check-in", "Front camera only, no uploads"),
    ("wifi", "Office internet match", "Needs the office internet address on the Offices page (a changed address is learned from 3 staff "
                                      "inside the office)"),
    ("refuse", "Refuse check-ins surely outside the office", "Off = only flag them for review"),
    ("alerts", "Instant alerts", "WhatsApp alert for a suspicious check-in or a missed surprise check"),
    ("weekly", "Monday weekly alert", "Last week's patterns with the Monday morning summary"),
    ("weeklybm", "Weekly alert to branch managers", "Each branch manager with a WhatsApp number gets their own branch's patterns (needs the "
                                                    "weekly alert on)"),
    ("dailybm", "Daily summary to branch managers", "Each branch manager with a WhatsApp number gets the morning and evening summary for "
                                                    "their own branch"),
    ("twolevel", "Two approval levels", "Branch manager first, then HR"),
    ("salary", "Staff salary view", "Staff see their own salary (WhatsApp and their dashboard) once a month is final"),
    ("dash", "Staff dashboard login", "Staff open their own calendar and leave from a one-time WhatsApp link"),
    ("leave", "Leave apply", "Staff ask for leave on WhatsApp, the leave form and their dashboard. Off = no Leave button; the panel can "
                             "still add leave"),
    ("permission", "Permission requests", "Permission (1-2 hrs) on the staff WhatsApp menu"),
    ("correction", "Correction requests", "Correction request on the staff WhatsApp menu"),
    ("requests", "Other requests", '"Raise a request" on the staff WhatsApp menu'),
    ("breaks", "Lunch break in / out", "Break / End break buttons on WhatsApp. Off = no button; a shift's fixed unpaid break is still taken "
                                       "off"),
    ("overtime", "Overtime", "Off = no overtime on pages and files, and none paid in salary"),
    ("payroll", "Simple salary", "The Salary page, salary files, the WhatsApp salary report and the staff salary view"),
]


def features(ctx: Ctx, q: dict) -> dict:
    """company: the switches [{key, label, note, on}] (feature: key, on = 1 | 0); offices: one switch per office for the office
    QR, the same shape (its screen link is on the Offices screen)."""
    return {
        "company": [{"key": key, "label": label, "note": note, "on": bool(ctx.company[FEATURES[key]])} for key, label, note in SWITCHES],
        "offices": [{"key": f"qr:{b['id']}", "label": f"Office QR · {b['name']}", "note": "Staff scan the rotating code on the office screen",
                     "on": bool(b["qr_on"])} for b in db.branches(ctx.company["id"])],
    }


# ---------- Offices ----------

def offices(ctx: Ctx, q: dict) -> dict:
    """q["ip"]: the visitor's internet address.
    my_ip      it, as text; my_net: what "Use my current address" fills in ("" = not an office address, offer nothing)
    radius     {min, max, usual} in metres
    offices    [{id, name, point "11.0168, 76.9558", map, radius_m, office_ips: the owner's own list, learned: [{id, net, text "learned
               6 Jan from 4 staff, last seen today"}] (office-wifi-forget), circles: extra ones [{id, name, point, map, radius_m}],
               approver: numbers or "company approver", qr_on, screen_url: the link for the office screen, None while the QR is
               off}]"""
    cid, ip, this_day = ctx.company["id"], q.get("ip") or "", clock.today()

    def short(t: int) -> str:
        day = clock.ist(t)["day"]
        return "today" if day == this_day else clock.long_day(day)[:-5]

    nets, circles = db.all_office_nets(cid), db.all_circles(cid)
    return {
        "my_ip": ip, "my_net": netaddr.net_of(ip) if netaddr.is_public(ip) else "", "radius": RADIUS,
        "offices": [{
            "id": b["id"], "name": b["name"], **_circle(b), "office_ips": b["office_ips"],
            "learned": [{"id": n["id"], "net": n["net"], "text": f"learned {short(n['learned_at'])} from {n['staff_n']} staff, last seen "
                                                                 f"{short(n['last_seen_at'])}"} for n in nets if n["branch_id"] == b["id"]],
            "circles": [{"id": c["id"], "name": c["name"] or "Circle", **_circle(c)} for c in circles if c["branch_id"] == b["id"]],
            "approver": ", ".join(show_phone(p) for p in b["leave_to"].split(",")) or "company approver", "qr_on": bool(b["qr_on"]),
            "screen_url": officeqr.screen_url(ctx.company, b) if b["qr_on"] and ctx.can("offices") else None,
        } for b in db.branches(cid)],
    }


def _circle(row: dict) -> dict:
    return {"point": f"{num(row['lat'])}, {num(row['lng'])}", "map": _map(row["lat"], row["lng"]), "radius_m": row["radius_m"]}


# ---------- Change log ----------

def log(ctx: Ctx, q: dict) -> dict:
    """rows: the last 300, newest first [{when, who, what, target, old, new}], "" = nothing."""
    return {"rows": [{"when": _when(c["at"]), "who": c["who"], "what": c["what"], "target": c["target"], "old": c["old_value"] or "",
                      "new": c["new_value"] or ""} for c in db.changes(ctx.company["id"])]}


# ---------- Logins: who may see and approve ----------

def users(ctx: Ctx, q: dict) -> dict:
    """q["team"]: the client's Anril team [{user_id, name, role}].
    users    [{id, name, role, role_name, branch_id, office ("All"; "?" = a branch manager without one), phone, phone_text, signs_in:
             through Anril (else WhatsApp only), active, you, staff_id: the staff record they were linked to, own_staff: its name,
             by_number: found by the same WhatsApp number instead, can_role: name, role and office may be changed, can_switch:
             on / off}]. Everyone's number may be changed.
    team     members not in the list yet [{anril_user_id, name, role: theirs in Anril}], for user-add
    roles, offices, staff ("" = not on staff): choices"""
    cid = ctx.company["id"]
    logins, everyone = db.users(cid), db.staff_list(cid)
    by_id = {s["id"]: s for s in everyone}
    active = [s for s in everyone if s["active"]]
    by_phone = {s["phone"]: s for s in active}
    signed = {u["anril_user_id"] for u in logins}
    return {
        "users": [_user(ctx, u, by_id.get(u["staff_id"]), by_phone.get(u["phone"])) for u in logins],
        "team": [{"anril_user_id": m["user_id"], "name": m["name"], "role": m["role"]}
                 for m in q.get("team") or [] if m["user_id"] not in signed],
        "roles": _choices((key, ROLE_NAME[key]) for key in ("hr", "branch_manager", "owner")), "offices": _names(db.branches(cid)),
        "staff": _choices([("", "– not on staff –"), *((s["id"], f"{s['name']} ({show_phone(s['phone'])})") for s in active)]),
    }


def _user(ctx: Ctx, u: dict, linked: dict | None, same_number: dict | None) -> dict:
    own, you = linked or same_number, u["id"] == ctx.user["id"]
    stays = admin.anril_owner(u)
    return {
        "id": u["id"], "name": u["name"], "role": u["role"], "role_name": ROLE_NAME[u["role"]], "branch_id": u["branch_id"],
        "office": u["branch_name"] or ("?" if u["role"] == "branch_manager" else "All"), "phone": u["phone"],
        "phone_text": show_phone(u["phone"]), "signs_in": bool(u["anril_user_id"]), "active": bool(u["active"]), "you": you,
        "staff_id": linked and linked["id"], "own_staff": own["name"] if own else "", "by_number": bool(own and not linked),
        "can_role": not you and not stays, "can_switch": not you and not (stays and u["active"]),
    }


# ---------- Settings ----------

KEEP_SELFIES = [(90, "3 months"), (180, "6 months"), (365, "1 year"), (730, "2 years"), (0, "Never delete")]
LEVELS = [(1, "Two: branch manager, then HR"), (0, "One: the first approver decides")]
LIMITS = {  # smallest, largest, step
    "remind_out_min": (0, 600, 1), "forgot_out_min": (30, 900, 1), "overtime_min_min": (0, 240, 1), "offday_pay_x": (0, 3, 0.25),
    "holiday_pay_x": (0, 3, 0.25), "surprise_per_day": (1, 3, 1), "surprise_answer_min": (2, 30, 1), "weekly_late_n": (1, 7, 1),
    "weekly_absent_n": (1, 7, 1), "weekly_flag_n": (1, 7, 1), "weekly_missed_n": (1, 20, 1), "weekly_short_n": (1, 7, 1),
    "permission_max_min": (15, 480, 15),
}
VALUES = (  # the settings form, in the page's order
    "selfie_on", "staff_salary_on", "wifi_check_on", "remind_out_min", "forgot_out_min", "wa_number", "weekly_off", "overtime_min_min",
    "offday_pay_x", "holiday_pay_x", "surprise_on", "surprise_per_day", "surprise_answer_min", "refuse_outside", "alerts_on", "alert_to",
    "weekly_on", "weekly_bm_on", "weekly_late_n", "weekly_absent_n", "weekly_flag_n", "weekly_missed_n", "weekly_short_n", "summary_to",
    "daily_bm_on", "summary_morning", "summary_evening", "leave_to", "owner_to", "two_level", "permission_max_min", "keep_selfie_days",
)
MORE_SWITCHES = [  # (setting, label, what off means)
    ("leave_on", "Staff apply for leave (WhatsApp, leave form, their dashboard)", "Off = no Leave button; the panel can still add leave"),
    ("permission_on", "Permission requests (1-2 hrs)", "Off = no Permission row on WhatsApp"),
    ("correction_on", "Correction requests", "Off = no Correction row on WhatsApp"),
    ("other_requests_on", 'Other requests ("Raise a request")', "Off = no Raise a request row on WhatsApp"),
    ("breaks_on", "Break button (Break / End break on WhatsApp)", "Off = no Break button; a shift's fixed unpaid break is still taken off"),
    ("overtime_on", "Overtime", "Off = no overtime on pages and files, none paid in salary"),
    ("salary_on", "Salary", "Off = no Salary page, salary files, WhatsApp salary report or staff salary view"),
]


def settings(ctx: Ctx, q: dict) -> dict:
    """values    {setting: value} for the form (switches 1 / 0, times "10:30", numbers as "919...,919..."); the action "settings" takes
              them back under the same names, the switches too
    switches  the features that are also here [{key: the setting, label, note, on}]
    limits    {setting: {min, max, step}} of the number fields
    keep_selfie_days, two_level: choices
    weekly_off_text  the company's rule in words
    drive     {configured: this server can do it, connected, email}
    templates {rows: [{name, label, state: ok | wait | bad, reason}], checked "Checked with Meta 2026-11-23 09:02 AM" | "Not checked
              with Meta yet", error: why the last check failed, or ""}"""
    c, checked = ctx.company, _when(ctx.company["templates_checked_at"])
    return {
        "values": {key: c[key] for key in VALUES},
        "switches": [{"key": key, "label": label, "note": note, "on": bool(c[key])} for key, label, note in MORE_SWITCHES],
        "limits": {key: {"min": lo, "max": hi, "step": step} for key, (lo, hi, step) in LIMITS.items()},
        "keep_selfie_days": _choices(KEEP_SELFIES), "two_level": _choices(LEVELS), "weekly_off_text": weeklyoff.describe(c["weekly_off"]),
        "drive": {"configured": drive.configured(), "connected": bool(c["drive_refresh_token"]), "email": c["drive_email"] or ""},
        "templates": {"rows": templates.view(c), "checked": f"Checked with Meta {checked}" if checked else "Not checked with Meta yet",
                      "error": c["templates_check_error"]},
    }
