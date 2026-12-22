"""Staff Attendance: check-in, leave and salary for ALL of a client's staff on WhatsApp, a paid feature the Anril team
switches on per client. NOT the telecallers' attendance (Team > Attendance, caller_attendance), which it never touches.

The feature itself is the package app/staff_attendance (its own `attendance` schema in our database). This module joins
it to the rest of Anril:
  - the per-client switch, in app_settings under 'staff_attendance' (JSON), set in the Operator Console;
  - who may open the page: the client's owner, and team members the owner made HR or Branch manager there;
  - taking WhatsApp messages sent to the client's attendance number out of the webhook (that number is attendance only:
    they never become leads and the AI never answers them).

Example: Kelir, switched on with the spare number 919800000001. Ravi (staff) writes "Hi" to it and gets the check-in menu.
Kelir's owner clicks Staff Attendance and sees who is in."""
import json
import logging
import re

from app.config_dynamic import get_setting, get_setting_strict, invalidate_cache
from app.db.supabase import get_supabase
from app.services.number_health import is_meta_connected
from app.staff_attendance import access, audit, db, pg, templates

logger = logging.getLogger(__name__)

SETTINGS_KEY = "staff_attendance"
FEATURE = "staff_attendance"  # what /team/me lists, so the menu shows the row
BY = "Anril"                  # who the client's own change log names


def ready() -> bool:
    """This server can reach the attendance tables (DATABASE_URL)."""
    return pg.configured()


# ---------- the switch ----------

def get_config(tenant_id: str, strict: bool = False) -> dict:
    """This client's switch. Missing or broken = off. strict: a failed database read raises instead of looking like off."""
    read = get_setting_strict if strict else get_setting
    try:
        data = json.loads(read(SETTINGS_KEY, tenant_id=tenant_id) or "{}")
    except (TypeError, ValueError):
        logger.warning("staff_attendance setting is not valid JSON for tenant %s", tenant_id)
        data = {}
    if not isinstance(data, dict):
        data = {}
    number = str(data.get("phone_number_id") or "") or None
    return {"enabled": data.get("enabled") is True and number is not None and ready(), "phone_number_id": number}


def _save_config(tenant_id: str, config: dict) -> None:
    # A direct upsert, not save_setting: that one swallows a failed write and the operator would see "saved".
    get_supabase().table("app_settings").upsert(
        {"key": SETTINGS_KEY, "value": json.dumps(config), "tenant_id": tenant_id, "is_secret": False},
        on_conflict="key,tenant_id",
    ).execute()
    invalidate_cache(SETTINGS_KEY)


def numbers(tenant_id: str) -> list[dict]:
    """The client's WhatsApp numbers for the operator to pick from; `blocked` says why one can't be used."""
    rows = (
        get_supabase().table("phone_numbers")
        .select("number, display_name, meta_phone_number_id, role, paused_outbound, status, meta_status")
        .eq("tenant_id", tenant_id).execute().data or []
    )
    main = get_setting("meta_phone_number_id", tenant_id=tenant_id)
    out = []
    for row in rows:
        pid = str(row.get("meta_phone_number_id") or "")
        if not pid or row.get("status") == "archived":
            continue
        blocked = None
        if row.get("role") == "primary" or pid == main:  # role marks the main number, is_primary does not
            blocked = "This is the client's main number: customers write to it. Attendance needs a number of its own."
        elif not is_meta_connected(row):
            blocked = "Meta does not show this number as connected. Sync the client's numbers, or connect it first."
        elif not row.get("paused_outbound"):
            blocked = "Anril still sends on this number. Pause it on the client's Numbers page first."
        out.append({"phone_number_id": pid, "number": row.get("number"), "display_name": row.get("display_name"), "blocked": blocked})
    return out


def _live_number(tenant_id: str, from_webhook: bool = False) -> str | None:
    """The number attendance answers on now, or None. Not when it became the client's main number (WhatsApp connected
    again): customers write to it, so Anril keeps its messages and sends and answers on it as on any main number."""
    config = get_config(tenant_id)
    if not config["enabled"]:
        return None
    if config["phone_number_id"] == get_setting("meta_phone_number_id", tenant_id=tenant_id):
        if from_webhook:
            logger.error("tenant %s's attendance number is now their main number; its messages stay in Anril", tenant_id)
        return None
    return config["phone_number_id"]


def is_attendance_number(tenant_id: str, phone_number_id: str | None) -> bool:
    """Attendance is using this number, so Anril must not send on it or make it Main: customers' answers would go to
    attendance instead of the chats."""
    return bool(tenant_id and phone_number_id) and _live_number(tenant_id) == phone_number_id


def switch_on(tenant_id: str, name: str, phone_number_id: str | None, owner_whatsapp: str | None) -> dict:
    """Make the client's company (or wake it up again), then save the switch. ValueError = the operator must fix something."""
    if not ready():
        raise ValueError("Attendance can't run on this server yet: DATABASE_URL is not set.")
    if not phone_number_id:
        raise ValueError("Pick the WhatsApp number the staff will write to.")
    row = next((n for n in numbers(tenant_id) if n["phone_number_id"] == phone_number_id), None)
    if row is None:
        raise ValueError("That number does not belong to this client.")
    if row["blocked"]:
        raise ValueError(row["blocked"])
    if not get_setting("meta_access_token", tenant_id=tenant_id) or not get_setting("meta_waba_id", tenant_id=tenant_id):
        raise ValueError("Connect this client's WhatsApp first: their access token or WhatsApp account is missing.")
    whatsapp = re.sub(r"\D", "", owner_whatsapp or "")
    if whatsapp and not 11 <= len(whatsapp) <= 15:
        raise ValueError("The owner's WhatsApp number needs the country code, like 919876543210.")

    get_config(tenant_id, strict=True)  # the settings can't be read: change nothing
    dialled = re.sub(r"\D", "", row["number"] or "")
    with db.tx(f"tenant:{tenant_id}"):
        company = db.company_by_tenant(tenant_id)
        if company is None:
            cid = db.add_company(tenant_id, name[:100], phone_number_id)
            db.add_user(cid, {"name": name[:60], "role": "owner", "phone": whatsapp})
            db.save_settings(cid, {"wa_number": dialled, "summary_to": whatsapp, "owner_to": whatsapp})
            audit.log(cid, BY, "Company created from Anril", name[:100], "", "active")
        else:
            cid = company["id"]
            new = {"name": name[:100], "phone_number_id": phone_number_id, "status": "active"}
            db.set_company(cid, new)
            db.save_settings(cid, {"wa_number": dialled})
            for field, value in new.items():
                if company[field] != value:
                    audit.log(cid, BY, f"Company {field.replace('_', ' ')} changed by Anril", company["name"], company[field], value)
    config = {"enabled": True, "phone_number_id": phone_number_id}
    _save_config(tenant_id, config)
    return {**config, "company_id": cid}


def switch_off(tenant_id: str) -> dict:
    """Pause the company (nothing is deleted), then save: its staff get no more messages."""
    old = get_config(tenant_id, strict=True)
    _set_status(tenant_id, "suspended")
    config = {**old, "enabled": False}
    _save_config(tenant_id, config)
    return config


def _set_status(tenant_id: str, status: str) -> None:
    company = db.company_by_tenant(tenant_id)
    if company and company["status"] != status:
        db.set_company(company["id"], {"status": status})
        audit.log(company["id"], BY, "Company status changed by Anril", company["name"], company["status"], status)


def client_status_changed(tenant_id: str, status: str) -> bool:
    """The client was suspended (or let back in) in Anril: attendance follows. It must not block that, so a failure is
    returned as False for the console to show."""
    try:
        if get_config(tenant_id)["enabled"]:
            _set_status(tenant_id, status)
        return True
    except Exception:
        logger.exception("staff attendance did not follow: tenant %s is now %s", tenant_id, status)
        return False


# ---------- who may open the page ----------

def _company_of(ctx: dict) -> dict | None:
    """Never for Anril staff looking in on a client: salaries, selfies and locations of the client's staff are in there."""
    if ctx.get("acting_admin") or not get_config(ctx["tenant_id"])["enabled"]:
        return None
    return db.company_by_tenant(ctx["tenant_id"])


def sign_in(ctx: dict, office: int | None = None) -> access.Ctx | None:
    """What this Anril login may do in its own client's attendance; None = nothing. office: the one an Owner / HR looks at."""
    with db.scope():
        company = _company_of(ctx)
        if company is None or company["status"] == "suspended":
            return None
        user = db.user_by_login(company["id"], ctx["user_id"])
        if ctx.get("role") == "owner" and not (user and user["active"] and user["role"] == "owner"):
            user = _owner(company, ctx["user_id"])
        if not user or not user["active"]:
            return None
        view = office if user["role"] != "branch_manager" and office and db.branch(company["id"], office) else None
        return access.Ctx(user, company, view)


def _owner(company: dict, user_id: str) -> dict:
    """The client's owner opens it for the first time: the Owner made with the switch becomes this login's."""
    with db.tx(company["id"]):
        everyone = db.users(company["id"])
        mine = next((u for u in everyone if u["anril_user_id"] == user_id), None)
        free = next((u for u in everyone if u["role"] == "owner" and u["active"] and not u["anril_user_id"]), None)
        if mine:
            db.update_user(company["id"], mine["id"], {"role": "owner", "active": 1, "branch_id": None})
        elif free:
            db.update_user(company["id"], free["id"], {"anril_user_id": user_id})
        else:
            db.add_user(company["id"], {"name": company["name"], "role": "owner", "anril_user_id": user_id})
        return db.user_by_login(company["id"], user_id)


def with_feature(features: list[str], ctx: dict) -> list[str]:
    """/team/me's feature list plus "staff_attendance" for those who may open it. Display only: every route checks again."""
    out = [f for f in features if f != FEATURE]
    try:
        if ctx.get("role") == "owner":
            allowed = not ctx.get("acting_admin") and get_config(ctx["tenant_id"])["enabled"]
        else:
            allowed = sign_in(ctx) is not None
        if allowed:
            out.append(FEATURE)
    except Exception:
        logger.warning("staff_attendance unreadable for /team/me, tenant %s", ctx.get("tenant_id"), exc_info=True)
    return out


def team(tenant_id: str) -> list[dict]:
    """The client's Anril logins, to pick who becomes HR or Branch manager: {user_id, name, role}."""
    found = (get_supabase().table("tenant_users").select("user_id, role, full_name").eq("tenant_id", tenant_id).execute().data) or []
    callers = get_supabase().table("callers").select("user_id, name").eq("tenant_id", tenant_id).execute().data or []
    names = {c["user_id"]: c["name"] for c in callers if c.get("user_id")}
    return [{"user_id": m["user_id"], "role": m["role"], "name": m.get("full_name") or names.get(m["user_id"]) or "Team member"} for m in found]


def member_removed(tenant_id: str, user_id: str) -> None:
    """Taken off the client's team in Anril: no attendance either, on WhatsApp too."""
    try:
        company = db.company_by_tenant(tenant_id) if ready() else None
        user = company and db.user_by_login(company["id"], user_id)
        if user and user["active"]:
            db.update_user(company["id"], user["id"], {"active": 0})
            audit.log(company["id"], BY, "Login switched off (removed from the team)", user["name"], "active", "off")
    except Exception:
        logger.exception("staff attendance did not switch off user %s of tenant %s", user_id, tenant_id)


def templates_sent(tenant_id: str, names: list[str]) -> None:
    """Sent to Meta from Templates > Set up templates: Attendance > Settings shows them as waiting at once."""
    if ready():
        templates.sent(tenant_id, names)


# ---------- WhatsApp messages ----------

def take(payload: dict, tenant_id: str) -> tuple[list[dict], dict]:
    """(what was written to this client's attendance number, the payload without it). Call it only after Meta's signature
    was checked for tenant_id; then give the first part to staff_attendance.inbound.handle."""
    try:
        number = _live_number(tenant_id, from_webhook=True)
        if number is None:
            return [], payload

        def ours(change: dict) -> bool:
            if change.get("field") != "messages":
                return False
            return (change["value"].get("metadata") or {}).get("phone_number_id") == number

        taken = [c["value"] for entry in payload["entry"] for c in entry["changes"] if ours(c)]
        if not taken:
            return [], payload
        return taken, {**payload, "entry": [{**e, "changes": [c for c in e["changes"] if not ours(c)]} for e in payload["entry"]]}
    except (KeyError, TypeError, AttributeError):  # an odd body: the normal handling deals with it
        return [], payload
