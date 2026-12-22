"""The five WhatsApp templates attendance needs outside WhatsApp's 24-hour window. The words are here; they are sent to Meta
only when somebody presses Send on Templates > Set up templates (services/template_setup.py), never by themselves. Category
Utility, language "en" (wa.template sends "en"). Once a day Meta's review is read back into companies.templates_status.
Tamil speakers get the same ones: the welcome's Language button switches everything after it."""
import json
import logging

import httpx

from app.config_dynamic import get_setting
from app.staff_attendance import clock, db, wa

logger = logging.getLogger(__name__)


# {name: {name, body, examples, buttons?}}: the shape Set up templates reads. Meta refuses a body with few words for its blanks
# (attendance_summary, 22 Dec 2026: 8 words for 4): keep more than two words for each.
SPECS: dict[str, dict] = {spec["name"]: spec for spec in (
    {"name": "staff_welcome",  # sent when someone is added (welcome.py); the buttons' payloads are ok:agree and lang
     "body": "👋 Welcome {{1}}!\n{{2}} uses this WhatsApp number for staff attendance. When you check in and check out, we record the "
             "time, your location and, if your company uses it, a selfie. These are used only for attendance.\n"
             "Tap I agree to start, or Language to choose Tamil.",
     "examples": ["Meena", "ABC Company"], "buttons": ["I agree", "Language"]},
    {"name": "leave_request",
     "body": "📝 Leave request\nName: {{1}}\nType: {{2}}\nDates: {{3}}\nReason: {{4}}\nBalance: {{5}}\nTap Approve or Reject below.",
     "examples": ["Kavi", "Sick leave", "26 Nov – 27 Nov (2 days)", "fever", "Sick leave: 12 days left"],
     "buttons": ["Approve", "Reject"]},
    {"name": "leave_update", "body": "Leave update: {{1}}\nSend Hi for the menu.",
     "examples": ["✅ Leave approved: Sick leave, 26 Nov – 27 Nov. By Mani."]},
    {"name": "attendance_alert", "body": "⚠️ Attendance alert: {{1}}\nOpen Staff Attendance in Anril for details.",
     "examples": ["Suresh: 3.1 km from Main office at check-in (09:31 AM). Rejected."]},
    {"name": "attendance_summary",
     "body": "*Staff attendance for {{1}}, {{2}}*\nHere is your team's summary: {{3}}\nOpen the full list in Anril: {{4}}\n"
             "This message was sent by your staff attendance system.",
     "examples": ["ABC Company", "Mon 23/11 morning", "3 of 4 checked in · Late: Divya 09:55 AM",
                  "https://www.anrilaitech.com/dashboard/staff-attendance"]},
)}
WORDS_MAX = 300  # a template's own words, as the client may edit them: names, reasons and lists fill the rest of Meta's 1,024
# Exists at Meta, whatever the review says.
AT_META = {"APPROVED", "PENDING", "IN_REVIEW", "EXISTS", "REJECTED", "PAUSED", "DISABLED", "IN_APPEAL", "PENDING_DELETION",
           "LIMIT_EXCEEDED", "FLAGGED"}
LABEL = {
    "APPROVED": "Approved", "PENDING": "Pending", "IN_REVIEW": "Pending", "EXISTS": "Made (status not read yet)", "REJECTED": "Rejected",
    "PAUSED": "Paused", "DISABLED": "Disabled", "IN_APPEAL": "Appealed", "PENDING_DELETION": "Being deleted",
    "LIMIT_EXCEEDED": "Limit exceeded", "FLAGGED": "Flagged", "NOT_FOUND": "Missing at Meta",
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


def sent(tenant_id: str, names: list[str]) -> None:
    """Just sent for review from Set up templates: waiting, until the daily check reads Meta's answer."""
    company = db.company_by_tenant(tenant_id)
    if company:
        reasons = {n: why for n, why in json.loads(company["templates_reasons"] or "{}").items() if n not in names}
        db.set_templates_status(company["id"], status_of(company) | {n: "PENDING" for n in names if n in SPECS}, reasons)


def sync(cid: int) -> None:
    """Read Meta's review of our five back. One that Meta no longer has = NOT_FOUND."""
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
            seen |= {t["name"]: t for t in answer.get("data") or [] if t.get("name") in SPECS and t.get("language", "en") == "en"}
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
    """Once a day (the first job run of the India day), every active company: read the review. Sends nothing to Meta."""
    if not db.kv_claim("templates_day", clock.ist(clock.now() if t is None else t)["day"]):
        return
    for company in db.companies():
        if company["status"] == "suspended":
            continue
        try:
            sync(company["id"])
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
            "label": "Not sent to WhatsApp yet" if not s else f"Not sent: {s.removeprefix('error: ')}" if error else LABEL.get(s, s),
            "state": "ok" if s == "APPROVED" else "bad" if error or s in ("REJECTED", "DISABLED", "NOT_FOUND") else "wait",
        }
    return [one(n) for n in SPECS]
