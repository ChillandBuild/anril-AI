"""The camera-only check-in page (opened from the WhatsApp link), what happens when it is sent, and the leave form.
- Live FRONT camera only. There is no upload button, so gallery / old / edited photos can't be used.
- The time is OUR server's time when the page is sent, not the phone clock.
- Office WiFi is checked from the internet address (IP) the page is sent from.
The website draws the pages from page() / leave_page(); every sentence on them is made here, in the staff member's language.
Whatever a page sends comes from the open internet and can be anything."""
import base64
import logging
import re

from app.staff_attendance import (
    clock, days, db, i18n, leave, location, notify, officenet, requests, selfies, shifts, stamp, surprise, wa,
)
from app.staff_attendance.clock import add_days, half_up, hm, ist, long_day, nice, number, pretty_distance

logger = logging.getLogger(__name__)

# Check-in / out links work 2 minutes from sending. Someone who OPENS the page in time may still send it up to 5 minutes
# after opening (GPS readings + selfie take time): opened at 1:59 and sent at 2:40 is fine; first opened at 2:01 is not.
# Surprise-check links ('check') keep their own "minutes to answer" and no grace (the deadline job closes them); leave-form
# links keep LEAVE_LINK_MIN.
CHECK_LINK_MIN, OPEN_GRACE_MIN, LEAVE_LINK_MIN = 2, 5, 5
GRACE_KINDS = ("in", "out")
MAX_PHOTO = 2_000_000  # letters of base64; our page's own photo is far below 200,000
_PHOTO = re.compile(r"data:image/jpeg;base64,([A-Za-z0-9+/=]+)")


# ---------- links ----------

def _send_by(link: dict) -> int:
    in_time = link["kind"] in GRACE_KINDS and link["opened_at"] and link["opened_at"] <= link["expires_at"]
    return max(link["expires_at"], link["opened_at"] + OPEN_GRACE_MIN * 60) if in_time else link["expires_at"]


def valid_link(token: str, kinds: tuple[str, ...] = ("in", "out", "check")) -> dict | None:
    """check = a surprise check."""
    link = db.link(token)
    return link if link and not link["used_at"] and link["kind"] in kinds and clock.now() <= _send_by(link) else None


def _people(link: dict) -> tuple[dict | None, dict]:
    return db.company_by_id(link["company_id"]), db.staff_by_id(link["company_id"], link["staff_id"])


def _lang(link: dict | None) -> str:
    """The language of whoever the link was made for (also for a used / expired link); unknown link = English."""
    return i18n.lang_of(db.staff_by_id(link["company_id"], link["staff_id"])) if link else "en"


def _gone(token: str) -> dict:
    return {"ok": False, "message": i18n.t(_lang(db.link(token)), "ck.expired")}


def _gone_page(token: str) -> dict:
    link = db.link(token)
    lang, state = _lang(link), "used" if link and link["used_at"] else "expired"
    return {"state": state, "lang": lang, "title": i18n.t(lang, f"pg.{state}.h"),
            "text": re.sub(r"</?b>", "", i18n.t(lang, "pg.expired.p"))}


# A paused company: its links open nothing and save nothing (a link sent just before the pause too)

def _is_paused(company: dict | None) -> bool:
    return not company or company["status"] == "suspended"


def _paused_text(company: dict | None, staff: dict) -> str:
    return i18n.of(staff)("paused", company=company["name"] if company else "")


def _paused_page(company: dict | None, staff: dict) -> dict:
    return {"state": "paused", "lang": i18n.lang_of(staff), "title": company["name"] if company else "Attendance",
            "text": _paused_text(company, staff)}


# ---------- the page ----------

PAGE_TEXTS = {  # {m} metres, {n} of {of} readings: filled in by the page
    "take": "pg.take", "retake": "pg.retake", "camera": "pg.camera", "locating": "pg.locating", "finding": "pg.finding",
    "found": "pg.found", "again": "pg.again", "allow_location": "pg.allowLoc", "location_ok": "pg.k.locOk", "selfie": "pg.k.selfie",
    "selfie_ok": "pg.k.selfieOk", "note": "pg.k.note", "sending": "pg.sending", "close": "pg.close", "no_internet": "pg.noNet",
}


def _on_office_internet(company: dict, staff: dict, ip: str) -> bool | None:
    """What the page can honestly tell before sending; None = not shown. The verdict is made again when the page is sent."""
    if staff["field_staff"] or not company["wifi_check_on"]:
        return None
    branch = location.office_for(company, staff)
    if not branch or not branch["office_ips"].strip():
        return None
    return location.office_match(company, branch, ip, touch=False)


def page(token: str, ip: str) -> dict:
    """What the check-in / check-out / surprise page shows. checks: the checklist, icon ⏳ waiting · ✅ ok · 🟠 will be checked
    · ❌ problem. texts: the button and the sentences the page needs; "wifi" follows the company's name, empty = no WiFi check."""
    link = valid_link(token)
    if not link:
        return _gone_page(token)
    company, staff = _people(link)
    if _is_paused(company):
        return _paused_page(company, staff)
    if link["kind"] in GRACE_KINDS:
        db.open_link(token, clock.now())  # the first opening starts the grace
        link = db.link(token)
    tr, kind, field = i18n.of(staff), link["kind"], bool(staff["field_staff"])
    selfie = bool(company["selfie_on"]) and kind != "check"  # surprise check: location only
    net = _on_office_internet(company, staff, ip)
    title = tr("pg.quick" if kind == "check" else f"pg.{kind}")
    checks = [("loc", "⏳", tr("pg.k.loc" if field else "pg.k.office")),
              *([("net", "✅" if net else "🟠", tr("pg.k.netOk" if net else "pg.k.netBad"))] if net is not None else []),
              ("link", "✅", tr("pg.k.link", time=nice(_send_by(link)))),
              *([("selfie", "⏳", tr("pg.k.selfie"))] if selfie else [])]
    return {"state": "open", "kind": kind, "lang": i18n.lang_of(staff), "title": title, "name": staff["name"], "company": company["name"],
            "selfie": selfie, "field": field, "checks": [{"id": i, "icon": icon, "text": text} for i, icon, text in checks],
            "texts": {**{name: tr(key) for name, key in PAGE_TEXTS.items()}, "wifi": "" if net is None else tr("pg.wifi"),
                      "send": tr("pg.confirm") if kind == "check" else title}}


def place_check(token: str, body: dict) -> dict:
    """The checklist's "Inside office" line, asked by the page after its GPS readings: the same rule as the check-in, but
    nothing is saved and the link is not used. The real verdict comes when the page is sent."""
    link = valid_link(token)
    if not link:
        return {"ok": False}
    company, staff = _people(link)
    if _is_paused(company):
        return {"ok": False, "paused": True, "text": _paused_text(company, staff)}
    lat, lng, accuracy = location.sent(_as_dict(body))
    if lat is None:
        return {"ok": False}
    tr = i18n.of(staff)
    if staff["field_staff"]:
        return {"ok": True, "state": "field", "icon": "✅", "text": tr("pg.k.locOk", m=accuracy)}
    branch = location.office_for(company, staff)
    if not branch:
        return {"ok": True, "state": "none", "icon": "🟠", "text": tr("pg.k.noOffice")}
    p = location.place(company["id"], branch, lat, lng, accuracy)
    outside = "pg.k.outsideNo" if link["kind"] == "in" and company["refuse_outside"] else "pg.k.outside"
    icon, key = {"inside": ("✅", "pg.k.inside"), "unsure": ("🟠", "pg.k.unsure"), "outside": ("❌", outside)}[p["verdict"]]
    return {"ok": True, "state": p["verdict"], "icon": icon,
            "text": tr(key, dist=pretty_distance(p["distance"]), radius=p["radius"], acc=p["accuracy"], office=branch["name"])}


# ---------- what the page sent ----------

def _as_dict(body) -> dict:
    return body if isinstance(body, dict) else {}


def _photo(body: dict) -> bytes | None:
    """The selfie, None = none sent. Half a photo is still returned: it can't be read then, which is flagged, not refused."""
    photo = body.get("photo")
    found = _PHOTO.fullmatch(photo) if isinstance(photo, str) and len(photo) <= MAX_PHOTO else None
    if not found:
        return None
    letters = found[1].split("=")[0]
    return base64.b64decode(letters[:len(letters) - (len(letters) % 4 == 1)] + "==")


def submit(token: str, body: dict, ip: str) -> dict:
    """The page was sent. → {"ok", "message", "retry"?}: retry = the link still works, they can correct and send again."""
    link = valid_link(token)
    if not link:
        return _gone(token)
    with db.serial(f"person:{link['company_id']}:{link['staff_id']}"):  # a second send sees the mark and the used link of the first
        return _save(token, _as_dict(body), ip)


def _save(token: str, body: dict, ip: str) -> dict:
    link = valid_link(token)
    if not link:
        return _gone(token)
    company, staff = _people(link)
    if _is_paused(company):
        return {"ok": False, "message": _paused_text(company, staff)}
    t, tr, cid, kind = clock.now(), i18n.of(staff), company["id"], link["kind"]
    if kind == "check":
        return surprise.answer(link, body, ip) if db.use_link(token, t) else _gone(token)
    if not staff["active"] or (staff["left_on"] and staff["left_on"] < ist(t)["day"]):
        return {"ok": False, "message": tr("ck.expired2")}
    photo = _photo(body) if company["selfie_on"] else None
    if company["selfie_on"] and photo is None:
        return {"ok": False, "retry": True, "message": tr("ck.noSelfie")}
    # the work day this time belongs to and that day's shift: the weekly roster if set, else their own
    checked_in = db.open_check_in(cid, staff["id"], t) if kind == "out" else None
    day = checked_in["shift_day"] if checked_in else shifts.day_at(company, staff, t)
    look = _look(company, staff, link, body, ip, t, day)
    flags, dist = look["flags"], pretty_distance(look["mark"]["distance_m"])
    office = look["branch"] and look["branch"]["name"]

    # The checks above only read. From here on things are saved, so the link is used up now: only one send of the same page
    # can succeed here, so two can never make two marks.
    if not db.use_link(token, t):
        return _gone(token)
    mark = {"staff_id": staff["id"], "kind": kind, "shift_day": day, "at": t, "ip": ip, **look["mark"]}
    if photo is not None:
        where = ("Field staff" if staff["field_staff"] else "" if not office else f"{office} - no location" if mark["lat"] is None
                 else f"{dist} from {office}" if look["outside"] else f"Near {office}" if look["unsure"] else office)
        mark["selfie_file"], problems = _keep_selfie(company, staff, kind, t, photo, where)
        flags += problems

    if kind == "in" and look["outside"] and company["refuse_outside"]:
        return _refuse(company, staff, mark, flags, dist, office)

    if kind == "in":
        status, notes = _check_in(company, staff, day, t)
    elif checked_in:
        status, notes = _check_out(company, staff, checked_in, t)
        mark["in_mark_id"] = checked_in["id"]
        if checked_in["forgot_out"]:
            flags.append("Checked out after the deadline")
    else:
        status, notes = "Present", []
        flags.append("Check out without check in")
    # Outside the office: the place is a flag ("5.6 km from HQ", needs review, instant alert) and the mark word says so, but it
    # never replaces what the day IS: "Off-day work" (comp-off, off-day pay) and a check-out's "Left early" are kept.
    if look["outside"] and status not in ("Off-day work", "Left early"):
        status = "Outside office"
    mark_id = db.add_mark(cid, {**mark, "status": status, "flags": " · ".join(flags), "review": "needs_review" if flags else "ok"})

    # The office WiFi was the ONLY problem (GPS surely inside, no same-GPS point, QR fine): maybe the office's internet address
    # changed. The 3rd such person from one new address teaches it (officenet.py), which clears this mark too, so the reply
    # and the alert below no longer speak of the WiFi.
    off_wifi = mark["wifi_ok"] == 0
    if flags == [officenet.WIFI_FLAG] and officenet.maybe_learn(company, look["branch"], ip, mark_id, t):
        off_wifi, flags = False, []

    message = tr("ck.done", kind=kind, time=nice(t), field=bool(staff["field_staff"]), flagged=bool(flags) and not look["unsure"],
                 outside=look["outside"], dist=dist, unsure=look["unsure"], wifi_bad=off_wifi)
    message = " ".join([message, *notes])
    closing = "" if kind == "out" or flags else "\n" + tr("ck.ontime" if status in ("Present", "Field") else "ck.goodday")
    wa.send(company, staff["phone"], wa.text(message + closing))
    if kind == "in":
        surprise.schedule(company, staff, day, t)
        same_day = look["same_day"]
        why = [text for bad, text in ((look["outside"], f"{dist} from {office}"), (off_wifi, "not on office WiFi"),
                                      (same_day, f"exactly the same GPS point as on {same_day} (possible fake GPS app)")) if bad]
        if why:
            notify.alert(company, f"{staff['name']}: {', '.join(why)} at check-in ({nice(t)}). Needs review.")
    return {"ok": not flags or (look["unsure"] and len(flags) == 1), "message": message}  # only "location not clear" = still a ✅


def _look(company: dict, staff: dict, link: dict, body: dict, ip: str, t: int, day: str) -> dict:
    """Location, office, WiFi, office QR: what is wrong with this check-in / out. Saves nothing.
    → mark (columns of the mark), flags, branch (None for field staff), outside, unsure, same_day"""
    lat, lng, accuracy = location.sent(body)
    branch = None if staff["field_staff"] else location.office_for(company, staff)
    flags, distance, wifi_ok, verdict, same_day = [], None, None, None, None
    if lat is None:
        flags.append("No location")
    elif accuracy > 150:
        flags.append(f"Weak location (±{accuracy} m)")
    if not branch and not staff["field_staff"]:
        flags.append("No office location saved")
    if branch and lat is not None:
        # distance ± the phone's GPS accuracy, against the best of the office's circles
        p = location.place(company["id"], branch, lat, lng, accuracy)
        distance, verdict = p["distance"], p["verdict"]
        if verdict == "outside":
            flags.append(f"{pretty_distance(distance)} from {branch['name']}")
        elif verdict == "unsure":  # could be inside or outside: marked + flagged for review, no instant alert
            flags.append(f"Location not clear: {pretty_distance(distance)} from {branch['name']}, GPS ±{p['accuracy']} m")
    if branch and company["wifi_check_on"] and branch["office_ips"].strip():
        wifi_ok = int(location.office_match(company, branch, ip, t=t))
        if not wifi_ok:
            flags.append(officenet.WIFI_FLAG)
    # exactly the same GPS point as on another day: real GPS never repeats to the last digit, fake-GPS apps do
    if lat is not None:
        same_day = db.same_point_other_day(company["id"], staff["id"], lat, lng, day)
    if same_day:
        flags.append(f"Same GPS point as on {same_day}")
    # Office QR (optional, per office; at check-in AND check-out): a link that did not come from a fresh code of their office
    # screen is flagged, never refused. Field staff never need it.
    if branch and branch["qr_on"] and not link["qr_ok"]:
        flags.append("Office QR not scanned")
    readings = min(20, max(0, half_up(number(body.get("readings"))))) or None  # GPS readings the page took
    known = lat is not None
    return {"mark": {"lat": lat, "lng": lng, "accuracy_m": accuracy if known else None, "distance_m": distance, "wifi_ok": wifi_ok,
                     "qr_ok": 1 if link["qr_ok"] else None, "gps_readings": readings if known else None},
            "flags": flags, "branch": branch, "outside": verdict == "outside", "unsure": verdict == "unsure", "same_day": same_day}


def _keep_selfie(company: dict, staff: dict, kind: str, t: int, photo: bytes, where: str) -> tuple[str | None, list[str]]:
    """Date + time (OUR server's, India time) + office are printed on the photo itself. → its path, flags. A photo we cannot
    read is kept as it came: attendance is never blocked because of the photo."""
    flags = []
    try:
        photo = stamp.stamp_jpeg(photo, [f"{long_day(ist(t)['day'])} {nice(t)} {kind.upper()}", where])
    except Exception as e:  # whatever the image library makes of bytes from the internet
        logger.info("attendance: selfie of company %s not readable: %s", company["id"], type(e).__name__)
        flags.append("Photo could not be read")
    path = selfies.save(company, staff, kind, t, photo)
    if path is None:
        flags.append("Photo could not be saved")
    return path, flags


def _refuse(company: dict, staff: dict, mark: dict, flags: list[str], dist: str, office: str) -> dict:
    """Surely outside the office even allowing for GPS error: the check-in is refused. Field staff never are. It stays on
    record (struck out) so the manager can see the try, and the manager is told at once."""
    mark_id = db.add_mark(company["id"], {**mark, "status": "Rejected", "flags": " · ".join(flags), "review": "rejected"})
    db.review_mark(company["id"], mark_id, "rejected", "System (too far from office)", mark["at"])
    message = i18n.of(staff)("ck.refused", dist=dist, office=office)
    wa.send(company, staff["phone"], wa.text(message))
    notify.alert(company, f"{staff['name']}: {dist} from {office} at check-in ({nice(mark['at'])}). Rejected.")
    return {"ok": False, "message": message}


def _check_in(company: dict, staff: dict, day: str, t: int) -> tuple[str, list[str]]:
    """→ the mark's status, sentences for the reply. Several check-ins a day are fine: late is judged on the FIRST one only."""
    plan, lv = shifts.plan(company, staff, day), db.leave_on(company["id"], staff["id"], day)
    if db.holiday(company["id"], day) or plan["off"] or (lv and not lv["half_day"]):
        return "Off-day work", []
    sh = plan["sh"]
    tm = shifts.times(sh, day, leave=lv, first_in=t, permissions=requests.permission_times(company, staff, day))
    came = any(m["kind"] == "in" and m["review"] != "rejected" for m in db.marks_of_day(company["id"], staff["id"], day))
    if came or not shifts.is_late(tm, t):
        return "Field" if staff["field_staff"] else "Present", []
    until = sh["win_end"] if sh["flexible"] else sh["split"] if lv and lv["half"] == "first" else sh["start"]
    return "Late", [i18n.of(staff)("ck.late", min=shifts.late_minutes(tm, t), flexible=sh["flexible"], until=until)]


def _check_out(company: dict, staff: dict, checked_in: dict, t: int) -> tuple[str, list[str]]:
    """Closes the check-in (and a break still running). → the mark's status, sentences for the reply."""
    cid, sid, day, tr = company["id"], staff["id"], checked_in["shift_day"], i18n.of(staff)
    db.update_mark(cid, checked_in["id"], {"closed": 1})
    sh, lv = shifts.plan(company, staff, day)["sh"], db.leave_on(cid, sid, day)
    tm = shifts.times(sh, day, leave=lv, permissions=requests.permission_times(company, staff, day))
    status, notes = "Field" if staff["field_staff"] else "Present", []
    early = 0 if tm["early_before"] is None else half_up((tm["early_before"] - t) / 60)
    if early > sh["grace"]:
        status, notes = "Left early", [tr("ck.early", min=early, time=nice(tm["early_before"]))]
    if on_break := db.open_break(cid, sid, checked_in["id"]):
        db.end_break(cid, on_break["id"], t, "check-out")
    # worked today = all of today's in→out pairs, this one included (a lunch break is an out + an in, or Break start / end),
    # breaks taken off: the same sum as the Attendance page. This check-in runs to now, so it counts as still open.
    marks = [m | {"closed": m["closed"] and m["id"] != checked_in["id"]}
             for m in db.marks_of_day(cid, sid, day) if m["review"] != "rejected"]
    ins, outs = ([m for m in marks if m["kind"] == k] for k in ("in", "out"))
    breaks, half_day = db.breaks_between(cid, day, day, sid), bool(lv and lv["half_day"])
    worked = days.worked_time(sh, tm, ins, outs, breaks, until=t, half_day=half_day)["worked"]
    need = hm(tm["need_sec"]) if sh["flexible"] else None
    return status, [*notes, tr("ck.worked", h=hm(worked), need=need, short=worked < tm["need_sec"])]


# ---------- the leave form (opened from "Ask for leave") ----------

LEAVE_TEXTS = {
    "year": "lp.year", "type": "lp.type", "from": "lp.from", "to": "lp.to", "half": "lp.half", "full": "lp.full", "first": "lp.first",
    "second": "lp.second", "reason": "lp.reason", "example": "lp.eg", "send": "lp.send", "close": "lp.close", "no_internet": "pg.noNet",
}


def leave_page(token: str) -> dict:
    """What the leave form shows: balances (a line per type with a yearly limit), types, the earliest day that can be asked."""
    link = valid_link(token, ("leave",))
    if not link:
        return _gone_page(token)
    company, staff = _people(link)
    if _is_paused(company):
        return _paused_page(company, staff)
    tr, today = i18n.of(staff), clock.today()
    head = {"lang": i18n.lang_of(staff), "title": tr("lp.title")}
    if company["leave_on"] == 0:  # switched off after the link was sent
        return {"state": "off", **head, "text": tr("feat.off")}
    return {"state": "open", **head, "name": staff["name"], "company": company["name"],
            "balances": [tr("lp.left", t=name, left=b["left"], allowed=b["allowed"])
                         for name, b in leave.balances(company, staff).items() if b["allowed"] is not None],
            "types": leave.type_names(company), "today": today, "earliest": add_days(today, -7),
            "texts": {name: tr(key) for name, key in LEAVE_TEXTS.items()}}


def leave_submit(token: str, body: dict) -> dict:
    """The form was sent. The link is used up only when the request is accepted, so a mistake can be corrected (retry)."""
    link = valid_link(token, ("leave",))
    if not link:
        return _gone(token)
    with db.serial(f"person:{link['company_id']}:{link['staff_id']}"):
        if not valid_link(token, ("leave",)):
            return _gone(token)
        company, staff = _people(link)
        if _is_paused(company):
            return {"ok": False, "message": _paused_text(company, staff)}
        r = leave.request(company, staff, _as_dict(body), lambda: db.use_link(token, clock.now()))
        return r if r["ok"] or r.get("off") else {**r, "retry": True}
