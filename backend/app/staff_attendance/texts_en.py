"""Every text a staff member reads, in English (i18n.py picks the language). {name} is filled in."""
# ruff: noqa: E501
from app.staff_attendance.clock import num

TEXTS: dict = {
    # buttons and greeting
    "btn.in": "Check-in",
    "btn.out": "Check-out",
    "btn.leave": "Leave",
    "btn.menu": "Menu",
    "btn.day": "My day",
    "btn.inAgain": "Check-in again",
    "btn.agree": "I agree",
    "btn.lang": "Language",
    "btn.brk": "Break",
    "btn.bkend": "End break",
    # hello: below
    "greet.done": "{hello} {name}! You are checked out for today.",
    "greet.ask": "{hello} {name}! What do you want to do?",
    "paused": "Attendance for {company} is paused for now. Please tell your manager.",
    "notStaff": "This WhatsApp number is only for {company} staff attendance. If you work here, ask your admin to add your number.",
    "media.hi": "I can only read typed words and button taps here. Send *Hi* for the menu.",

    # language and consent
    "lang.ask": "Choose your language.\nஉங்கள் மொழியைத் தேர்ந்தெடுங்கள்.",
    "lang.set": "OK, messages will be in English.",
    # consent: below
    "consent.first": "Before your first check-in, please read this and agree.",
    "consent.thanks": "Thank you! You are all set.",

    # Leave and Menu
    "leave.menu": "Leave options:",
    "leave.apply": "Apply leave",
    "leave.balance": "Leave balance",
    "leave.status": "Leave status",
    # leave.link: below
    "leave.linkBtn": "📝 Ask for leave",
    "menu.body": "Menu\nWhat would you like to see?",
    "menu.button": "Open menu",
    "menu.att": "My attendance",
    "menu.att.d": "This month, and a link to your own dashboard",
    "menu.day": "My day",
    "menu.day.d": "Today's check-in, check-out and hours",
    "menu.perm": "Permission (1-2 hrs)",
    "menu.perm.d": "Go out for an hour or two, e.g. 3 PM – 4 PM",
    "menu.fix": "Correction request",
    "menu.fix.d": "Forgot to check in or out? Ask to fix the time",
    "menu.sal": "Salary details",
    "menu.sal.d": "Your own salary, from your attendance",
    "menu.req": "Raise a request",
    "menu.req.d": "Anything else for your manager, in your words",
    "menu.rqs": "My requests",
    "menu.rqs.d": "Permission, correction and other requests: waiting / decided",
    "menu.lang": "Language",
    "menu.lang.d": "English / தமிழ்",
    "menu.boss": "Employer menu",
    "menu.boss.d": "Today · Approvals · Staff",
    "cancel.ask": "Cancel a request that is still waiting?",

    # a cancel button (20 characters): the kind, the day and (permission) the start time, so two on one day differ
    # cancel.req: below
    "cancel.pick": "Pick one",
    "cancel.leave": "Cancel {day}",

    # check-in / out link
    "qr.bad": "❌ This office code is old or not for your office. Scan the QR on your office screen again (it changes every 30 seconds).",
    "already.in": "You already checked in at {time}.",
    "already.out": "You already checked out at {time}.",
    # checkLink: below
    "checkBtn.in": "✅ Check in now",
    "checkBtn.out": "🏁 Check out now",
    # remind.out: below

    # breaks (breaks.py)
    # brk.started: below
    "brk.already": "You are on a break since {time}.",
    # brk.ended: below
    "brk.notIn": "Check in first. A break can start only while you are checked in.",
    "brk.none": "You are not on a break.",
    "brk.off": "Breaks are not marked for your shift. For a long break, check out and check in again.",

    # own information (staffinfo.py)
    # status: below
    # days: below
    "myday.head": "📅 *My day · {day}*",
    "myday.shift": "Shift: {label}",
    "myday.notIn": "Not checked in yet.",
    "mark.in": "✅ In",
    "mark.out": "🏁 Out",

    # a mark's stored status and "why flagged" words (stored in English; shown in the staff's language: markStatus / flagsText)
    "ms.present": "Present",
    "ms.late": "Late",
    "ms.field": "Field",
    "ms.offwork": "Off-day work",
    "ms.early": "Left early",
    "ms.outside": "Outside office",
    "ms.rejected": "Rejected",
    "mf.noLoc": "No location",
    "mf.weak": "Weak location (±{m} m)",
    "mf.noOffice": "No office location saved",
    "mf.far": "{d} from {office}",
    "mf.unclear": "Location not clear: {d} from {office}, GPS ±{m} m",
    "mf.wifi": "Not on office WiFi",
    "mf.sameGps": "Same GPS point as on {day}",
    "mf.qr": "Office QR not scanned",
    "mf.photo": "Photo could not be read",
    "mf.photoLost": "Photo could not be saved",
    "mf.lateOut": "Checked out after the deadline",
    "mf.outNoIn": "Check out without check in",
    "mf.forgot": "Forgot check-out",
    "mf.fix": "Correction approved by {by}",
    "mf.perm": "Permission {time} approved by {by}",
    # myday.worked: below
    # myday.status: below
    "myday.review": "🟠 Sent to your manager to check.",
    "myday.onBreak": "☕ On break since {time}",
    # myday.break: below
    "myday.ot": "Overtime: {h}",
    "menu.wk": "My week & holidays",
    "menu.wk.d": "This week's shifts, weekly offs and holidays coming up",
    "wk.head": "🗓 *My shifts · {from} – {to}*",
    "wk.off": "Weekly off",
    "wk.hol": "Holiday: {name}",
    "wk.leave": "Leave ({type})",
    "wk.today": "(today)",
    "att.head": "📊 *My attendance · {month}* (up to {up_to})",
    "att.none": "Nothing yet this month.",
    "att.ontime": "✅ On time",
    "att.late": "⏰ Late",
    "att.leave": "📝 Leave",
    "att.absent": "❌ Absent",
    "att.offwork": "💼 Worked on an off day",
    "att.off": "🏖 Weekly off / holiday",
    "att.worked": "⏱ Worked: {h}",
    "att.last": "*Last days*",
    "hol.head": "🎉 *Holiday list*",
    "hol.none": "No holidays coming up. Your company has not added any yet.",
    "sal.head": "💰 *Salary details*",
    "sal.notSet": "Your salary is not set up in the attendance system yet. Please ask HR.",
    "sal.off": "Salary details are not shown on WhatsApp in your company. Please ask HR.",
    "sal.upTo": " (up to {day})",
    "sal.days": "Paid days: {paid} · Not paid: {not_paid}",
    "sal.ot": "Overtime: {h} = {amt}",
    "sal.extra": "Extra pay (off day / holiday work): {amt}",
    "sal.soFar": "Earned so far (estimate)",
    "sal.total": "Salary (final)",
    "sal.notFinal": "*{month}*: not finalised yet. It shows here once HR finalises the month.",
    "sal.note": "_Worked out from your attendance. The final amount comes from HR._",

    # request conversations (flows.py)
    "fl.cancel": "Cancel",
    "fl.today": "Today",
    "fl.tomorrow": "Tomorrow",
    "fl.yesterday": "Yesterday",
    "fl.another": "Another day",
    "fl.skip": "Skip",
    "fl.btn.in": "Check-in time",
    "fl.btn.out": "Check-out time",
    "fl.btn.both": "Both",
    "fl.timeHelp": "Type it like *3 pm - 4 pm* or *15:00 - 16:30*.",
    "fl.perm.start": "⏱ *Permission* (at most {max})\nWhich day?",
    "fl.fix.start": "✏️ *Correction request* (forgot to check in or out)\nWhich day?",
    "fl.other.start": "📝 *Raise a request*\nType your request in one message for your manager.\ne.g. \"Need a salary advance\" or \"Please change my shift to 10 AM\".\n\nType *cancel* to stop.",
    "fl.noIn": "On {day} you have no check-in.",
    # fl.has: below
    "fl.perm.range": "Permission can be asked for today or up to 30 days ahead. Type another date, e.g. 28 Nov.",
    "fl.perm.time": "{day}: from what time to what time?\n{help}",
    "fl.fix.range": "A correction can be asked for today or up to 7 days back. Type another date, e.g. 28 Nov.",
    "fl.fix.what": "{marks}\nWhat should be fixed?",
    "fl.failed": "❌ {msg}\n\nOpen the Menu to try again.",
    "fl.typeDate": "Type the date, e.g. *28 Nov* or *28/11*.",
    "fl.tapDay": "Please tap a day, or type the date, e.g. *28 Nov*.",
    "fl.badDate": "I could not read that date. Type it like *28 Nov* or *28/11*.",
    "fl.ampm": "Is that morning or evening? Please add AM or PM.\n{help}",
    "fl.badTime": "I could not read that time.\n{help}",
    "fl.toAfter": "The \"to\" time must be after the \"from\" time.\n{help}",
    "fl.tooLong": "Permission can be at most {max} (you asked for {asked}). Type a shorter time, or ask for half-day leave from the Leave button.",
    "fl.perm.reason": "{day}, {from} – {to}.\nWhat is it for? Type a few words (e.g. Bank work), or tap Skip.",
    "fl.fewWords": "Type a few words, or tap Skip.",
    "fl.fix.tapWhat": "Please tap Check-in time, Check-out time or Both.",
    # fl.fix.typeTime: below
    "fl.fix.ampm": "Is that morning or evening? Please add AM or PM, e.g. *9:02 am*.",
    "fl.fix.badTime": "I could not read that time. Type it like *{ex}*.",
    "fl.fix.nowOut": "Check-in {time}. Now type your check-out time, e.g. *6:30 pm*.",
    "fl.fix.why": "Why? Type a few words, e.g. *Forgot to check in* or *Phone battery died*.",
    "fl.fix.needWhy": "Please type why, e.g. *Forgot to check in*.",
    "fl.other.empty": "Type your request in one message, or type *cancel*.",
    "fl.stopped": "OK, stopped. Nothing was sent.\nSend Hi for the menu.",

    # leave (leave.py)
    # half: below
    "lv.pickType": "Please pick a leave type from the list.",
    "lv.pickDates": "Please pick the dates again (To must be on or after From).",
    "lv.tooOld": "Leave can be asked up to 7 days back only. Please talk to your manager.",
    "lv.tooLong": "Leave can be at most 60 days at a time.",
    "lv.overlap": "You already have leave asked or approved on these dates. Check \"Leave status\".",
    "lv.noDays": "Those dates are all weekly offs or holidays, so no leave is needed.",
    "link.used": "This link was already used. Send Hi on WhatsApp for a new one.",
    # lv.sent: below
    # lv.first: below
    # lv.decided: below
    "bal.head": "📊 *Leave balance · {year}*",
    # bal.line: below
    # bal.taken: below
    "bal.none": "No leave taken this year. Your company has not set yearly leave numbers.",
    "st.head": "📋 *Leave status · {name}*",
    "st.waiting": "⏳ Waiting for approval:",
    "st.step": " (first OK by {by}, waiting for the final OK)",
    "st.nothing": "⏳ Nothing waiting for approval.",
    "st.upcoming": "✅ Approved, coming up:",
    "st.recent": "🗂 Last 30 days:",
    "st.approved": "approved",
    "st.rejected": "not approved",
    "st.cancelled": "cancelled",
    "st.pending": "waiting",
    "lv.notFound": "Leave not found.",
    "lv.cantCancel": "This leave is already {status}, so it can't be cancelled here. Please tell your manager.",
    "cancelled": "Cancelled: {what}.",
    "lv.adminCancelled": "❌ Your leave was cancelled: {what}. By {by}. Reason: {reason}",

    # requests (requests.py)
    # kind: below
    "rq.unknown": "Unknown request.",
    "rq.date": "Please pick the date again.",
    "rq.times": "Please pick the times again.",
    "rq.perm.range": "Permission can be asked for today or up to 30 days ahead.",
    "rq.perm.fromTo": "Pick a From and a To time (To after From).",
    "rq.perm.max": "Permission can be at most {max}. For longer, ask for leave (half day).",
    "rq.perm.dup": "You already asked for permission at that time.",
    "rq.fix.range": "A correction can be asked for today or up to 7 days back.",
    "rq.fix.none": "Give the check-in time, the check-out time, or both.",
    "rq.fix.order": "The check-out time must be after the check-in time.",
    "rq.fix.why": "Please write why (e.g. \"Forgot to check in\").",
    "rq.fix.future": "That time has not come yet.",
    "rq.fix.noIn": "There is no check-in on {day}. Ask for both times (check-in and check-out).",
    "rq.fix.dup": "You already asked for a correction on {day}. Wait for your manager, or cancel it in \"My requests\".",
    "rq.other.empty": "Please write your request.",
    # rq.sent: below
    "rq.first": "👍 {by} approved your {label}. It now needs the final OK from HR.",
    "rq.no": "❌ Not approved: {label}. By {by}.",
    "rq.yes": "✅ Approved: {label}. By {by}.{what}",
    "rq.yes.perm": "\nNo late or left-early mark for that time, and no surprise check.",
    "rq.yes.fix": "\nYour attendance for {day} is updated.",
    "rq.notFound": "Request not found.",
    "rq.cantCancel": "This request is already {status}. Please tell your manager.",
    "rqs.head": "📋 *My requests*",
    "rqs.waiting": "⏳ Waiting:",
    "rqs.first": " (first OK by {by})",
    "rqs.nothing": "⏳ Nothing waiting.",

    # check-in page and result (checkin.py)
    "pg.expired.title": "Link expired",
    "pg.expired.h": "⏱ This link has expired",
    "pg.used.h": "✅ This link was already used",
    "pg.expired.p": "Go back to WhatsApp and send <b>Hi</b> to get a new one.",
    "pg.quick": "Quick check",
    "pg.in": "Check in",
    "pg.out": "Check out",
    "pg.wifi": " · stay on the office WiFi",
    "pg.take": "📸 Take selfie",
    "pg.retake": "Retake",
    "pg.locating": "📍 Getting your location…",
    "pg.confirm": "Confirm I am in the office",
    "pg.camera": "Please allow the camera for this page, then open the link again.",
    "pg.found": "📍 Location found (±{m} m)",
    "pg.finding": "📍 Finding your location… ±{m} m (reading {n} of {of})",
    "pg.again": "↻ Read location again",

    # the checklist on the check-in page (video-3): what the page can tell before sending; the server decides on send
    "pg.k.office": "Inside office: checking…",
    "pg.k.loc": "Location: finding…",
    "pg.k.locOk": "Location found (±{m} m)",
    "pg.k.inside": "Inside office ({radius} m) · {dist}",
    "pg.k.unsure": "Office: not clear ({dist} away, GPS ±{acc} m). You can still send; your manager will check it.",
    "pg.k.outside": "Outside office: {dist} from {office}. You can still send; your manager will check it.",
    "pg.k.outsideNo": "Outside office: {dist} from {office}. A check-in from here will not be accepted.",
    "pg.k.noOffice": "No office location saved. Your manager will check it.",
    "pg.k.netOk": "Office internet · Match",
    "pg.k.netBad": "Not on office internet. Join the office WiFi and reload this page (you can still send; it goes to your manager).",
    "pg.k.link": "Fresh link · OK (send by {time})",
    "pg.k.selfie": "Selfie: take it below",
    "pg.k.selfieOk": "Selfie taken",
    "pg.k.note": "The final check is done when you send.",
    "pg.allowLoc": "📍 Please allow location for this page (phone Settings › Location), then open the link again.",
    "pg.sending": "Sending…",
    "pg.close": "You can close this page. The same message is on WhatsApp.",
    "pg.noNet": "No internet. Please try again.",
    "ck.expired": "This link has expired or was already used. Send Hi on WhatsApp for a new one.",
    "ck.expired2": "This link has expired. Send Hi on WhatsApp for a new one.",
    "ck.noSelfie": "Selfie missing. Take the selfie, then press the button again.",
    "ck.refused": "❌ Check-in not accepted. You are {dist} away from {office}. Go to the office and send Hi again. If this is wrong, tell your manager.",
    # ck.late: below
    "ck.early": "Left {min} minutes before shift end ({time}).",
    # ck.worked: below
    # ck.done: below
    "ck.ontime": "On time. Have a good day!",
    "ck.goodday": "Have a good day!",
    "lp.title": "Ask for leave",
    "lp.year": "This year",
    "lp.left": "{t}: {left} of {allowed} left",
    "lp.type": "Type",
    "lp.from": "From",
    "lp.to": "To",
    "lp.half": "Half day (only when From and To are the same day)",
    "lp.full": "No, full day(s)",
    "lp.first": "First half off (come in after the break)",
    "lp.second": "Second half off (leave at the break)",
    "lp.reason": "Reason",
    "lp.eg": "e.g. fever",
    "lp.send": "Send request",
    "lp.close": "You can close this page.",

    # surprise checks (surprise.py)
    "sp.ask": "⏰ Quick check\nConfirm you are in the office within {min} minutes.",
    "sp.btn": "Confirm now",
    "sp.missed": "⏰ You did not answer the quick check sent at {time}. Your manager has been told.",
    "sp.closed": "This quick check is already closed.",
    "sp.ok": "✅ Confirmed {time} · In office",
    "sp.bad": "🟠 Quick check {time}: {problems}. Sent to your manager.",
    "sp.noLoc": "no location",
    "sp.far": "{dist} from {office}",
    "sp.noWifi": "not on office WiFi",

    # month calendar + day details (calendar.py: the panel in English, the staff's own dashboard in their language)
    "cal.wd": "Mon,Tue,Wed,Thu,Fri,Sat,Sun",
    "cal.prev": "‹ Previous",
    "cal.next": "Next ›",
    "cal.present": "Present",
    "cal.late": "Late",
    "cal.absent": "Absent",
    "cal.leave": "Leave",
    "cal.off": "Weekly off",
    "cal.holiday": "Holiday",
    "cal.flag": "Flagged (red edge)",
    "cal.offwork": "Worked on an off day",
    "cal.k.present": "P",
    "cal.k.late": "L",
    "cal.k.absent": "A",
    "cal.k.leave": "LV",
    "cal.k.off": "W",
    "cal.k.holiday": "H",
    "cal.k.offwork": "OW",
    "cal.k.notyet": "…",
    "day.title": "{day} · details",
    "day.pick": "Tap a day to see its details.",
    "day.status": "Status",
    "day.shift": "Shift",
    "day.in": "Check-in",
    "day.out": "Check-out",
    "day.worked": "Worked",
    "day.break": "Break",
    "day.longBreak": "Long break: {min} min",
    "day.ot": "Overtime",
    "day.short": "Short hours (need {need})",
    "day.gps": "GPS ±{m} m",
    "day.dist": "{d} from office",
    "day.map": "Map",
    "day.wifiOk": "Office internet ✓",
    "day.wifiNo": "Not office internet",
    "day.qr": "Office QR ✓",
    "day.review": "Waiting for review",
    "day.rejected": "Not accepted",
    "day.approved": "Accepted after review",
    "day.flags": "Why flagged",
    "day.leave": "Leave",
    "day.req": "Requests",
    "day.sc": "Surprise checks",
    "day.breaks": "Breaks",
    "day.marks": "Check-ins and check-outs",
    "day.none": "Nothing recorded on this day.",
    "day.future": "This day has not come yet.",
    "day.notHere": "Not working here on this day.",
    "day.selfie": "Selfie",
    "day.forgot": "Forgot check-out",
    "day.running": "still on",
    "sc.confirmed": "Confirmed",
    "sc.failed": "Failed",
    "sc.missed": "Not answered",
    "sc.sent": "Waiting for answer",
    "sc.skipped": "Not sent",
    "sc.scheduled": "Planned",
    "rs.pending": "Waiting",
    "rs.approved": "Approved",
    "rs.rejected": "Not approved",
    "rs.cancelled": "Cancelled",

    # the staff's own dashboard (staffview.py), opened from WhatsApp Menu → My attendance
    "dash.btn": "My dashboard",
    "dash.link": "📅 Your own dashboard: calendar, day details, leave{sal}. The link works {min} minutes, only once.",
    "dash.sal": ", salary",
    "dash.off": "The dashboard is switched off by your company.",
    "dash.title": "My dashboard",
    "dash.open": "Open my dashboard",
    "dash.openP": "Tap the button to open your attendance. Only you can see it.",
    "dash.ended": "Your dashboard has closed",
    "dash.endedP": "For your safety it closes after {min} minutes. Go back to WhatsApp → Menu → My attendance for a new link.",
    "dash.cal": "My calendar",
    "dash.bal": "My leave balance",
    "dash.lv": "My leave",
    "dash.rq": "My requests",
    "dash.salary": "My salary",
    "dash.apply": "Apply for leave",
    "dash.cancel": "Cancel",
    "dash.logout": "Close my dashboard",
    "dash.none": "Nothing here yet.",
    "dash.type": "Type",
    "dash.left": "Left",
    "dash.taken": "Taken",
    "dash.dates": "Dates",
    "dash.st": "Status",
    "dash.what": "What",
    "dash.lop": "Loss of pay this month: {n} day(s)",
    "dash.applyP": "Opens the leave form (the same as on WhatsApp).",
    "dash.hi": "Hi {name}",
    "dash.sub": "{company} · only you can see this page",

    # a feature the company switched off on the panel (Features ON/OFF): leave, permission, correction, requests, breaks, salary
    "feat.off": "Your company has switched this off.",
}


# ---------- wording that depends on the values ("# <key>: below") ----------

def _days(n) -> str:
    return f"{num(n)} day{'' if n == 1 else 's'}"


def _consent(name, company, selfie=False) -> str:
    return (f"👋 Welcome {name}! {company} uses this WhatsApp number for attendance.\n\n"
            "When you check in and check out, we record:\n• the time (from our server)\n• your location at that moment"
            f"{chr(10) + '• a selfie from your front camera' if selfie else ''}\n\n"
            "These are used only for attendance and are seen only by your employer. Tap *I agree* to start.")


def _check_link(kind, min, selfie=False, wifi=False, qr_ok=False, qr_mode=False) -> str:
    what = "check in" if kind == "in" else "check out"
    page = "take a selfie with the front camera and allow location" if selfie else "allow location"
    tip = (f"\n📷 Next time, scan the QR on the office screen to {what}. Without it, it goes to your manager to check."
           if qr_mode and not qr_ok else "")
    return (f"{'📷 Office code OK. ' if qr_ok else ''}Tap the button to {what}. The page will {page}."
            f"{chr(10) + '📶 Stay on the office WiFi.' if wifi else ''}{tip}\n\nThe link works for {min} minutes, only once.")


def _break_ended(time, took, total=None, many=False, allowed=None, long=False) -> str:
    return (f"✅ Break ended at {time}. This break: {took}.{f' Breaks today: {total}.' if many else ''}"
            + (f"\nThat is more than the {allowed} allowed; your manager will see it." if long else ""))


def _leave_sent(type, dates, sent, left=None, beyond=0, unpaid=False) -> str:
    return (f"📨 Leave request {'sent to your manager' if sent else 'saved; your admin will see it in the panel'}: {type}, {dates}."
            + ("" if left is None else f"\n{type} balance: {_days(left)}")
            + (f"\n⚠️ {_days(beyond)} beyond your balance will be loss of pay." if beyond else "")
            + ("\nThis leave is loss of pay." if unpaid else "") + "\nYou will get a WhatsApp when it is decided.")


def _leave_decided(ok, type, dates, by, left=None, lop=0, unpaid=False) -> str:
    return (f"{'✅ Leave approved' if ok else '❌ Leave not approved'}: {type}, {dates}. By {by}."
            + (f"\n{type} balance now: {_days(left)}" if ok and left is not None else "")
            + (f" ({_days(lop)} loss of pay)" if ok and lop else "") + ("\nThis leave is loss of pay." if ok and unpaid else ""))


def _checked(kind, time, field=False, flagged=False, outside=False, dist=None, unsure=False, wifi_bad=False) -> str:
    label = "Checked in" if kind == "in" else "Checked out"
    wifi = " You were not on the office WiFi." if wifi_bad else ""
    if unsure:
        return f"Marked ✅ ({label.lower()} at {time}), but your location wasn't clear, so it's sent to your manager.{wifi}"
    return (f"{'🟠' if flagged else '✅'} {label} at {time}{' (field)' if field else ''}."
            f"{f' You are {dist} away from the office.' if outside else ''}{wifi}{' Sent to your manager for review.' if flagged else ''}")


TEXTS |= {
    "hello": lambda part=None: f"Good {part}" if part else "Hi",
    "consent": _consent,
    "leave.link": lambda min, bal=None: "Tap the button and fill the short form (type, dates, reason)."
        f"{chr(10) + 'Your balance is shown on the form.' if bal else ''}\n\nThe link works for {min} minutes, only once.",
    "cancel.req": lambda kind, day, time=None: f"{ {'permission': 'Perm', 'correction': 'Fix', 'other': 'Request'}[kind]} {day}{f' {time}' if time else ''}",
    "checkLink": _check_link,
    "remind.out": lambda name, time, flexible=False: f"Hi {name}, "
        f"{f'your hours for today were done at {time}' if flexible else f'your shift ended at {time}'} and you have not checked out yet.",
    "brk.started": lambda time, allowed=None: f"☕ Break started at {time}.{f' Allowed: {allowed}.' if allowed else ''}\nTap *End break* when you are back.",
    "brk.ended": _break_ended,
    "status": lambda status, late_min=None: "On time" if status == "Present" else f"Late by {late_min} min" if status == "Late" else status,
    "days": lambda n: _days(n),
    "myday.worked": lambda h, of=None, still=False: f"Worked today: {h}{f' of {of}' if of else ''}{' (still checked in)' if still else ''}",
    "myday.status": lambda s, short=False: f"Status: {s}{' · short hours' if short else ''}",
    "myday.break": lambda h, long=False: f"Break: {h}{' (longer than allowed)' if long else ''}",
    "fl.has": lambda day, in_t, out_t=None: f"On {day} you have: in {in_t}{f', out {out_t}' if out_t else ', no check-out'}.",
    "fl.fix.typeTime": lambda which, day: f"Type your check-out time on {day}, e.g. *6:30 pm*." if which == "out"
        else f"Type your check-in time on {day}, e.g. *9:02 am*.",
    "half": lambda half=None: {"first": " (first half)", "second": " (second half)"}.get(half, " (half day)"),
    "lv.sent": _leave_sent,
    "lv.first": lambda by, type, dates, next=False: f"👍 {by} approved your leave ({type}, {dates}). "
        f"{'It now needs the final OK from HR.' if next else 'Waiting for the final OK.'}",
    "lv.decided": _leave_decided,
    "bal.line": lambda t, left, taken, allowed: f"• {t}: {_days(left)} left ({num(taken)} of {num(allowed)} used)",
    "bal.taken": lambda t, n, paid: f"• {t}: {_days(n)} taken{'' if paid else ' (loss of pay)'}",
    "kind": lambda kind: {"permission": "Permission", "correction": "Correction", "other": "Request"}[kind],
    "rq.sent": lambda kind, sent, when, kind_name=None: f"📨 {'Your request' if kind == 'other' else f'{kind_name} request'} "
        f"{'sent to your manager' if sent else 'saved; your admin will see it in the panel'}: {when}.\nYou will get a WhatsApp when it is decided.",
    "ck.late": lambda min, until, flexible=False: f"⏰ Late by {min} minutes ({f'come by {until}' if flexible else f'shift starts {until}'}).",
    "ck.worked": lambda h, need=None, short=False: f"Worked today: {h} of {need}{' (short hours)' if short else ''}." if need else f"Worked today: {h}.",
    "ck.done": _checked,
}
