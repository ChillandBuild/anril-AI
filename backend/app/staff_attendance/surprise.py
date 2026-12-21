"""Surprise checks: 1 or 2 times at random during the shift, a person who checked in at the office gets "⏰ Quick check:
confirm you are in the office within 5 minutes". The button opens a page that reads their location (and the office WiFi).
Not answered in time, or answered from somewhere else = the manager is told.
Field staff never get one. Nothing is sent after check-out, or while they are on a marked break."""
import math
import random

from app.staff_attendance import clock, days, db, i18n, links, location, notify, requests, shifts, tokens, wa
from app.staff_attendance.clock import nice, pretty_distance

EDGE = 30 * 60     # none in the first 30 minutes after check-in or the last 30 minutes of the shift
MIN_GAP = 45 * 60  # two checks are at least 45 minutes apart
LATE = 15 * 60     # if the server was down at the planned time, the check is dropped, not sent late


def _random() -> float:  # tests replace this
    return random.random()


def schedule(company: dict, staff: dict, shift_day: str, t: int) -> int:
    """Called right after a good check-in: pick this shift's random times. → how many"""
    if not company["surprise_on"] or staff["field_staff"]:
        return 0
    if db.surprise_count(company["id"], staff["id"], shift_day):  # already planned for this shift
        return 0
    # during their work time: fixed shift = the shift; flexible = from this check-in for the hours they still need
    tm = shifts.times(shifts.plan(company, staff, shift_day)["sh"], shift_day, first_in=t)
    first, last = max(t, tm["start_at"]) + EDGE, tm["end_at"] - EDGE
    if last - first < 15 * 60:  # too little of the shift left
        return 0
    wanted = 1 + math.floor(_random() * min(3, max(1, company["surprise_per_day"])))
    planned = []
    for _ in range(wanted * 5):
        if len(planned) == wanted:
            break
        at = math.floor((first + _random() * (last - first)) / 60) * 60
        if all(abs(x - at) >= MIN_GAP for x in planned):
            planned.append(at)
    for at in sorted(planned):
        db.add_surprise(company["id"], {"staff_id": staff["id"], "shift_day": shift_day, "due_at": at})
    return len(planned)


def _on_leave_at(company: dict, staff: dict, lv: dict, c: dict) -> bool:
    """Half-day leave counts only during that half (split time of their shift); an older one with no half recorded = the whole day."""
    if not lv["half_day"] or not lv["half"]:
        return True
    split_at = shifts.times(shifts.plan(company, staff, c["shift_day"])["sh"], c["shift_day"])["split_at"]
    if split_at is None:  # flexible shift: no split time, so the whole day
        return True
    return c["due_at"] < split_at if lv["half"] == "first" else c["due_at"] >= split_at


def _why_not(company: dict, staff: dict, c: dict, t: int) -> str | None:
    """Why a check whose time has come is not sent; None = send it."""
    if company["status"] == "suspended":
        return "Not sent: the account was paused"
    if not company["surprise_on"]:
        return "Surprise checks were turned off"
    if not staff["active"]:
        return "Staff removed"
    if t - c["due_at"] > LATE:
        return "Not sent: the server was not running at that time"
    # on approved leave or permission at that time: never sent, even if they checked in
    away = db.leave_on(company["id"], staff["id"], c["shift_day"])
    if away and _on_leave_at(company, staff, away, c):
        return f"Not sent: on approved {away['type'].lower()}{f' ({days.half_name(away)})' if away['half_day'] else ''}"
    if any(p["from"] <= c["due_at"] < p["to"] for p in requests.permission_times(company, staff, c["shift_day"])):
        return "Not sent: on approved permission at that time"
    checked_in = db.open_check_in(company["id"], staff["id"], t)
    if not checked_in or checked_in["shift_day"] != c["shift_day"]:
        return "Already checked out"
    if db.open_break(company["id"], staff["id"], checked_in["id"]):
        return "Not sent: on a break at that time"
    if not staff["last_msg_at"] or t - staff["last_msg_at"] > 23 * 3600:
        return "Not sent: more than 24 hours since their last WhatsApp message"
    return None


def send_due(t: int) -> None:
    """Every minute: send the checks whose time has come."""
    for c in db.surprises_due(t):
        company = db.company_by_id(c["company_id"])
        staff = db.staff_by_id(company["id"], c["staff_id"])
        if note := _why_not(company, staff, c, t):
            db.update_surprise(company["id"], c["id"], {"status": "skipped", "note": note})
            continue
        minutes, token = company["surprise_answer_min"], tokens.new()
        expires = t + minutes * 60
        if not db.claim_surprise(company["id"], c["id"], {"status": "sent", "sent_at": t, "expires_at": expires, "token": token}):
            continue  # already sent
        db.add_link(token, company["id"], staff["id"], "check", expires)
        tr = i18n.of(staff)
        wa.send(company, staff["phone"], wa.link_button(tr("sp.ask", min=minutes), tr("sp.btn"), links.url("s", token)))


def close_missed(t: int) -> None:
    """Every minute: checks that were not answered in time."""
    for c in db.surprises_expired(t):
        company = db.company_by_id(c["company_id"])
        staff = db.staff_by_id(company["id"], c["staff_id"])
        if company["status"] == "suspended":  # paused after it was sent: skipped (not "missed"), nobody told
            db.close_surprise(company["id"], c["id"], {"status": "skipped", "note": "Closed: the account was paused"})
            continue
        note = f"Not answered in {company['surprise_answer_min']} minutes"
        if not db.close_surprise(company["id"], c["id"], {"status": "missed", "note": note}):
            continue
        wa.send(company, staff["phone"], wa.text(i18n.of(staff)("sp.missed", time=nice(c["sent_at"]))))
        notify.alert(company, f"{staff['name']}: quick check at {nice(c['sent_at'])} not answered.")


def answer(link: dict, body: dict, ip: str) -> dict:
    """The person opened the link and the page sent their location. → {"ok", "message"}"""
    company = db.company_by_id(link["company_id"])
    staff = db.staff_by_id(company["id"], link["staff_id"])
    c, t, tr = db.surprise_by_token(link["token"]), clock.now(), i18n.of(staff)
    lat, lng, accuracy = location.sent(body)
    problems, notes = [], []  # problems: (text key, values), told to the manager in English and to the person in their language
    distance = wifi_ok = None
    if lat is None:
        problems.append(("sp.noLoc", {}))
    branch = location.office_for(company, staff)
    if branch and lat is not None:
        # same rule as check-in: surely outside = failed; GPS too rough to tell = confirmed, with a note for the manager
        p = location.place(company["id"], branch, lat, lng, accuracy)
        distance = p["distance"]
        if p["verdict"] == "outside":
            problems.append(("sp.far", {"dist": pretty_distance(distance), "office": branch["name"]}))
        elif p["verdict"] == "unsure":
            notes.append(f"GPS not exact: {pretty_distance(distance)} away, ±{p['accuracy']} m")
    if branch and company["wifi_check_on"] and branch["office_ips"].strip():
        wifi_ok = int(location.office_match(company, branch, ip, t=t))  # learned office networks count too (not learned from here)
        if not wifi_ok:
            problems.append(("sp.noWifi", {}))
    english = [i18n.t("en", key, **values) for key, values in problems]
    saved = c and db.close_surprise(company["id"], c["id"], {
        "status": "failed" if problems else "confirmed", "answered_at": t, "lat": lat, "lng": lng,
        "accuracy_m": None if lat is None else accuracy, "distance_m": distance, "ip": ip, "wifi_ok": wifi_ok,
        "note": " · ".join(english + notes)})
    if not saved:
        return {"ok": False, "message": tr("sp.closed")}
    message = (tr("sp.bad", time=nice(t), problems=", ".join(tr(key, **values) for key, values in problems)) if problems
               else tr("sp.ok", time=nice(t)))
    wa.send(company, staff["phone"], wa.text(message))
    if problems:
        notify.alert(company, f"{staff['name']}: quick check at {nice(t)} answered, but {', '.join(english)}.")
    return {"ok": not problems, "message": message}


def run(t: int) -> None:
    send_due(t)
    close_missed(t)
