"""Messages we start ourselves (not a reply): instant alerts to the owner / manager.
WhatsApp rule: free text is allowed only within 24 hours of that person's last message to us; after that it must be an
approved template."""
import logging
import re

from app.staff_attendance import clock, db, wa

logger = logging.getLogger(__name__)


def nums(text: str | None) -> list[str]:
    """The phone numbers in "+91 98000 00000, 9198..."; anything that is not one is left out."""
    digits = (re.sub(r"[^0-9]", "", x) for x in (text or "").split(","))
    return [d for d in digits if 10 <= len(d) <= 15]


def in_window(company: dict, phone: str) -> bool:
    last = db.contact_last_msg(company["id"], phone)
    return bool(last) and clock.now() - last < 23 * 3600


def alert(company: dict, body: str) -> list[str]:
    """A suspicious check-in, a missed surprise check. Template "attendance_alert": "⚠️ Attendance alert: {{1}}" + a fixed last line."""
    if not company["alerts_on"]:
        return []
    to = nums(company["alert_to"]) or nums(company["summary_to"])
    for phone in to:
        free = in_window(company, phone)
        wa.send(company, phone, wa.text(f"⚠️ Attendance alert: {body}") if free else wa.template("attendance_alert", [body]))
    return to


def team_alert(text: str) -> None:
    """For the Anril team, not the client: only in the server's log."""
    logger.warning("attendance: %s", text)
