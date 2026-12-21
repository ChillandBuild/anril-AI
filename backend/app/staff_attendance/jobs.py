"""Runs every minute (app/queue/tasks.py, one copy at a time): check-out reminders and "Forgot check-out", the two daily
summaries and the Monday alert, reminders to approvers, surprise checks, selfies to Google Drive, and the daily clean-up.
A paused company gets nothing sent and nothing recorded; its data waits."""
import logging
import re
from collections import Counter
from contextlib import contextmanager

from app.staff_attendance import (
    audit, clock, db, i18n, leave, links, notify, officenet, pg, requests, selfies, shifts, surprise, templates, wa, welcome,
)
from app.staff_attendance.clock import add_days, ist, long_day, nice, unix_at, weekday_of
from app.staff_attendance.days import GROUPS, build_days, worked_time

logger = logging.getLogger(__name__)

DAY = 86400
CHAT_IDLE = 15 * 60  # as in flows.py and employer.py
SUMMARY_MAX = 1024   # characters of a template's body, filled in (Meta)


_failed: list[str] = []  # of this run


@contextmanager
def _alone(name: str, company: dict | None = None):
    """One job's, or one company's, error does not stop the others."""
    try:
        yield
    except Exception:
        logger.exception("attendance %s job failed (company %s)", name, company and company["id"])
        _failed.append(name)


def paused(company: dict | None) -> bool:
    return not company or company["status"] == "suspended"


def names(found: list[str], most: int = 8) -> str:
    """Never gets too long: "Ravi, Divya +3 more" """
    if not found:
        return "none"
    return ", ".join(found[:most]) + (f" +{len(found) - most} more" if len(found) > most else "")


# ---------- check-outs ----------

def _work_ends_at(company: dict, staff: dict, m: dict) -> int:
    """When an open check-in's work should be over: the shift's end (second half off: the split time). Flexible shift: when
    THEIR hours are done = this check-in + the hours still needed after the day's earlier in-out pairs + this check-in's breaks."""
    sh = shifts.plan(company, staff, m["shift_day"])["sh"]
    tm = shifts.times(sh, m["shift_day"], leave=db.leave_on(company["id"], staff["id"], m["shift_day"]), first_in=m["at"])
    if not sh["flexible"]:
        return tm["early_before"]
    day = [x for x in db.marks_of_day(company["id"], staff["id"], m["shift_day"]) if x["review"] != "rejected" and x["id"] != m["id"]]
    breaks = db.breaks_between(company["id"], m["shift_day"], m["shift_day"], staff["id"])
    done = worked_time(sh, tm, [x for x in day if x["kind"] == "in"], [x for x in day if x["kind"] == "out"], breaks)["worked"]
    on_break = sum((b["start_at"] if b["end_at"] is None else b["end_at"]) - b["start_at"] for b in breaks if b["start_at"] >= m["at"])
    return m["at"] + max(0, tm["need_sec"] - done) + on_break


def _in_window(staff: dict, t: int) -> bool:
    """Inside the person's 24-hour WhatsApp window (23 h to be safe): free text may go to them."""
    return bool(staff["last_msg_at"]) and t - staff["last_msg_at"] < 23 * 3600


def check_outs(t: int) -> None:
    by_company: dict[int, list[dict]] = {}
    for m in db.open_check_ins_all():
        by_company.setdefault(m["company_id"], []).append(m)
    for cid, marks in by_company.items():
        company = db.company_by_id(cid)
        if paused(company):
            continue
        people = {s["id"]: s for s in db.staff_list(cid)}
        with db.crew({m["staff_id"] for m in marks}):
            for m in marks:
                _check_out(company, people[m["staff_id"]], m, t)


def _check_out(company: dict, staff: dict, m: dict, t: int) -> None:
    end_at = _work_ends_at(company, staff, m)
    # 1) a reminder to the person. There is no template for it, so outside their 24-hour window it is not sent (Meta would
    # accept the call, then fail the message). Not claimed either: if they write to us later, it can still go.
    if not m["reminded"] and t > end_at + company["remind_out_min"] * 60 and _in_window(staff, t) and db.claim_out_reminder(company["id"], m["id"]):
        tr = i18n.of(staff)
        flexible = shifts.plan(company, staff, m["shift_day"])["sh"]["flexible"]
        wa.send(company, m["phone"], wa.buttons(tr("remind.out", name=m["staff_name"], flexible=flexible, time=nice(end_at)),
                                                [{"id": "out", "title": tr("btn.out")}]))
    # 2) still nothing: mark "Forgot check-out" and send it to review
    if not m["forgot_out"] and t > end_at + company["forgot_out_min"] * 60:
        db.update_mark(company["id"], m["id"], {
            "forgot_out": 1, "review": "needs_review", "flags": " · ".join(filter(None, [m["flags"], "Forgot check-out"]))})
        audit.log(company["id"], "System", "Forgot check-out marked", f"{m['staff_name']} · {m['shift_day']} in {nice(m['at'])}",
                  m["review"], "needs_review")


# ---------- the daily summary: "In: 42 · Late: 3 · On leave: 2 · Absent: 1 · Flags: 1" ----------
# The same groups as the employer's Today button. Absent = due by now and not in.

def _is_leave(r: dict) -> bool:
    return r["status"].startswith("Leave")


def _is_off(r: dict) -> bool:
    return r["status"] == "Weekly off" or r["status"].startswith("Holiday")


def _flags(rows: list[dict]) -> str:
    """Marks waiting for review and long breaks. "Location not clear" check-ins are inside it: no alert was sent for them."""
    unclear = sum(bool(r["unclear"]) for r in rows)
    return f"Flags: {sum(bool(GROUPS['flags']['test'](r)) for r in rows)}" + (f" (Location not clear: {unclear})" if unclear else "")


def _counted(label: str, found: list[str]) -> str:
    return f"{label}: {len(found)}" + (f" ({names(found)})" if found else "")


def _who(rows: list[dict], status: str) -> list[str]:
    return [r["staff"]["name"] for r in rows if r["status"] == status]


def morning_text(company: dict, rows: list[dict]) -> str:
    late = [f"{r['staff']['name']} {nice(r['first_in'])}" for r in rows if r["status"] == "Late"]
    later, off = len(_who(rows, "Not yet")), sum(map(_is_off, rows))  # later shift / flexible window not over yet
    return " · ".join(filter(None, [
        f"In: {sum(bool(r['first_in']) for r in rows)}", _counted("Late", late), f"On leave: {sum(map(_is_leave, rows))}",
        _counted("Absent", _who(rows, "Absent")), _flags(rows),
        later and f"Not in yet (later shift): {later}", off and f"Off today: {off}"]))


def evening_text(company: dict, rows: list[dict]) -> str:
    came = [r for r in rows if r["first_in"]]
    forgot = [r["staff"]["name"] for r in rows if r["forgot_out"] or (r["first_in"] and not r["last_out"] and not r["still_in"])]
    still_in = sum(bool(r["still_in"]) for r in rows)
    short = [r["staff"]["name"] for r in rows if r["short_hours"]]
    long_break = [f"{r['staff']['name']} {r['long_break_min']} min" for r in rows if r["long_break_min"]]
    return " · ".join(filter(None, [
        f"In: {len(came)}", f"Late: {len(_who(rows, 'Late'))}", f"On leave: {sum(map(_is_leave, rows))}",
        _counted("Absent", _who(rows, "Absent")), _flags(rows),
        f"Checked out: {sum(bool(r['last_out']) for r in came)} of {len(came)}",
        still_in and f"Still on shift: {still_in}", f"Did not check out: {names(forgot)}",
        short and f"Short hours: {names(short)}", long_break and f"Long break: {names(long_break)}"]))


# ---------- the Monday alert: patterns, not just days ----------

_KINDS = [  # one flag text -> a short kind. The order matters: "Location not clear: 111 m from HQ" also has "from"
    ("Location not clear", "location not clear"), ("Not on office WiFi", "not on office WiFi"), ("Same GPS point", "same GPS point"),
    ("Office QR not scanned", "no office QR"), ("Forgot check-out|Checked out after the deadline", "forgot check-out"),
    ("No location|Weak location", "no / weak location"), (" from ", "outside office"),
]


def flag_kind(flag: str) -> str:
    return next((kind for pattern, kind in _KINDS if re.search(pattern, flag)), "other")


def _top(counts: Counter, called: dict, least: int, why: dict | None = None, most: int = 5) -> str:
    found = sorted(((n, called[sid], sid) for sid, n in counts.items() if n >= least), key=lambda x: (-x[0], x[1].casefold(), x[1]))
    text = ", ".join(f"{name} {n}" + (f" ({why[sid]})" if why else "") for n, name, sid in found[:most])
    return text + (f" +{len(found) - most} more" if len(found) > most else "")


def weekly_text(company: dict, from_day: str, to_day: str, branch_id: int | None = None) -> str | None:
    """Patterns of one finished week, only from the company's first day in use: the week before it started is not "everyone
    absent". None = nothing to look at. branch_id: one office only (a branch manager's own alert)."""
    cid, first = company["id"], db.first_mark_day(company["id"])
    if not first or first > to_day:
        return None
    from_day = max(from_day, first)
    rows = build_days(company, from_day, to_day, branch_id)
    if not rows:
        return None
    called = {r["staff"]["id"]: r["staff"]["name"] for r in rows}
    late = Counter(r["staff"]["id"] for r in rows if r["status"] == "Late")
    absent = Counter(r["staff"]["id"] for r in rows if r["status"] == "Absent")
    short = Counter(r["staff"]["id"] for r in rows if r["short_hours"])
    # flagged DAYS per person (a refused check-in counts too); the kind seen most often is shown
    days: dict[tuple, dict] = {}
    for m in db.marks_between(cid, from_day, to_day, branch_id):
        if m["flags"]:
            called.setdefault(m["staff_id"], m["staff_name"])
            days.setdefault((m["staff_id"], m["shift_day"]), {}).update(dict.fromkeys(map(flag_kind, m["flags"].split(" · "))))
    flagged, kinds = Counter(sid for sid, _ in days), {}
    for (sid, _), found in days.items():
        kinds.setdefault(sid, Counter()).update(found.keys())
    why = {sid: c.most_common(1)[0][0] for sid, c in kinds.items()}
    missed: Counter = Counter()
    for c in db.surprises_between(cid, from_day, to_day, branch_id):
        if c["status"] in ("missed", "failed"):
            called.setdefault(c["staff_id"], c["staff_name"])
            missed[c["staff_id"]] += 1
    n = {k: company[f"weekly_{k}_n"] for k in ("late", "absent", "flag", "missed", "short")}
    parts = [
        (f"Late {n['late']}+ times", _top(late, called, n["late"])),
        (f"Absent {n['absent']}+ days", _top(absent, called, n["absent"])),
        (f"Flagged on {n['flag']}+ days", _top(flagged, called, n["flag"], why)),
        (f"Surprise checks missed or failed {n['missed']}+", _top(missed, called, n["missed"])),
        (f"Short hours {n['short']}+ days", _top(short, called, n["short"])),
    ]
    if not any(text for _, text in parts):
        return f"No patterns: nobody {', '.join(k.lower() for k, _ in parts)}."
    return " · ".join(f"{k}: {text}" for k, text in parts if text)


# ---------- who gets them, and when ----------

def _weekly_to(company: dict, to: list[str]) -> list[str]:
    """The summary numbers (owner) and HR logins with a WhatsApp number."""
    hr = [n for u in db.users(company["id"]) if u["active"] and u["role"] == "hr" for n in notify.nums(u["phone"])]
    return list(dict.fromkeys([*to, *hr]))


def _branch_managers(company: dict, already: list[str]) -> list[dict]:
    """{phone, office} of those with a WhatsApp number. Someone who gets the whole company's message is not sent a second one."""
    offices = {b["id"]: b for b in db.branches(company["id"])}
    return [{"phone": n, "office": offices[u["branch_id"]]} for u in db.users(company["id"])
            if u["active"] and u["role"] == "branch_manager" and u["branch_id"] in offices for n in notify.nums(u["phone"]) if n not in already]


def _short_day(day: str) -> str:
    return long_day(day)[:-5]  # "15 Jan"


def _slot_day(t: int, hhmm: str) -> str | None:
    """The day whose slot was at most 2 hours before t: today's, or YESTERDAY's when that crosses midnight (an evening slot
    at 23:00 missed until 00:30 still goes, once, for the 23:00 day). None = not in any slot's time."""
    today = ist(t)["day"]
    return next((d for d in (today, add_days(today, -1)) if 0 <= t - unix_at(d, hhmm) <= 2 * 3600), None)


def _one_line(value) -> str:
    return re.sub(r"\s*\n\s*", " · ", str(value))


def summary_params(name: str, label: str, body: str, url: str) -> list[str]:
    """The body (the counts and names) is cut so the whole filled-in template stays under Meta's limit."""
    text = templates.TEMPLATES["attendance_summary"][0]["text"]
    room = SUMMARY_MAX - 1 - len(re.sub(r"\{\{\d+\}\}", "", text)) - sum(len(_one_line(v)) for v in (name, label, url))
    flat = _one_line(body)
    return [name, label, flat if len(flat) <= room else f"{wa.cut(flat, max(0, room - 1))}…", url]


def summaries(t: int) -> None:
    for company in db.companies():
        if not paused(company):
            with _alone("summary", company):
                _daily(company, t)
                _weekly(company, t)


def _daily(company: dict, t: int) -> None:
    cid, to = company["id"], notify.nums(company["summary_to"])
    managers = _branch_managers(company, to) if company["daily_bm_on"] else []
    if not to and not managers:
        return
    for slot, hhmm, text in (("morning", company["summary_morning"], morning_text), ("evening", company["summary_evening"], evening_text)):
        day = _slot_day(t, hhmm)
        if not day or db.summary_sent(cid, day, slot):  # once per day and slot
            continue
        label, url = f"{weekday_of(day)} {_short_day(day)}, {nice(t)}", links.panel(f"?from={day}")
        if to:
            body = text(company, build_days(company, day, day))
            for n in to:
                wa.send(company, n, wa.template("attendance_summary", summary_params(company["name"], label, body, url)))
        for u in managers:
            rows = build_days(company, day, day, u["office"]["id"])
            if rows:  # an office with no staff gets nothing
                name = f"{company['name']} · {u['office']['name']}"
                wa.send(company, u["phone"], wa.template("attendance_summary", summary_params(name, label, text(company, rows), url)))


def _weekly(company: dict, t: int) -> None:
    """Monday, with the morning summary: last week's patterns. The same template, so Meta has nothing new to review."""
    day = _slot_day(t, company["summary_morning"])
    if not day or weekday_of(day) != "Mon" or not company["weekly_on"] or db.summary_sent(company["id"], day, "weekly"):
        return
    first, last = add_days(day, -7), add_days(day, -1)
    label = f"weekly patterns {_short_day(first)} – {_short_day(last)}"
    url = links.panel(f"/reports?from={first}&to={last}")
    everyone = _weekly_to(company, notify.nums(company["summary_to"]))
    body = weekly_text(company, first, last)
    if body:
        for n in everyone:
            wa.send(company, n, wa.template("attendance_summary", summary_params(company["name"], label, body, url)))
    for u in _branch_managers(company, everyone) if company["weekly_bm_on"] else []:
        text = weekly_text(company, first, last, u["office"]["id"])
        if text:
            wa.send(company, u["phone"], wa.template("attendance_summary", summary_params(f"{company['name']} · {u['office']['name']}", label, text, url)))


# ---------- still waiting after a day: remind the approvers once per step ----------

def leave_reminders(t: int) -> None:
    _remind(t, db.pending_leaves_all(), db.mark_leave_reminded, leave.notify_approvers)


def request_reminders(t: int) -> None:
    _remind(t, db.pending_requests_all(), db.mark_request_reminded, requests.notify_approvers)


def _remind(t: int, waiting: list[dict], claim, tell) -> None:
    for r in waiting:
        if r["reminded"] or t - r["requested_at"] < DAY:
            continue
        company = db.company_by_id(r["company_id"])
        if not paused(company) and claim(company["id"], r["id"]):  # a paused one's are reminded once it is resumed
            tell(company, r["id"])


# ---------- once a day ----------

def prune(t: int) -> dict | None:
    """Forgets: links that ended 30 days ago, message ids seen 7 days ago, contacts silent for 90 days, conversations idle past
    their 15 minutes (an uploaded staff file with salaries waits in one), office WiFi addresses not seen for 30 days."""
    if not db.kv_claim("prune_day", ist(t)["day"]):
        return None
    return {**db.prune_old(t - 30 * DAY, t - 90 * DAY), "chats": db.prune_chats(t - CHAT_IDLE), "welcomes": welcome.fail_stuck(t),
            "office_nets": officenet.prune(t)}


def run_jobs(t: int | None = None) -> None:
    if not pg.configured():
        return
    t = clock.now() if t is None else t
    jobs = {
        "leavers": lambda: db.end_leavers(ist(t)["day"]), "check-out": lambda: check_outs(t), "summary": lambda: summaries(t),
        "leave reminder": lambda: leave_reminders(t), "request reminder": lambda: request_reminders(t),
        "surprise check": lambda: surprise.run(t), "selfies to Drive": selfies.move_to_drive, "old selfies": lambda: selfies.delete_old(t),
        "prune": lambda: prune(t), "templates": lambda: templates.daily(t),
    }
    _failed.clear()
    for name, job in jobs.items():
        with _alone(name), db.scope():
            job()
    if _failed:  # the queue shows this run as failed (Anril's own job alerts)
        raise RuntimeError(f"attendance jobs failed: {', '.join(dict.fromkeys(_failed))}")
