"""One person's month as a calendar and the details of one day, as data; the screens draw it. Shared by the panel
(English) and the staff's own dashboard (their language): every text here comes ready in the language of `tr`. Read only.
Status comes from days.py, the one place it is decided; days still to come show what is planned (holiday, weekly off,
approved leave) from the same planner the rest of the app uses.

kind of a day: present, late, absent, offwork, leave, off, holiday, notyet; None = nothing to show.
tone of a line: "good", "warn", "bad", "leave", "holiday" or "" (its colour)."""
from app.staff_attendance import clock, db, i18n, leave, requests, shifts
from app.staff_attendance.clock import hm, nice
from app.staff_attendance.days import build_days

_KIND = {"Present": "present", "Late": "late", "Absent": "absent", "Off-day work": "offwork", "Weekly off": "off", "Not yet": "notyet"}
_TONE = {"present": "good", "late": "warn", "absent": "bad", "leave": "leave", "holiday": "holiday"}
_REVIEW = {"needs_review": "day.review", "rejected": "day.rejected", "approved": "day.approved"}


def kind_of(status: str | None) -> str | None:
    if not status:
        return None
    return "leave" if status.startswith("Leave") else "holiday" if status.startswith("Holiday") else _KIND.get(status)


def next_month(month: str, step: int) -> str:
    n = int(month[:4]) * 12 + int(month[5:7]) - 1 + step
    return f"{n // 12}-{n % 12 + 1:02}"


def month_grid(company: dict, staff: dict, month: str, *, tr, status_title=None) -> dict:
    """→ title, weekdays (Monday first), lead (empty cells before the 1st), cells [{day, n, kind, code, title, flag}],
    legend [{kind, label}], prev / next (month; next None = this is the current one).
    status_title(row): a day's hover text; default = the status in the language of `tr`."""
    first, last = f"{month}-01", f"{month}-{clock.days_in_month(month)}"
    today = clock.today()
    rows = {r["day"]: r for r in build_days(company, first, min(last, today), None, staff["id"])}
    plan_of = shifts.planner(company, max(today, first), last) if last > today else None  # planned, for days still to come
    holidays = {h["day"] for h in db.holidays(company["id"])}
    leaves = db.approved_leaves_of(staff["id"], company["id"], first, last)

    def planned(day):
        if day <= today or day < (staff["joined_on"] or day) or day > (staff["left_on"] or day):
            return None
        on_leave = any(lv["from_day"] <= day <= lv["to_day"] for lv in leaves)
        return "holiday" if day in holidays else "off" if plan_of(staff, day)["off"] else "leave" if on_leave else None

    def cell(n):
        day = f"{month}-{n:02}"
        r = rows.get(day)
        kind = kind_of(r["status"]) if r else planned(day)
        if r:
            title = status_title(r) if status_title else tr("status", status=r["status"], late_min=r["late_min"])
        else:
            title = tr(f"cal.{kind}") if kind else ""
        return {"day": day, "n": n, "kind": kind, "code": tr(f"cal.k.{kind}") if kind else "", "title": title, "flag": bool(r and r["review"])}

    return {
        "title": f"{staff['name']} · {clock.month_name(month)}",
        "weekdays": tr("cal.wd").split(","),
        "lead": (clock.WEEK.index(clock.weekday_of(first)) + 6) % 7,
        "cells": [cell(n) for n in range(1, int(last[8:]) + 1)],
        "legend": [{"kind": k, "label": tr(f"cal.{k}")} for k in ("present", "late", "absent", "leave", "off", "holiday", "flag")],
        "prev": next_month(month, -1), "next": next_month(month, 1) if month < today[:7] else None,
    }


def _line(label: str, value: str = "", tone: str = "") -> dict:
    return {"label": label, "value": value, "tone": tone}


def day_detail(company: dict, staff: dict, day: str, *, tr, lang: str = "en", selfies: bool = False) -> dict:
    """Everything about one person's day. → title, lines [{label, value, tone}], marks, breaks, checks, requests (lines too),
    note. selfies: whether this reader may see them; a mark then says so in `selfie` (the photo is asked by the mark's id)."""
    out = {"title": tr("day.title", day=clock.long_day(day)), "lines": [], "marks": [], "breaks": [], "checks": [], "requests": [], "note": ""}
    if day > clock.today():
        return {**out, "lines": _planned(company, staff, day, tr), "note": tr("day.future")}
    r = next(iter(build_days(company, day, day, None, staff["id"])), None)
    if not r:
        return {**out, "note": tr("day.notHere")}
    cid, sid = company["id"], staff["id"]
    out["lines"] = _what_happened(r, tr)
    out["marks"] = [_mark(m, tr, lang, selfies) for m in db.marks_of_day(cid, sid, day)]
    out["breaks"] = [_line(f"{nice(b['start_at'])} – {nice(b['end_at']) if b['end_at'] else tr('day.running')}",
                           hm(b["end_at"] - b["start_at"]) if b["end_at"] else "") for b in db.breaks_between(cid, day, day, sid)]
    out["checks"] = [
        _line(nice(c["sent_at"] or c["due_at"]), tr(f"sc.{c['status']}") + (f" · {nice(c['answered_at'])}" if c["answered_at"] else ""),
              "bad" if c["status"] in ("missed", "failed") else "")
        for c in db.surprises_between(cid, day, day) if c["staff_id"] == sid and c["status"] != "scheduled"]
    out["requests"] = [_line(f"{lv['type']}, {leave.dates(lv, lang)}", tr(f"rs.{lv['status']}"))
                       for lv in db.leaves(cid, staff_id=sid, from_day=day, to_day=day) if lv["status"] != "cancelled"]
    out["requests"] += [_line(requests.label(x, lang), tr(f"rs.{x['status']}"))
                        for x in db.requests(cid, staff_id=sid, from_day=day, to_day=day) if x["status"] != "cancelled"]
    if not (out["marks"] or out["checks"] or out["requests"] or kind_of(r["status"]) in ("off", "holiday")):
        out["note"] = tr("day.none")
    return out


def _planned(company: dict, staff: dict, day: str, tr) -> list[dict]:
    plan = shifts.plan(company, staff, day)
    holiday, lv = db.holiday(company["id"], day), db.leave_on(company["id"], staff["id"], day)
    lines = [_line(tr("day.shift"), tr("cal.off") if plan["off"] else plan["sh"]["label"])]
    if holiday:
        lines.append(_line(tr("cal.holiday"), holiday["name"]))
    if lv:
        lines.append(_line(tr("day.leave"), f"{lv['type']}{' (½)' if lv['half_day'] else ''}"))
    return lines


def _what_happened(r: dict, tr) -> list[dict]:
    sh = r["shift"]
    lines = [_line(tr("day.status"), tr("status", status=r["status"], late_min=r["late_min"]), _TONE.get(kind_of(r["status"]), "")),
             _line(tr("day.shift"), f"{sh['name']} · {sh['label']}" if sh["name"] else sh["label"])]
    if r["first_in"]:
        lines.append(_line(tr("day.in"), nice(r["first_in"])))
    if r["last_out"]:
        lines.append(_line(tr("day.out"), nice(r["last_out"])))
    elif r["still_in"]:
        lines.append(_line(tr("day.out"), tr("day.running")))
    elif r["forgot_out"]:
        lines.append(_line(tr("day.out"), tr("day.forgot"), "bad"))
    if r["worked_sec"]:
        lines.append(_line(tr("day.worked"), hm(r["worked_sec"])))
    if r["short_hours"]:
        lines.append(_line(tr("day.short", need=clock.hours(r["need_sec"])), "⚠", "warn"))
    if r["break_sec"]:
        too_long = f" · {tr('day.longBreak', min=r['long_break_min'])}" if r["long_break_min"] else ""
        lines.append(_line(tr("day.break"), hm(r["break_sec"]) + too_long))
    if r["overtime_sec"]:
        lines.append(_line(tr("day.ot"), hm(r["overtime_sec"])))
    return lines


def _mark(m: dict, tr, lang: str, selfies: bool) -> dict:
    """One check-in or check-out, with where it was sent from and why it was flagged."""
    located = m["lat"] is not None
    where = [tr("day.dist", d=clock.pretty_distance(m["distance_m"])) if m["distance_m"] is not None else "",
             tr("day.gps", m=m["accuracy_m"]) if m["accuracy_m"] else ""] if located else []
    checks = [tr("day.wifiOk") if m["wifi_ok"] == 1 else tr("day.wifiNo") if m["wifi_ok"] == 0 else "", tr("day.qr") if m["qr_ok"] else ""]
    return {
        "id": m["id"], "kind": m["kind"], "title": f"{tr('mark.in' if m['kind'] == 'in' else 'mark.out')} {nice(m['at'])}",
        "status": i18n.mark_status(lang, m["status"]),
        "review": m["review"], "review_text": tr(_REVIEW[m["review"]]) if m["review"] in _REVIEW else "",
        "map": f"https://maps.google.com/?q={clock.num(m['lat'])},{clock.num(m['lng'])}" if located else None,
        "where": " · ".join(x for x in where if x), "checks": " · ".join(x for x in checks if x),
        "flags": i18n.flags_text(lang, m["flags"]),
        "selfie": bool(selfies and not m["selfie_deleted"] and (m["selfie_file"] or m["drive_file_id"])),
    }
