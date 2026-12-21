"""Requests besides leave (WhatsApp menu, "Leave & requests" page):

    permission  by the hour, e.g. 3:00-4:00 PM (at most companies.permission_max_min): no surprise check in that time; at the
                start of the shift it moves "late", at the end it moves "left early"
    correction  "I forgot to check in / out": a time for a day up to 7 days back; on approval the marks are added or fixed
    other       "Raise a request": free text for the manager

Same approvers and two steps as leave (approval.py). The approver gets the leave_request template (Type = Permission ...)."""
from app.staff_attendance import approval, audit, clock, db, i18n, shifts, wa
from app.staff_attendance.clock import add_days, half_up, is_day, unix_at
from app.staff_attendance.leave import pretty, tell_staff

KIND_NAME = {"permission": "Permission", "correction": "Correction", "other": "Request"}
SWITCH = {"permission": "permission_on", "correction": "correction_on", "other": "other_requests_on"}  # Features ON / OFF


# ---------- as text ----------

def _to_min(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def ampm(hhmm: str) -> str:
    h, m = hhmm.split(":")
    return f"{int(h) % 12 or 12}:{m} {'AM' if int(h) < 12 else 'PM'}"


def mins(n: int) -> str:
    h, m = divmod(n, 60)
    return f"{h} h{f' {m} min' if m else ''}" if h else f"{m} min"


def when(r: dict) -> str:
    """ "20 Nov · 3:00 PM–4:00 PM (1 h)" · "19 Nov · in 9:02 AM, out 6:30 PM" · "20 Nov" """
    if r["kind"] == "permission":
        length = (_to_min(r["to_time"]) - _to_min(r["from_time"])) % 1440  # a night-shift permission 23:30-00:30 = 60
        return f"{pretty(r['day'])} · {ampm(r['from_time'])}–{ampm(r['to_time'])} ({mins(length)})"
    if r["kind"] == "correction":
        times = [f"{word} {ampm(t)}" for word, t in (("in", r["from_time"]), ("out", r["to_time"])) if t]
        return f"{pretty(r['day'])} · {', '.join(times)}"
    return pretty(r["day"])


def label(r: dict, lang: str = "en") -> str:
    """lang: the staff member's language for the kind's name; approvers and the change log get English."""
    return f"{i18n.t(lang, 'kind', kind=r['kind'])}, {when(r)}"


def _month_count(company: dict, r: dict) -> str:
    """The approver's "Balance" line: how many of this kind were approved this month."""
    if r["kind"] == "other":
        return "-"
    month = r["day"][:7]
    n = len(db.requests(company["id"], staff_id=r["staff_id"], kind=r["kind"], status="approved",
                        from_day=f"{month}-01", to_day=f"{month}-31"))
    return f"{n} {r['kind']}{'' if n == 1 else 's'} approved this month"


# ---------- clock times on a shift day ----------

def _shift_on(company: dict, staff: dict, day: str) -> dict:
    return shifts.plan(company, staff, day)["sh"]  # the weekly roster's if set


def _is_night(sh: dict) -> bool:
    return not sh["flexible"] and sh["end"] <= sh["start"]


def _clock_on(sh: dict, day: str, hhmm: str) -> int:
    """A clock time on a shift day as unix (night shift: a time before the start is the next date). The one conversion for
    permissions, the correction's "not in the future" check and apply_correction."""
    return unix_at(day, hhmm) + (clock.DAY if _is_night(sh) and hhmm < sh["start"] else 0)


def clock_at(company: dict, staff: dict, day: str, hhmm: str) -> int:
    return _clock_on(_shift_on(company, staff, day), day, hhmm)


def permission_spans(sh: dict, day: str, permissions: list[dict]) -> list[dict]:
    """Permission rows already read (days.py) as {from, to} for shifts.times(), with that day's shift."""
    return [{"from": _clock_on(sh, day, p["from_time"]), "to": _clock_on(sh, day, p["to_time"])} for p in permissions]


def permission_times(company: dict, staff: dict, day: str) -> list[dict]:
    """The approved permissions of a day as {from, to}, for shifts.times()."""
    found = db.permissions_on(company["id"], staff["id"], day)
    return permission_spans(_shift_on(company, staff, day), day, found) if found else []


def permission_span(company: dict, staff: dict, day: str, start: str, end: str) -> int:
    """Minutes of a permission on that shift day; 0 or less = "to" is not after "from" (on a night shift 23:30-00:30 is fine)."""
    sh = _shift_on(company, staff, day)
    return (_clock_on(sh, day, end) - _clock_on(sh, day, start)) // 60


# ---------- asking ----------

def notify_approvers(company: dict, request_id: int) -> list[str]:
    r = db.request_by_id(company["id"], request_id)
    staff = db.staff_by_id(company["id"], r["staff_id"])
    to = approval.approvers_for(company, staff, r["level"])
    first_ok = f" (approved by {r['first_by']}, needs your final OK)" if r["level"] == 2 and r["first_by"] else ""
    message = wa.template("leave_request", [
        staff["name"], KIND_NAME[r["kind"]] + first_ok, when(r), r["reason"] or "-", _month_count(company, r),
    ], "en", [f"rq:a:{r['id']}", f"rq:r:{r['id']}"])
    for n in to:
        wa.send(company, n, message)
    return to


def _why_not(company: dict, staff: dict, kind: str, day: str, start: str | None, end: str | None, reason: str) -> tuple[str, dict] | None:
    """What is wrong with a request, as a text key and its values. None = it is fine."""
    if kind == "other":
        return None if reason else ("rq.other.empty", {})
    now, today = clock.now(), clock.today()

    if kind == "permission":
        # "today" = the shift day now (a night shift at 01:00 is still yesterday's), so the shift running now can be asked for
        shift_today = shifts.day_at(company, staff, now)
        if day < shift_today or day > add_days(shift_today, 30):
            return "rq.perm.range", {}
        length = permission_span(company, staff, day, start, end) if start and end else 0
        if length <= 0:
            return "rq.perm.fromTo", {}
        longest = company["permission_max_min"] or 120
        if length > longest:
            return "rq.perm.max", {"max": mins(longest)}
        same_day = [p for p in db.requests(company["id"], staff_id=staff["id"], kind="permission", from_day=day, to_day=day)
                    if p["status"] in ("pending", "approved")]
        new, *old = permission_spans(_shift_on(company, staff, day), day, [{"from_time": start, "to_time": end}, *same_day])
        return ("rq.perm.dup", {}) if any(p["from"] < new["to"] and p["to"] > new["from"] for p in old) else None

    if day > today or day < add_days(today, -7):
        return "rq.fix.range", {}
    if not start and not end:
        return "rq.fix.none", {}
    sh = _shift_on(company, staff, day)
    if start and end and end <= start and not _is_night(sh):
        return "rq.fix.order", {}
    if not reason:
        return "rq.fix.why", {}
    if any(t and _clock_on(sh, day, t) > now for t in (start, end)):  # the time as apply_correction saves it
        return "rq.fix.future", {}
    if not start and not any(m["kind"] == "in" and m["review"] != "rejected" for m in db.marks_of_day(company["id"], staff["id"], day)):
        return "rq.fix.noIn", {"day": pretty(day)}
    if db.requests(company["id"], staff_id=staff["id"], kind="correction", status="pending", from_day=day, to_day=day):
        return "rq.fix.dup", {"day": pretty(day)}
    return None


def create(company: dict, staff: dict, f: dict, use_link=lambda: True) -> dict:
    """f: {kind, day, from_time, to_time, reason}. use_link: uses up the one-time link; called only when all is right."""
    tr = i18n.of(staff)

    def no(key: str, **values) -> dict:
        return {"ok": False, "message": tr(key, **values)}

    kind = f.get("kind")
    if kind not in KIND_NAME:
        return no("rq.unknown")
    if company[SWITCH[kind]] == 0:  # also ends a conversation started before (what is already waiting stays decidable)
        return no("feat.off")
    day = f.get("day") or clock.today()
    if not is_day(day):
        return no("rq.date")
    reason = str(f.get("reason") or "").strip()[:300]
    start, end = (str(f.get(k) or "").strip() or None for k in ("from_time", "to_time"))
    if any(t and not shifts.HHMM.match(t) for t in (start, end)):
        return no("rq.times")
    if wrong := _why_not(company, staff, kind, day, start, end, reason):
        return no(wrong[0], **wrong[1])
    if not use_link():
        return no("link.used")
    if kind == "other":
        start = end = None
    request_id = db.add_request(company["id"], {"staff_id": staff["id"], "kind": kind, "day": day, "from_time": start, "to_time": end,
                                                "reason": reason, "requested_at": clock.now()})
    r = db.request_by_id(company["id"], request_id)
    audit.log(company["id"], staff["name"], f"{KIND_NAME[kind]} asked", f"{staff['name']} · {when(r)}", "", "pending")
    sent = notify_approvers(company, request_id)
    message = tr("rq.sent", kind=kind, kind_name=tr("kind", kind=kind), sent=bool(sent), when=when(r))
    wa.send(company, staff["phone"], wa.text(message))
    return {"ok": True, "message": message, "id": request_id}


# ---------- what an approval does ----------

def _off_day(company: dict, staff: dict, day: str) -> bool:
    """A holiday, weekly off (rule or roster) or full-day leave: a check-in added that day is "Off-day work" (extra pay /
    comp-off), like checkin.py."""
    lv = db.leave_on(company["id"], staff["id"], day)
    return bool(db.holiday(company["id"], day) or shifts.plan(company, staff, day)["off"] or (lv and not lv["half_day"]))


def _joined(flags: str, note: str) -> str:
    return f"{flags} · {note}" if flags else note


def apply_correction(company: dict, staff: dict, r: dict, by_name: str) -> str | None:
    """Put the approved times into the day's marks. → None, or why it can't be done"""
    cid, sh = company["id"], _shift_on(company, staff, r["day"])
    target, note = f"{staff['name']} · {r['day']}", f"Correction approved by {by_name}"
    marks = [m for m in db.marks_of_day(cid, staff["id"], r["day"]) if m["review"] != "rejected"]
    ins = [m for m in marks if m["kind"] == "in"]
    outs = {m["in_mark_id"]: m for m in reversed(marks) if m["kind"] == "out"}  # the first check-out of each check-in

    def fix_time(mark: dict, hhmm: str, what: str) -> None:
        at = _clock_on(sh, r["day"], hhmm)
        audit.log(cid, by_name, what, target, str(mark["at"]), str(at))
        db.update_mark(cid, mark["id"], {"at": at, "flags": _joined(mark["flags"], note), "review": "ok"})

    def add(kind: str, hhmm: str, status: str, **more) -> int:
        return db.add_mark(cid, {"staff_id": staff["id"], "kind": kind, "shift_day": r["day"], "at": _clock_on(sh, r["day"], hhmm),
                                 "status": status, "flags": note, "review": "ok", **more})

    in_id = None
    if r["from_time"]:
        if ins:
            in_id = ins[0]["id"]
            fix_time(ins[0], r["from_time"], "Check-in time corrected")
        else:
            in_id = add("in", r["from_time"], "Off-day work" if _off_day(company, staff, r["day"]) else "Present")
            if not r["to_time"] and r["day"] < clock.today():
                db.update_mark(cid, in_id, {"closed": 1})  # a past day: not "still checked in"
            audit.log(cid, by_name, "Check-in added (correction)", target, "none", r["from_time"])
    if r["to_time"]:
        check_in = db.mark(cid, in_id) if in_id else next((m for m in ins if m["id"] not in outs), ins[-1] if ins else None)
        if not check_in:
            return "There is no check-in that day to add the check-out to. Ask for both times."
        if out := outs.get(check_in["id"]):
            fix_time(out, r["to_time"], "Check-out time corrected")
        else:
            add("out", r["to_time"], "Present", in_mark_id=check_in["id"])
            only_forgot = check_in["review"] == "needs_review" and "Forgot check-out" in check_in["flags"]
            db.update_mark(cid, check_in["id"], {"closed": 1, "forgot_out": 0, "review": "ok" if only_forgot else check_in["review"]})
            audit.log(cid, by_name, "Check-out added (correction)", target, "none", r["to_time"])
    return None


def _apply_permission(company: dict, staff: dict, r: dict, by_name: str) -> None:
    """A permission that reaches the end of the shift: a check-out already marked "Left early" in it is not early.
    (Late needs nothing: days.py works out the day's status from the times, with permissions.)"""
    cid, day, sh = company["id"], r["day"], _shift_on(company, staff, r["day"])
    tm = shifts.times(sh, day, leave=db.leave_on(cid, staff["id"], day), permissions=permission_times(company, staff, day))
    note = f"Permission {ampm(r['from_time'])}–{ampm(r['to_time'])} approved by {by_name}"
    for m in db.marks_of_day(cid, staff["id"], day):
        if m["kind"] != "out" or m["status"] != "Left early":
            continue
        if tm["early_before"] is not None and half_up((tm["early_before"] - m["at"]) / 60) > sh["grace"]:
            continue  # still early, even with the permission
        db.update_mark(cid, m["id"], {"status": "Field" if staff["field_staff"] else "Present", "flags": _joined(m["flags"], note)})
        audit.log(cid, by_name, "Left early cleared (permission)", f"{staff['name']} · {day}", "Left early", "Present")


# ---------- deciding ----------

class _Refused(Exception):
    """Leaves the transaction and undoes it."""


def _outcome(r: dict, approve: bool, by_name: str, lang: str) -> str:
    """What the staff member is told when it is decided."""
    if not approve:
        return i18n.t(lang, "rq.no", label=label(r, lang), by=by_name)
    what = {"permission": i18n.t(lang, "rq.yes.perm"), "correction": i18n.t(lang, "rq.yes.fix", day=pretty(r["day"]))}.get(r["kind"], "")
    return i18n.t(lang, "rq.yes", label=label(r, lang), by=by_name, what=what)


def decide(company: dict, request_id: int, approve: bool, by_name: str, by_phone: str | None = None, role: str | None = None,
           user: dict | None = None) -> dict:
    """by_phone: decided on WhatsApp. role + user: a login (page, employer menu). Nobody decides their own."""
    def no(message: str) -> dict:
        return {"ok": False, "message": message}

    r = db.request_by_id(company["id"], request_id)
    if not r:
        return no("This request was not found.")
    if r["status"] != "pending":
        return no(f"This request was already {r['status']}{' by ' + r['decided_by'] if r['decided_by'] else ''}.")
    staff = db.staff_by_id(company["id"], r["staff_id"])
    if approval.is_self(company, staff, phone=by_phone, user=user):
        return no("You can't approve or reject your own request. Someone else decides it.")
    how = approval.mode(company, staff, r, phone=by_phone, role=role, user=user) if by_phone or role else "final"
    if not how:
        return no("You already gave the first OK; this now needs the next approver." if r["level"] == 2
                  else "You are not the approver for this request.")
    kind, target, lang = KIND_NAME[r["kind"]], f"{staff['name']} · {when(r)}", i18n.lang_of(staff)

    if approve and how == "first":
        if not db.escalate_request(company["id"], r["id"], by_name):
            return no("This request was already decided.")
        audit.log(company["id"], by_name, f"{kind} approved (first step)", target, "pending", "waiting for the second approver")
        notify_approvers(company, r["id"])
        tell_staff(company, staff, i18n.t(lang, "rq.first", by=by_name, label=label(r, lang)))
        return {"ok": True, "message": f"👍 First OK given: {staff['name']}, {label(r)}. Sent on for the final OK."}

    # One transaction: claim the decision first (only a still-pending request), then change the marks. A correction that can't
    # be applied undoes the claim, so the request stays waiting; a second server / tap can never apply it twice.
    status = "approved" if approve else "rejected"
    try:
        with db.tx(company["id"]):
            if not db.decide_request(company["id"], r["id"], status, by_name, clock.now()):
                raise _Refused("This request was already decided.")
            if approve and r["kind"] == "correction" and (problem := apply_correction(company, staff, r, by_name)):
                raise _Refused(problem)
            if approve and r["kind"] == "permission":
                _apply_permission(company, staff, r, by_name)
            audit.log(company["id"], by_name, f"{kind} {status}", target, "pending", status)
    except _Refused as e:
        return no(str(e))
    tell_staff(company, staff, _outcome(r, approve, by_name, lang))
    return {"ok": True, "message": f"{'✅ Approved' if approve else '❌ Rejected'}: {staff['name']}, {label(r)}."}


def cancel(company: dict, staff: dict, request_id: int) -> str:
    """The person takes back their own waiting request. → what to tell them"""
    tr, lang = i18n.of(staff), i18n.lang_of(staff)
    r = db.request_by_id(company["id"], request_id)
    if not r or r["staff_id"] != staff["id"]:
        return tr("rq.notFound")
    if not db.decide_request(company["id"], r["id"], "cancelled", staff["name"], clock.now()):
        return tr("rq.cantCancel", status=i18n.status_word(lang, r["status"]))
    audit.log(company["id"], staff["name"], f"{KIND_NAME[r['kind']]} cancelled by staff", f"{staff['name']} · {when(r)}",
              "pending", "cancelled")
    for n in approval.approvers_for(company, staff, r["level"]):
        wa.send(company, n, wa.template("leave_update", [f"{staff['name']} cancelled their request: {label(r)}."]))
    return tr("cancelled", what=label(r, lang))


def status_text(company: dict, staff: dict) -> dict:
    """ "My requests" on WhatsApp: waiting and the last 30 days. → {text, pending}"""
    tr, lang = i18n.of(staff), i18n.lang_of(staff)
    mine = db.requests(company["id"], staff_id=staff["id"], from_day=add_days(clock.today(), -30))
    pending = [r for r in mine if r["status"] == "pending"]
    done = [r for r in mine if r["status"] in ("approved", "rejected")][:8]
    parts = [tr("rqs.head")]
    if pending:
        waiting = [f"• {label(r, lang)}{tr('rqs.first', by=r['first_by']) if r['level'] == 2 else ''}" for r in pending]
        parts.append("\n".join(["", tr("rqs.waiting"), *waiting]))
    else:
        parts.append(f"\n{tr('rqs.nothing')}")
    if done:
        parts.append("\n".join(["", tr("st.recent"), *(f"• {label(r, lang)}: {tr('st.' + r['status'])}" for r in done)]))
    return {"text": "\n".join(parts), "pending": pending}
