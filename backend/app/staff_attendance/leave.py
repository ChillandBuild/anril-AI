"""Leave: asked on WhatsApp → an instant WhatsApp to the right approver → Approve / Reject → the person is told.

Leave types are company settings (leave_types): days a year, carry forward (max), paid or loss of pay, comp-off.
    balance of a type in a year   days a year + carried from last year - approved leave this year
    carried into a year           min(carry max, what was left the year before), from the year the person joined
    comp-off balance              off days / holidays worked this year (where that work pays no extra) - comp-off taken
Who approves, and the two steps (Manager → HR): approval.py."""
from app.staff_attendance import approval, audit, clock, db, i18n, shifts, wa
from app.staff_attendance.approval import approvers_for, decider_name, nums  # noqa: F401  (also reached as leave.nums ...)
from app.staff_attendance.clock import MONTHS, add_days, is_day, num


def pretty(day: str) -> str:
    return f"{int(day[8:])} {MONTHS[int(day[5:7]) - 1]}"


def dates(lv: dict, lang: str = "en") -> str:
    """lang: the staff member's language for what they read; approvers and the change log get English."""
    if lv["from_day"] != lv["to_day"]:
        return f"{pretty(lv['from_day'])} – {pretty(lv['to_day'])}"
    return pretty(lv["from_day"]) + (i18n.t(lang, "half", half=lv.get("half")) if lv.get("half_day") else "")


def day_word(n: float) -> str:
    return f"{num(n)} day{'' if n == 1 else 's'}"


def _this_year() -> str:
    return clock.today()[:4]


# ---------- types ----------

def types(company: dict) -> list[dict]:
    return db.leave_types(company["id"])


def type_names(company: dict) -> list[str]:
    return [t["name"] for t in types(company)]


def is_paid(company: dict, name: str) -> bool:
    """Paid unless the type says loss of pay ("Unpaid leave" from before leave types counts as unpaid too)."""
    t = db.leave_type(company["id"], name)
    return bool(t["paid"]) if t else name != "Unpaid leave"


# ---------- counting days ----------

def _plan_in(company: dict, staff: dict, first: str | int, last: str | int | None = None):
    """A person's plan over whole years: everybody's is then one query (the balances of all staff)."""
    return shifts.planner(company, f"{first}-01-01", f"{last or first}-12-31", staff)


def _holidays(company: dict) -> set[str]:
    return {h["day"] for h in db.holidays(company["id"])}


def _each_day(first: str, last: str):
    while first <= last:
        yield first
        first = add_days(first, 1)


def leave_days(company: dict, staff: dict, lv: dict, year: str | int | None = None, plan_of=None) -> float:
    """Working days in a leave: weekly offs and holidays are not counted; a half day = 0.5, or 0 when that day is off.
    year: only the days inside that calendar year (a leave across New Year counts in each year only once)."""
    first, last = lv["from_day"], lv["to_day"]
    if year:
        first, last = max(first, f"{year}-01-01"), min(last, f"{year}-12-31")
    if first > last:
        return 0
    plan_of = plan_of or _plan_in(company, staff, first[:4], last[:4])  # weekly off by rule or by the roster
    holidays = _holidays(company)
    n = sum(d not in holidays and not plan_of(staff, d)["off"] for d in _each_day(first, last))
    return min(n, 0.5) if lv.get("half_day") else n


def taken_in(company: dict, staff: dict, year: str | int) -> dict:
    """Approved leave in a calendar year, by type (only the days inside that year)."""
    approved = db.approved_leaves_of(staff["id"], company["id"], f"{year}-01-01", f"{year}-12-31")
    if not approved:
        return {}
    plan_of, taken = _plan_in(company, staff, year), {}
    for lv in approved:
        taken[lv["type"]] = taken.get(lv["type"], 0) + leave_days(company, staff, lv, year, plan_of)
    return taken


def taken_this_year(company: dict, staff: dict) -> dict:
    return taken_in(company, staff, _this_year())


def _first_year(company: dict, staff: dict) -> int:
    """The first year a balance counts from (no carry-forward before they were on this system)."""
    return int((staff["joined_on"] or clock.ist(company["created_at"] or clock.now())["day"])[:4])


def off_day_work_days(company: dict, staff: dict, from_day: str, to_day: str) -> list[str]:
    """Days worked on a holiday, weekly off (rule or roster) or full-day leave: the same rule as days.py ("Off-day work"),
    decided from the plan, so a check-in from outside the office on a Sunday still counts."""
    came = db.check_in_days(staff["id"], company["id"], from_day, to_day)
    if not came:
        return []
    plan_of, holidays = shifts.planner(company, from_day, to_day, staff), _holidays(company)
    approved = db.approved_leaves_of(staff["id"], company["id"], from_day, to_day)

    def off(day: str) -> bool:
        if day in holidays or plan_of(staff, day)["off"]:
            return True
        lv = next((x for x in approved if x["from_day"] <= day <= x["to_day"]), None)
        return bool(lv and not lv["half_day"])

    return [r["day"] for r in came if r["offwork"] or off(r["day"])]


# ---------- balances ----------

def allowance(company: dict, staff: dict, t: dict, year: str | int | None = None) -> float | None:
    """Days a person may take of one type in a year, this year by default (None = no limit)."""
    year = int(year or _this_year())
    if t["kind"] == "comp_off":  # earned by working weekly offs / holidays that pay nothing extra
        holidays = _holidays(company)
        return sum(company["holiday_pay_x" if d in holidays else "offday_pay_x"] == 0
                   for d in off_day_work_days(company, staff, f"{year}-01-01", f"{year}-12-31"))
    if not t["per_year"]:
        return None
    carried = 0
    if t["carry_max"] > 0:
        for y in range(max(_first_year(company, staff), year - 5), year):
            left = t["per_year"] + carried - taken_in(company, staff, y).get(t["name"], 0)
            carried = min(t["carry_max"], max(0, left))
    return t["per_year"] + carried


def balance_left(company: dict, staff: dict, type_name: str, year: str | int | None = None) -> float | None:
    """Left of one type in a year, this year by default (None = no limit)."""
    year = year or _this_year()
    t = db.leave_type(company["id"], type_name)
    allowed = allowance(company, staff, t, year) if t else None
    return None if allowed is None else max(0, allowed - taken_in(company, staff, year).get(type_name, 0))


def leave_balance(company: dict, staff: dict, lv: dict) -> dict:
    """A leave against the balance of its OWN years: left = the balance of the year it starts in; beyond = its days past the
    balance (loss of pay), each year's days against that year's balance. A January leave asked in December uses January's year."""
    years = [str(y) for y in range(int(lv["from_day"][:4]), int(lv["to_day"][:4]) + 1)]
    left = {y: balance_left(company, staff, lv["type"], y) for y in years}
    beyond = sum(max(0, leave_days(company, staff, lv, y) - n) for y, n in left.items() if n is not None)
    return {"left": left[years[0]], "beyond": beyond, "year": years[0]}


def balances(company: dict, staff: dict) -> dict:
    """{"Casual leave": {allowed, taken, left, paid, kind}} for every active type (allowed None = no limit)."""
    taken, out = taken_this_year(company, staff), {}
    for t in types(company):
        allowed, used = allowance(company, staff, t), taken.get(t["name"], 0)
        out[t["name"]] = {"allowed": allowed, "taken": used, "left": None if allowed is None else max(0, allowed - used),
                          "paid": bool(t["paid"]), "kind": t["kind"]}
    return out


def balance_line(company: dict, staff: dict, lv: dict) -> str:
    """ "Casual leave: 1 day left · 1 day loss of pay" for a leave."""
    b = leave_balance(company, staff, lv)
    if b["left"] is None:
        return "" if is_paid(company, lv["type"]) else "Loss of pay"
    return (f"{lv['type']}: {day_word(b['left'])} left{'' if b['year'] == _this_year() else ' in ' + str(b['year'])}"
            + (f" · {day_word(b['beyond'])} loss of pay" if b["beyond"] > 0 else ""))


def lop_days(company: dict, staff: dict, year: str | int) -> dict:
    """Loss of pay in a year, {day: 1 or 0.5}: every day of a loss-of-pay type, and the days of a limited type taken beyond its
    balance (counted in date order: the leave that runs past the balance is the one that goes unpaid). salary.py reads it."""
    approved = db.approved_leaves_of(staff["id"], company["id"], f"{year}-01-01", f"{year}-12-31")
    if not approved:
        return {}
    plan_of, holidays = _plan_in(company, staff, year), _holidays(company)
    out, left = {}, {}
    for lv in sorted(approved, key=lambda x: (x["from_day"], x["id"])):
        name, paid, amount = lv["type"], is_paid(company, lv["type"]), 0.5 if lv["half_day"] else 1
        if paid and name not in left:
            t = db.leave_type(company["id"], name)
            left[name] = allowance(company, staff, t, year) if t else None
        for d in _each_day(max(lv["from_day"], f"{year}-01-01"), min(lv["to_day"], f"{year}-12-31")):
            if d in holidays or plan_of(staff, d)["off"]:
                continue
            lop = amount
            if paid and left[name] is None:
                lop = 0
            elif paid:
                lop = max(0, amount - max(0, left[name]))
                left[name] -= amount
            if lop:
                out[d] = out.get(d, 0) + lop
    return out


def lop_in_month(company: dict, staff: dict, month: str) -> float:
    return sum(n for d, n in lop_days(company, staff, month[:4]).items() if d.startswith(month))


# ---------- telling people ----------

def notify_approvers(company: dict, leave_id: int) -> list[str]:
    """Send the request to the approvers of its current step (template with Approve / Reject). → their numbers"""
    lv = db.leave_by_id(company["id"], leave_id)
    staff = db.staff_by_id(company["id"], lv["staff_id"])
    to = approvers_for(company, staff, lv["level"])
    first_ok = f" (approved by {lv['first_by']}, needs your final OK)" if lv["level"] == 2 and lv["first_by"] else ""
    message = wa.template("leave_request", [
        staff["name"], lv["type"] + first_ok, f"{dates(lv)} ({day_word(leave_days(company, staff, lv))})", lv["reason"] or "-",
        balance_line(company, staff, lv) or "No yearly limit set",
    ], "en", [f"lv:a:{lv['id']}", f"lv:r:{lv['id']}"])
    for n in to:
        wa.send(company, n, message)
    return to


def tell_staff(company: dict, staff: dict, body: str) -> None:
    """Free text inside 24 hours of their last message, else the template "leave_update"."""
    in_window = staff["last_msg_at"] and clock.now() - staff["last_msg_at"] < 23 * 3600
    wa.send(company, staff["phone"], wa.text(body) if in_window else wa.template("leave_update", [body]))


# ---------- asking ----------

def request(company: dict, staff: dict, f: dict, use_link=lambda: True) -> dict:
    """f: {type, from_day, to_day, half, reason}. use_link: uses up the one-time link; called only when all is right."""
    tr = i18n.of(staff)

    def no(key: str, **more) -> dict:
        return {"ok": False, "message": tr(key), **more}

    if company["leave_on"] == 0:  # switched off under Features; the page still adds leave
        return no("feat.off", off=True)
    kind = f.get("type")
    if kind not in type_names(company):
        return no("lv.pickType")
    from_day, to_day = f.get("from_day"), f.get("to_day") or f.get("from_day")
    if not is_day(from_day) or not is_day(to_day) or to_day < from_day:
        return no("lv.pickDates")
    if from_day < add_days(clock.today(), -7):
        return no("lv.tooOld")
    if to_day > add_days(from_day, 60):
        return no("lv.tooLong")
    if db.leave_overlap(company["id"], staff["id"], from_day, to_day):
        return no("lv.overlap")
    half = f.get("half")
    lv = {"type": kind, "from_day": from_day, "to_day": to_day, "half": half,
          "half_day": half in ("first", "second") and from_day == to_day}
    if not leave_days(company, staff, lv):  # a half day on an off day too
        return no("lv.noDays")
    balance = leave_balance(company, staff, lv)
    # more than the balance is allowed: the days beyond it are loss of pay (lop_days, salary.py), and everyone is told so
    if not use_link():
        return no("link.used")
    leave_id = db.add_leave(company["id"], {**lv, "staff_id": staff["id"], "reason": str(f.get("reason") or "").strip()[:200],
                                            "status": "pending", "source": "whatsapp", "requested_at": clock.now()})
    audit.log(company["id"], staff["name"], "Leave asked", f"{staff['name']} · {kind}, {dates(lv)}", "", "pending")
    to = notify_approvers(company, leave_id)
    message = tr("lv.sent", type=kind, dates=dates(lv, i18n.lang_of(staff)), sent=bool(to), left=balance["left"],
                 beyond=balance["beyond"], unpaid=not is_paid(company, kind))
    wa.send(company, staff["phone"], wa.text(message))
    return {"ok": True, "message": message}


# ---------- deciding ----------

def _already(lv: dict) -> dict:
    return {"ok": False, "message": f"This leave was already {lv['status']}{' by ' + lv['decided_by'] if lv['decided_by'] else ''}."}


def decide(company: dict, leave_id: int, approve: bool, by_name: str, by_phone: str | None = None, role: str | None = None,
           user: dict | None = None) -> dict:
    """by_phone: decided on WhatsApp. role + user: a login (page, employer menu). Nobody decides their own."""
    lv = db.leave_by_id(company["id"], leave_id)
    if not lv:
        return {"ok": False, "message": "This leave request was not found."}
    if lv["status"] != "pending":
        return _already(lv)
    staff = db.staff_by_id(company["id"], lv["staff_id"])
    if approval.is_self(company, staff, phone=by_phone, user=user):
        return {"ok": False, "message": "You can't approve or reject your own leave. Someone else decides it."}
    how = approval.mode(company, staff, lv, phone=by_phone, role=role, user=user) if by_phone or role else "final"
    if not how:
        return {"ok": False, "message": "You already gave the first OK; this now needs the next approver." if lv["level"] == 2
                else "You are not the approver for this leave."}
    tr, their_dates = i18n.of(staff), dates(lv, i18n.lang_of(staff))
    target = f"{staff['name']} · {lv['type']}, {dates(lv)}"

    if approve and how == "first":
        if not db.escalate_leave(company["id"], lv["id"], by_name):
            return {"ok": False, "message": "This leave was already decided."}
        audit.log(company["id"], by_name, "Leave approved (first step)", target, "pending", "waiting for the second approver")
        to = notify_approvers(company, lv["id"])
        tell_staff(company, staff, tr("lv.first", by=by_name, type=lv["type"], dates=their_dates, next=bool(to)))
        return {"ok": True, "message": f"👍 First OK given: {staff['name']}, {lv['type']}, {dates(lv)}. Sent on for the final OK."}

    before = leave_balance(company, staff, lv)  # its own year, before this one counts
    status = "approved" if approve else "rejected"
    if not db.decide_leave(company["id"], lv["id"], status, by_name, clock.now()):
        return _already(db.leave_by_id(company["id"], lv["id"]))
    audit.log(company["id"], by_name, f"Leave {status}", target, "pending", status)
    tell_staff(company, staff, tr(
        "lv.decided", ok=approve, type=lv["type"], dates=their_dates, by=by_name,
        left=balance_left(company, staff, lv["type"], before["year"]),
        lop=before["beyond"] if before["left"] is not None else 0, unpaid=not is_paid(company, lv["type"])))
    return {"ok": True, "message": f"{'✅ Approved' if approve else '❌ Rejected'}: {staff['name']}, {lv['type']}, {dates(lv)}."}


# ---------- WhatsApp texts ----------

def balance_text(company: dict, staff: dict) -> str:
    """ "Leave balance": this calendar year, by type."""
    tr = i18n.of(staff)
    lines = [tr("bal.taken", t=t, n=b["taken"], paid=b["paid"]) if b["allowed"] is None
             else tr("bal.line", t=t, left=b["left"], taken=b["taken"], allowed=b["allowed"])
             for t, b in balances(company, staff).items() if b["allowed"] is not None or b["taken"]]
    return "\n".join([tr("bal.head", year=_this_year()), *(lines or [tr("bal.none")])])


def status_text(company: dict, staff: dict) -> dict:
    """ "Leave status": waiting, coming up, and decided in the last 30 days. → {text, pending}"""
    tr, lang = i18n.of(staff), i18n.lang_of(staff)
    today = clock.today()
    month_ago = add_days(today, -30)
    mine = db.leaves(company["id"], staff_id=staff["id"])
    pending = [lv for lv in mine if lv["status"] == "pending"]
    upcoming = [lv for lv in mine if lv["status"] == "approved" and lv["to_day"] >= today]
    recent = [lv for lv in mine if lv["to_day"] >= month_ago
              and (lv["status"] == "rejected" or (lv["status"] == "approved" and lv["to_day"] < today))]

    def line(lv: dict) -> str:
        return f"• {lv['type']}, {dates(lv, lang)}"

    parts = [tr("st.head", name=staff["name"])]
    if pending:
        waiting = [line(lv) + (tr("st.step", by=lv["first_by"]) if lv["level"] == 2 else "") for lv in pending]
        parts.append("\n".join(["", tr("st.waiting"), *waiting]))
    else:
        parts.append(f"\n{tr('st.nothing')}")
    if upcoming:
        parts.append("\n".join(["", tr("st.upcoming"), *map(line, upcoming)]))
    if recent:
        parts.append("\n".join(["", tr("st.recent"), *(f"{line(lv)}: {tr('st.' + lv['status'])}" for lv in recent[:8])]))
    return {"text": "\n".join(parts), "pending": pending}


def my_leave_text(company: dict, staff: dict) -> dict:
    """Typed "my leave": status and balance in one message."""
    s = status_text(company, staff)
    return {"text": f"{s['text']}\n\n{balance_text(company, staff)}", "pending": s["pending"]}


# ---------- cancelling ----------

def cancel(company: dict, staff: dict, leave_id: int) -> str:
    """The person takes back their own waiting leave. → what to tell them"""
    tr, lang = i18n.of(staff), i18n.lang_of(staff)
    lv = db.leave_by_id(company["id"], leave_id)
    if not lv or lv["staff_id"] != staff["id"]:
        return tr("lv.notFound")
    if not db.decide_leave(company["id"], lv["id"], "cancelled", staff["name"], clock.now()):
        return tr("lv.cantCancel", status=i18n.status_word(lang, lv["status"]))
    what = f"{lv['type']}, {dates(lv)}"
    audit.log(company["id"], staff["name"], "Leave cancelled by staff", f"{staff['name']} · {what}", "pending", "cancelled")
    for n in approvers_for(company, staff, lv["level"]):
        wa.send(company, n, wa.template("leave_update", [f"{staff['name']} cancelled their leave request: {what}."]))
    return tr("cancelled", what=f"{lv['type']}, {dates(lv, lang)}")


def cancel_by_admin(company: dict, leave_id: int, by: str, reason: str) -> dict:
    """The page cancels a leave (Owner / HR / that office's branch manager). Never deleted: the row stays with who, when and
    why. Balances, loss of pay, day status and salary count approved leave only, so they move back by themselves."""
    lv = db.leave_by_id(company["id"], leave_id)
    if not lv:
        return {"ok": False, "message": "Leave not found."}
    if lv["status"] not in ("pending", "approved"):
        return {"ok": False, "message": f"This leave is already {lv['status']}."}
    if not db.cancel_leave(company["id"], lv["id"], by, clock.now(), reason):
        return {"ok": False, "message": "This leave was just decided by someone else. Open the page again."}
    staff = db.staff_by_id(company["id"], lv["staff_id"])
    audit.log(company["id"], by, "Leave cancelled", f"{staff['name']} · {lv['type']}, {dates(lv)}", lv["status"], f"cancelled · {reason}")
    if staff["active"]:
        what = f"{lv['type']}, {dates(lv, i18n.lang_of(staff))}"
        tell_staff(company, staff, i18n.of(staff)("lv.adminCancelled", what=what, by=by, reason=reason))
    return {"ok": True}
