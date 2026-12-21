"""Who approves a person's leave and requests (permission, correction, other), and in how many steps.

    staff           their office's approver, then the company approver (HR), the owner, the summary numbers
    branch manager  HR, then the owner        HR   the owner

The first level that has a number gets the request. Nobody ever approves their own. With two levels (companies.two_level,
"Manager → HR") the OK of an OFFICE approver for ordinary staff is only the first step: it then goes to the next level for the
final yes. A "no" at any step is final. Anyone higher up, and any Owner / HR login, may give the final answer at any step."""
import re

from app.staff_attendance import db
from app.staff_attendance.access import ROLE_NAME


def nums(s: str | None) -> list[str]:
    """ "+91 98000 00001, 98…" → the digits of every real number."""
    found = (re.sub(r"[^0-9]", "", x) for x in (s or "").split(","))
    return [n for n in found if 10 <= len(n) <= 15]


def chain_for(company: dict, staff: dict) -> list[list[str]]:
    levels = [company["leave_to"], company["owner_to"], company["summary_to"]]
    if staff["level"] == "hr":
        levels = levels[1:]
    elif staff["level"] != "branch_manager":
        office = db.branch(company["id"], staff["branch_id"]) if staff["branch_id"] else None
        levels = [office["leave_to"] if office else None, *levels]
    return [[n for n in nums(level) if n != staff["phone"]] for level in levels]


def steps(company: dict, staff: dict) -> dict:
    """{chain, first, second}: the places in the chain that decide (first -1 = nobody, second None = one step)."""
    chain = chain_for(company, staff)
    filled = [i for i, level in enumerate(chain) if level]
    if not filled:
        return {"chain": chain, "first": -1, "second": None}
    two = company["two_level"] and staff["level"] == "staff" and filled[0] == 0 and len(filled) > 1
    return {"chain": chain, "first": filled[0], "second": filled[1] if two else None}


def approvers_for(company: dict, staff: dict, level: int = 1) -> list[str]:
    """The numbers to send to now: level 1 = the first step, 2 = the second."""
    s = steps(company, staff)
    if s["first"] < 0:
        return []
    return s["chain"][s["second"] if level == 2 and s["second"] is not None else s["first"]]


def is_self(company: dict, staff: dict | None, *, phone: str | None = None, user: dict | None = None) -> bool:
    """Is the one deciding the person the item is about? phone: deciding on WhatsApp; user: the page / employer menu login.
    A login is the same person when it is linked to the staff record (users.staff_id) or has the same WhatsApp number."""
    if not staff:
        return False
    if phone and phone == staff["phone"]:
        return True
    u = user or (db.user_by_phone(company["id"], phone) if phone else None)
    return bool(u and ((u["staff_id"] and u["staff_id"] == staff["id"]) or (u["phone"] and u["phone"] == staff["phone"])))


def mode(company: dict, staff: dict, item: dict, *, phone: str | None = None, role: str | None = None,
         user: dict | None = None) -> str | None:
    """What this person may do with a leave / request still pending at item["level"]: "final", "first" (of two steps) or None.
    phone: deciding on WhatsApp. role: deciding on the page. user: that login (for the self check)."""
    if is_self(company, staff, phone=phone, user=user):
        return None
    s = steps(company, staff)
    second_step = item["level"] == 2
    two_step = s["second"] is not None and not second_step
    if role:  # the page already limits a branch manager to their office
        if role in ("owner", "hr"):
            return "final"
        # a branch manager decides ordinary staff only: the leave of a branch manager or HR goes to HR / the owner
        if staff["level"] != "staff":
            return None
        return "first" if two_step else None if second_step else "final"
    u = db.user_by_phone(company["id"], phone)
    if u and u["role"] in ("owner", "hr"):
        return "final"
    at = next((i for i, level in enumerate(s["chain"]) if phone in level), None)
    if at is None:
        return None
    if second_step:
        return "final" if at > s["first"] else None  # the first approver can't also give the second yes
    return "first" if two_step and at == s["first"] else "final"


def decider_name(company: dict, phone: str) -> str:
    """ "Priya (HR)" if they have a login, else their staff name or number."""
    if u := db.user_by_phone(company["id"], phone):
        return f"{u['name']} ({ROLE_NAME[u['role']]})"
    s = db.staff_by_phone(company["id"], phone)
    return s["name"] if s else f"+{phone}"


def is_approver(company: dict, phone: str) -> bool:
    """May this number approve anything for the company on WhatsApp?"""
    if db.user_by_phone(company["id"], phone):
        return True
    lists = [company["leave_to"], company["owner_to"], company["summary_to"], *(b["leave_to"] for b in db.branches(company["id"]))]
    return any(phone in nums(numbers) for numbers in lists)
