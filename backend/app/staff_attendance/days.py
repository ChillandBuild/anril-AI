"""The one place that decides each person's status for each day:
Present / Late / Off-day work (they came) · Holiday · Weekly off · Leave · Absent · Not yet (not due yet).

Days before a person joined or after their last working day are not rows at all (not absent, not paid). Someone who left
and was added back also has their earlier period(s) (staff_periods): the gap between is not rows either."""
from collections import defaultdict
from operator import itemgetter

from app.staff_attendance import clock, db, requests, shifts


def days_between(from_day: str, to_day: str, most: int = 62) -> list[str]:
    out = []
    while from_day <= to_day and len(out) < most:
        out.append(from_day)
        from_day = clock.add_days(from_day, 1)
    return out


def half_name(leave: dict) -> str:
    return {"first": "first half", "second": "second half"}.get(leave["half"], "half day")


def _in_period(p: dict, day: str) -> bool:
    return not (p["joined_on"] and day < p["joined_on"]) and not (p["left_on"] and day > p["left_on"])


def worked_time(sh: dict, tm: dict, ins: list[dict], outs: list[dict], breaks: list[dict], *, until: int | None = None,
                half_day: bool = False) -> dict:
    """Worked time of one work day: each check-in to the check-out that closed it (an open one up to `until`, when given),
    minus marked breaks inside that time, minus the rest of a FIXED unpaid break that was not marked (time between a
    check-out and the next check-in counts as break taken; no deduction on a half day or a day worked under half the shift).
    → worked, break_sec (all break taken off), marked_sec, long_break_min (marked break over the allowance, else 0)"""
    spans = []
    for i in ins:
        o = next((x for x in outs if x["in_mark_id"] == i["id"]), None)
        if o and o["at"] > i["at"]:
            spans.append((i["at"], o["at"]))
        elif not o and not i["closed"] and until:
            spans.append((i["at"], max(i["at"], until)))
    spans.sort(key=lambda s: s[0])
    gross = sum(end - start for start, end in spans)
    gaps = sum(max(0, start - before_end) for (_, before_end), (start, _) in zip(spans, spans[1:]))
    marked = 0
    for b in breaks:
        end = b["end_at"] or until or b["start_at"]
        marked += sum(max(0, min(end, e) - max(b["start_at"], s)) for s, e in spans)
    off = marked
    if sh["break_mode"] == "fixed" and not half_day and gross > tm["shift_sec"] / 2:
        off += max(0, sh["break_min"] * 60 - marked - gaps)
    marked_min = clock.half_up(marked / 60)
    too_long = sh["break_mode"] != "none" and sh["break_min"] and marked_min > sh["break_min"]
    return {"worked": max(0, gross - off), "break_sec": min(off, gross), "marked_sec": marked, "long_break_min": marked_min if too_long else 0}


def overtime_of(company: dict, worked: float, shift_sec: float) -> float:
    """Worked (net of breaks) beyond the shift's hours; nothing when under the company's minimum minutes.
    Overtime switched off for the company: none at all, so no page, file or salary shows or pays it."""
    if company["overtime_on"] == 0:
        return 0
    extra = worked - shift_sec
    return extra if extra > 0 and extra >= (company["overtime_min_min"] or 0) * 60 else 0


def _grouped(rows: list[dict], *columns: str) -> dict:
    key, out = itemgetter(*columns), defaultdict(list)
    for r in rows:
        out[key(r)].append(r)
    return out


def build_days(company: dict, from_day: str, to_day: str, branch_id: int | None = None, staff_id: int | None = None) -> list[dict]:
    """One row per person per day they worked here. staff_id: just that one person (their own WhatsApp menu).
    The shift and the weekly off of each day come from shifts.planner (the weekly roster wins over the usual plan).
    Everything is read once, for everyone, and looked up below by person and day: never a query inside the loop."""
    t = clock.now()
    today = clock.ist(t)["day"]
    cid = company["id"]
    plan_of = shifts.planner(company, from_day, to_day)
    staff = [s for s in db.staff_between(cid, from_day, to_day, branch_id) if not staff_id or s["id"] == staff_id]
    marks = _grouped([m for m in db.marks_between(cid, from_day, to_day, branch_id, staff_id) if m["review"] != "rejected"],
                     "staff_id", "shift_day")
    breaks = _grouped(db.breaks_between(cid, from_day, to_day, staff_id), "staff_id", "shift_day")
    holidays = {h["day"]: h["name"] for h in db.holidays(cid)}
    leaves = _grouped(db.approved_leaves_between(cid, from_day, to_day), "staff_id")  # by id, as db.leave_on picks
    earlier = _grouped(db.staff_periods(cid), "staff_id")
    permissions = _grouped(db.approved_permissions_between(cid, from_day, to_day), "staff_id", "day")
    rows = []
    for day in days_between(from_day, min(to_day, today)):
        for s in staff:
            if not (_in_period(s, day) or any(_in_period(p, day) for p in earlier.get(s["id"], []))):
                continue
            own = (s["id"], day)
            leave = next((lv for lv in leaves.get(s["id"], []) if lv["from_day"] <= day <= lv["to_day"]), None)
            rows.append(_row(company, s, day, t, today, plan_of(s, day), marks.get(own, []), breaks.get(own, []),
                             holidays.get(day), leave, permissions.get(own, [])))
    return rows


def _row(company: dict, s: dict, day: str, t: int, today: str, plan: dict, marks: list[dict], breaks: list[dict],
         holiday: str | None, leave: dict | None, permissions: list[dict]) -> dict:
    sh, off = plan["sh"], plan["off"]
    ins = sorted((m for m in marks if m["kind"] == "in"), key=lambda m: m["at"])
    outs = sorted((m for m in marks if m["kind"] == "out"), key=lambda m: m["at"])
    first, last_out = ins[0] if ins else None, outs[-1] if outs else None
    is_open = any(not i["closed"] for i in ins)
    tm = shifts.times(sh, day, leave=leave, first_in=first and first["at"], permissions=requests.permission_spans(sh, day, permissions))
    wt = worked_time(sh, tm, ins, outs, breaks, half_day=bool(leave and leave["half_day"]))
    worked = wt["worked"]
    expected = holiday is None and not off and not (leave and not leave["half_day"])

    # came on a holiday / weekly off / full-day leave = "Off-day work", decided here from the day's plan (not from the
    # stored mark: a check-in from outside the office is stored "Outside office"). A mark stored "Off-day work" stays so.
    # Otherwise late is counted from the time, even if the mark was also "Outside office".
    if first:
        came_off_day = not expected or first["status"] == "Off-day work"
        status = "Off-day work" if came_off_day else "Late" if shifts.is_late(tm, first["at"]) else "Present"
    elif holiday is not None:
        status = f"Holiday ({holiday})"
    elif off:
        status = "Weekly off"
    elif leave:
        status = f"Leave ({leave['type']}{', ' + half_name(leave) if leave['half_day'] else ''})"
    else:
        status = "Not yet" if t < tm["due_by"] else "Absent"

    return {
        "day": day, "staff": s, "shift": sh, "status": status,
        "first_in": first and first["at"], "last_out": last_out and last_out["at"],
        "worked_sec": worked, "break_sec": wt["break_sec"],
        "long_break_min": wt["long_break_min"],  # a marked break longer than allowed: "Long break: 75 min" (review / summary)
        "overtime_sec": overtime_of(company, worked, tm["shift_sec"]),
        "rostered": plan["rostered"], "need_sec": tm["need_sec"],
        "late_min": shifts.late_minutes(tm, first["at"]) if first else 0,
        # flexible shift: fewer hours than needed (all pairs added up), once the day's work is over
        "short_hours": bool(sh["flexible"] and first and status != "Off-day work" and not is_open and (day < today or last_out)
                            and worked < tm["need_sec"]),
        "forgot_out": any(i["forgot_out"] for i in ins),
        "still_in": is_open and t < tm["end_at"],
        "review": any(m["review"] == "needs_review" for m in marks),
        "unclear": any(m["review"] == "needs_review" and "Location not clear" in m["flags"] for m in ins),
        "shift_start_at": tm["start_at"], "due_by": tm["due_by"], "shift_sec": tm["shift_sec"],
        "expected": expected,
        "holiday": holiday is not None, "weekly_off": off, "leave": leave,  # why the day is off (salary needs these)
        "permissions": permissions,
    }


# The Today groups "In · Late · On leave · Absent · Flags": the employer's WhatsApp Today button, the panel's Today
# counters and (in its own words) the 10:30 summary. One definition, so the numbers always agree.
GROUPS = {
    "in": {"title": "In", "test": lambda r: r["first_in"]},
    "late": {"title": "Late", "test": lambda r: r["status"] == "Late"},
    "leave": {"title": "On leave", "test": lambda r: r["status"].startswith("Leave")},
    "absent": {"title": "Absent", "test": lambda r: r["status"] == "Absent"},
    "flags": {"title": "Flags", "test": lambda r: r["review"] or r["long_break_min"] > 0},  # waiting for review, or a break longer than allowed
    "notyet": {"title": "Not in yet", "test": lambda r: r["status"] == "Not yet"},
    "off": {"title": "Off today", "test": lambda r: r["status"] == "Weekly off" or r["status"].startswith("Holiday")},
}


def group_counts(rows: list[dict]) -> dict:
    return {key: sum(1 for r in rows if g["test"](r)) for key, g in GROUPS.items()}


def totals(rows: list[dict]) -> dict:
    """Per-person totals over a range of build_days rows (monthly file, Reports). → {staff id: totals}"""
    by = {}
    for r in rows:
        a = by.setdefault(r["staff"]["id"], {"s": r["staff"], **dict.fromkeys(
            ("work", "present", "late", "absent", "leave", "off", "hol", "off_work", "hrs", "ot", "long_breaks", "forgot", "review", "short"), 0)})
        # a half-day leave on a working day counts 0.5 leave whether or not they came for the other half; then present is
        # 0.5 (the same split as the salary sheet). A leave on a holiday / weekly off counts nothing.
        lv = r["leave"] if not r["holiday"] and not r["weekly_off"] else None
        half = bool(lv and lv["half_day"])
        if r["first_in"]:
            a["present"] += 0.5 if half else 1
        if lv:
            a["leave"] += 0.5 if half else 0 if r["first_in"] else 1
        a["work"] += r["expected"]
        a["late"] += r["status"] == "Late"
        a["absent"] += r["status"] == "Absent"
        a["off"] += r["status"] == "Weekly off"
        a["hol"] += r["status"].startswith("Holiday")
        a["off_work"] += r["status"] == "Off-day work"
        a["forgot"] += r["forgot_out"]
        a["review"] += r["review"]
        a["short"] += r["short_hours"]
        a["hrs"] += r["worked_sec"]
        a["ot"] += r["overtime_sec"]
        a["long_breaks"] += r["long_break_min"] > 0
    return by
