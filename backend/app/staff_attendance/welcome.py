"""Welcome + consent. Someone who is added (Staff page, employer's WhatsApp, Excel import) gets a message that says what is
recorded: the time, their location at check-in / check-out and (when the company uses it) a selfie, with "I agree" and
"Language" buttons. Until they agree the bot answers everything with this message, so nothing is recorded without consent.
We write first, so outside the 24-hour window it must be the approved template "staff_welcome" (templates.py). When that
fails (not approved yet, bad number, paused company) it is recorded as "failed" and the owner asks them to say Hi: their
first Hi shows the same message as free text."""
import logging

from app.staff_attendance import audit, clock, db, i18n, wa

logger = logging.getLogger(__name__)

AGREE, LANG = "ok:agree", "lang"  # button ids, also the template's quick-reply payloads: never rename
WINDOW_SEC = 23 * 3600
STUCK_SEC = 10 * 60


def _who(staff: dict) -> str:
    return f"{staff['name']} ({wa.show_phone(staff['phone'])})"


def consent_message(company: dict, staff: dict, preface: str = "") -> dict:
    """As free text (inside the 24-hour window), in the person's language."""
    tr = i18n.of(staff)
    body = tr("consent", name=staff["name"], company=company["name"], selfie=bool(company["selfie_on"]))
    return wa.buttons(f"{preface}\n\n{body}" if preface else body,
                      [{"id": AGREE, "title": tr("btn.agree")}, {"id": LANG, "title": tr("btn.lang")}])


def send(company: dict, staff: dict, by: str) -> str:
    """→ "sent" | "failed". by = who added them (for the change log)."""
    cid, now = company["id"], clock.now()
    db.set_staff(cid, staff["id"], {"welcome": "sending", "welcome_at": now})
    in_window = staff["last_msg_at"] and now - staff["last_msg_at"] < WINDOW_SEC
    message = (consent_message(company, staff) if in_window
               else wa.template("staff_welcome", [staff["name"], company["name"]], "en", [AGREE, LANG]))
    try:
        ok = wa.send(company, staff["phone"], message)
    except Exception:  # the person is saved already: whoever added them must hear that, not an error
        logger.exception("attendance: welcome not sent, company %s staff %s", cid, staff["id"])
        ok = False
    status = "sent" if ok else "failed"
    db.set_staff(cid, staff["id"], {"welcome": status, "welcome_at": clock.now()})
    how = "consent message" if in_window else "template staff_welcome"
    audit.log(cid, by, "Welcome sent" if ok else "Welcome not sent", _who(staff), "",
              how if ok else "not delivered: the owner asks them to say Hi")
    return status


def send_all(company: dict, people: list[dict], by: str) -> None:
    """After a big import, in the background: 500 messages take minutes, too long for the page to wait."""
    for staff in people:
        send(company, staff, by)


def fail_stuck(t: int | None = None) -> int:
    """Welcomes left at "sending" for over 10 minutes (the server stopped in the middle of a big import) become "failed", so
    the Staff page offers "Send welcome" again. → how many"""
    t = clock.now() if t is None else t
    stuck = db.stuck_welcomes(t - STUCK_SEC)
    for s in stuck:
        db.set_staff(s["company_id"], s["id"], {"welcome": "failed", "welcome_at": t})
        audit.log(s["company_id"], "System", "Welcome not sent", _who(s), "sending",
                  "failed: the server restarted before it went (Send welcome again)")
    return len(stuck)


def agree(company: dict, staff: dict) -> bool:
    """They tapped "I agree" (or typed it). Language not picked yet = they read it in English."""
    cid = company["id"]
    if not staff["lang"]:
        db.set_staff(cid, staff["id"], {"lang": "en"})
        staff["lang"] = "en"
    if staff["consent_at"]:
        return False
    staff["consent_at"] = clock.now()
    db.set_staff(cid, staff["id"], {"consent_at": staff["consent_at"]})
    audit.log(cid, staff["name"], "Consent given", _who(staff), "",
              f"I agree (selfie, location, times) · language {i18n.LANGS[staff['lang']]}")
    return True


def set_lang(company: dict, staff: dict, lang: str) -> None:
    before, staff["lang"] = staff["lang"], lang
    if lang not in i18n.LANGS or before == lang:
        return
    db.set_staff(company["id"], staff["id"], {"lang": lang})
    audit.log(company["id"], staff["name"], "Language changed", _who(staff),
              i18n.LANGS[before] if before else "not picked", i18n.LANGS[lang])


def lang_picker() -> dict:
    """The question is in both languages: they may not read English."""
    return wa.buttons(i18n.t("en", "lang.ask"), [{"id": f"lang:{code}", "title": name} for code, name in i18n.LANGS.items()])


def status_line(s: dict) -> dict:
    """For the Staff page: one line about where this person is."""
    if s["consent_at"]:
        return {"ok": True, "text": "Agreed"}
    return {"ok": False, "text": {
        "failed": "Welcome not sent: ask them to say Hi", "sent": "Welcome sent, not agreed yet", "sending": "Welcome being sent",
    }.get(s["welcome"], "Not agreed yet (asked on their first Hi)")}
