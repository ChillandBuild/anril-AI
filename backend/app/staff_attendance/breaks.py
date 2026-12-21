"""Break start / Break end from WhatsApp. Only while checked in, only when that day's shift has a break rule (fixed, or
marked by staff). No selfie and no location: a break is a tap, recorded in `breaks`, not a mark.
Break time is taken off worked hours (days.worked_time); a marked break longer than the shift allows shows as "Long break:
75 min" on the Attendance page, the daily file and the evening summary (no instant alert).
A check-out ends a running break (checkin.py). Surprise checks are not sent during a break (surprise.py)."""
from app.staff_attendance import db, i18n, shifts
from app.staff_attendance.clock import half_up, hm, nice


def allowed(company: dict, staff: dict, t: int) -> bool:
    checked_in = db.open_check_in(company["id"], staff["id"], t)
    return bool(checked_in) and shifts.plan(company, staff, checked_in["shift_day"])["sh"]["break_mode"] != "none"


def start(company: dict, staff: dict, t: int) -> dict:
    """→ {"text", "state"}: state is the button set to show next: "brk" (on break), "in" (checked in), "none"."""
    tr, cid = i18n.of(staff), company["id"]
    checked_in = db.open_check_in(cid, staff["id"], t)
    if not checked_in:
        return {"text": tr("brk.notIn"), "state": "none"}
    running = db.open_break(cid, staff["id"], checked_in["id"])
    if running:
        return {"text": tr("brk.already", time=nice(running["start_at"])), "state": "brk"}
    sh = shifts.plan(company, staff, checked_in["shift_day"])["sh"]
    if sh["break_mode"] == "none":
        return {"text": tr("brk.off"), "state": "in"}
    db.add_break(cid, {"staff_id": staff["id"], "shift_day": checked_in["shift_day"], "in_mark_id": checked_in["id"], "start_at": t})
    limit = hm(sh["break_min"] * 60) if sh["break_min"] else None
    return {"text": tr("brk.started", time=nice(t), allowed=limit), "state": "brk"}


def end(company: dict, staff: dict, t: int) -> dict:
    """→ {"text", "state"} like start()."""
    tr, cid = i18n.of(staff), company["id"]
    checked_in = db.open_check_in(cid, staff["id"], t)
    running = checked_in and db.open_break(cid, staff["id"], checked_in["id"])
    if not running:
        return {"text": tr("brk.none"), "state": "in" if checked_in else "none"}
    db.end_break(cid, running["id"], t, "staff")
    day, took = running["shift_day"], t - running["start_at"]
    limit = shifts.plan(company, staff, day)["sh"]["break_min"]
    total = sum((t if b["end_at"] is None else b["end_at"]) - b["start_at"] for b in db.breaks_between(cid, day, day, staff["id"]))
    text = tr("brk.ended", time=nice(t), took=hm(took), total=hm(total), many=total > took + 30, allowed=hm(limit * 60),
              long=bool(limit) and half_up(total / 60) > limit)
    return {"text": text, "state": "in"}
