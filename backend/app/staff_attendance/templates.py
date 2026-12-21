"""The five WhatsApp templates attendance needs outside WhatsApp's 24-hour window, made in each client's own WhatsApp
Business Account. Category Utility, language "en" (wa.template sends "en"). Meta reviews each one; its answer is kept in
companies.templates_status. Tamil speakers get the same ones: the welcome's Language button switches everything after it."""
import json
import logging

import httpx

from app.config_dynamic import get_setting
from app.staff_attendance import clock, db, wa

logger = logging.getLogger(__name__)


def _body(text: str, *example: str) -> dict:
    return {"type": "BODY", "text": text, "example": {"body_text": [list(example)]}}


def _buttons(*titles: str) -> dict:
    return {"type": "BUTTONS", "buttons": [{"type": "QUICK_REPLY", "text": t} for t in titles]}


TEMPLATES: dict[str, list[dict]] = {
    "attendance_summary": [_body(
        "*{{1}} attendance, {{2}}*\n{{3}}\nFull list: {{4}}\nSent by the attendance system.",
        "ABC Company", "Mon 23/11 morning", "3 of 4 checked in · Late: Divya 09:55 AM", "https://www.anrilaitech.com/dashboard/staff-attendance")],
    "leave_request": [_body(
        "📝 Leave request\nName: {{1}}\nType: {{2}}\nDates: {{3}}\nReason: {{4}}\nBalance: {{5}}\nTap Approve or Reject below.",
        "Kavi", "Sick leave", "26 Nov – 27 Nov (2 days)", "fever", "Sick leave: 12 days left"), _buttons("Approve", "Reject")],
    "leave_update": [_body("Leave update: {{1}}\nSend Hi for the menu.", "✅ Leave approved: Sick leave, 26 Nov – 27 Nov. By Mani.")],
    "attendance_alert": [_body("⚠️ Attendance alert: {{1}}\nOpen Staff Attendance in Anril for details.",
                               "Suresh: 3.1 km from Main office at check-in (09:31 AM). Rejected.")],
    # sent when someone is added (welcome.py); the buttons' payloads are ok:agree and lang
    "staff_welcome": [_body(
        "👋 Welcome {{1}}!\n{{2}} uses this WhatsApp number for staff attendance. When you check in and check out, we record the "
        "time, your location and, if your company uses it, a selfie. These are used only for attendance.\n"
        "Tap I agree to start, or Language to choose Tamil.", "Meena", "ABC Company"), _buttons("I agree", "Language")],
}
# Exists at Meta, whatever the review says: never sent again. A rejected one is fixed by hand at Meta, not made anew.
AT_META = {"APPROVED", "PENDING", "IN_REVIEW", "EXISTS", "REJECTED", "PAUSED", "DISABLED", "IN_APPEAL", "PENDING_DELETION",
           "LIMIT_EXCEEDED", "FLAGGED"}
LABEL = {
    "APPROVED": "Approved", "PENDING": "Pending", "IN_REVIEW": "Pending", "EXISTS": "Made (status not read yet)", "REJECTED": "Rejected",
    "PAUSED": "Paused", "DISABLED": "Disabled", "IN_APPEAL": "Appealed", "PENDING_DELETION": "Being deleted",
    "LIMIT_EXCEEDED": "Limit exceeded", "FLAGGED": "Flagged", "NOT_FOUND": "Missing at Meta (made again soon)",
}


def _url(company: dict) -> str | None:
    waba = get_setting("meta_waba_id", tenant_id=company["tenant_id"])
    return f"{wa.GRAPH}/{waba}/message_templates" if waba else None


def _call(company: dict, method: str, url: str, **kwargs) -> tuple[bool, dict]:
    """(worked, Meta's answer) (tests replace this)."""
    res = httpx.request(method, url, headers=wa.headers(company), timeout=wa.SECONDS, **kwargs)
    try:
        answer = res.json()
    except ValueError:
        answer = {}
    return res.is_success, answer if isinstance(answer, dict) else {}


def _why(answer: dict) -> str:
    error = answer.get("error") or {}
    return str(error.get("error_user_msg") or error.get("message") or "no reason given")[:200]


def status_of(company: dict) -> dict:
    return json.loads(company["templates_status"] or "{}")


def ensure(cid: int) -> dict:
    """Make the ones that are not at Meta yet. Safe to repeat: one that already exists there counts as made."""
    company = db.company_by_id(cid)
    status, url = status_of(company), _url(company)
    if not url:
        return status
    for name, components in TEMPLATES.items():
        if status.get(name) in AT_META:
            continue
        try:
            ok, answer = _call(company, "POST", url, json={"name": name, "language": "en", "category": "UTILITY", "components": components})
            why = _why(answer)
            status[name] = (answer.get("status") or "PENDING") if ok else "EXISTS" if "already exists" in json.dumps(answer).lower() else f"error: {why}"
        except httpx.HTTPError as e:
            status[name] = f"error: {type(e).__name__}"
        if status[name].startswith("error"):
            logger.error("attendance: template %s not made for company %s: %s", name, cid, status[name])
    db.set_templates_status(cid, status)
    return status


def sync(cid: int) -> None:
    """Read Meta's review of our five back. One we made that Meta no longer has = NOT_FOUND (ensure makes it again)."""
    company = db.company_by_id(cid)
    url = _url(company)
    if not url:
        return
    try:
        seen, after = {}, None
        for _page in range(20):
            params = {"fields": "name,status,language,rejected_reason", "limit": 100} | ({"after": after} if after else {})
            ok, answer = _call(company, "GET", url, params=params)
            if not ok:
                raise ValueError(_why(answer))
            seen |= {t["name"]: t for t in answer.get("data") or [] if t.get("name") in TEMPLATES and t.get("language", "en") == "en"}
            paging = answer.get("paging") or {}
            after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
            if not after:
                break
    except (httpx.HTTPError, ValueError) as e:
        db.set_templates_check(cid, None, None, clock.now(), str(e)[:200] or type(e).__name__)
        return
    status = {n: s if s not in AT_META else "NOT_FOUND" for n, s in status_of(company).items()}
    status |= {n: str(t.get("status") or "PENDING").upper()[:40] for n, t in seen.items()}
    reasons = {n: str(t["rejected_reason"])[:200] for n, t in seen.items() if t.get("rejected_reason") not in (None, "", "NONE")}
    db.set_templates_check(cid, status, reasons, clock.now(), "")


def daily(t: int | None = None) -> None:
    """Once a day (the first job run of the India day), every active company: read the review, make what is missing."""
    if not db.kv_claim("templates_day", clock.ist(clock.now() if t is None else t)["day"]):
        return
    for company in db.companies():
        if company["status"] == "suspended":
            continue
        try:
            sync(company["id"])
            if any(s not in AT_META for s in ({n: None for n in TEMPLATES} | status_of(db.company_by_id(company["id"]))).values()):
                ensure(company["id"])
        except Exception:
            logger.exception("attendance: daily template check failed for company %s", company["id"])


def view(company: dict) -> list[dict]:
    """For the Settings page: [{name, label, state: ok | wait | bad, reason}]"""
    status, reasons = status_of(company), json.loads(company["templates_reasons"] or "{}")

    def one(name: str) -> dict:
        s = status.get(name) or ""
        error = s.startswith("error")
        return {
            "name": name, "reason": reasons.get(name, ""),
            "label": "Not made yet" if not s else f"Not made: {s.removeprefix('error: ')}" if error else LABEL.get(s, s),
            "state": "ok" if s == "APPROVED" else "bad" if error or s in ("REJECTED", "DISABLED", "NOT_FOUND") else "wait",
        }
    return [one(n) for n in TEMPLATES]
