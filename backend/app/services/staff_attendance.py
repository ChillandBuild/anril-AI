"""Staff Attendance: check-in, leave and salary for ALL of a client's staff on WhatsApp, a paid feature the Anril team
switches on per client. NOT the telecallers' attendance (Team > Attendance, caller_attendance), which it never touches.

The work is done by the attendance service (its own Render service, its own `attendance` schema in our database).
This module is Anril's side of it:
  - the per-client switch, in app_settings under 'staff_attendance' (JSON), set in the Operator Console;
  - the signed partner call that makes / changes / pauses the client's company there;
  - the one-time sign-in link the owner's page opens;
  - handing over WhatsApp messages sent to the client's attendance number (that number is attendance only: the
    messages never become leads and the AI never answers them).

Example: Kelir, switched on with the spare number 919800000001. Ravi (staff) writes "Hi" to it -> the attendance service
answers with the check-in menu. Kelir's owner clicks Staff Attendance -> signed in there as login "t-<tenant id>".
"""
import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from urllib.parse import urlencode

import httpx

from app.config import settings
from app.config_dynamic import get_setting, get_setting_strict, invalidate_cache
from app.db.supabase import get_supabase

logger = logging.getLogger(__name__)

SETTINGS_KEY = "staff_attendance"
FEATURE = "staff_attendance"          # what /team/me lists, so the menu shows the row
LINK_SECONDS = 120                    # the attendance service accepts at most 300
RETRY_DELAYS = (0, 10, 20, 30, 60, 120, 240)  # about 8 minutes, longer than a deploy of it; it handles each message id once
TOKEN_RETRY_SECONDS = 60              # after a failed token hand-over, so a hanging service can't tie up our threads
MIN_SECRET = 32
_token_wait: dict[str, float] = {}    # tenant -> when to try its token again
_running: set[asyncio.Task] = set()   # keeps the hand-over tasks alive until they are done


class AttendanceError(RuntimeError):
    """The attendance service did not do what was asked. The text is safe to show the operator."""


def ready() -> bool:
    """The server has the address and both secrets (they must differ, and be long enough for the service to accept)."""
    partner, sso = settings.anril_partner_secret or "", settings.anril_sso_secret or ""
    return bool(_base()) and len(partner) >= MIN_SECRET and len(sso) >= MIN_SECRET and partner != sso


def _base() -> str:
    url = (settings.attendance_url or "").strip().rstrip("/")
    return url if re.match(r"^(https://|http://(localhost|127\.0\.0\.1)(:|$))", url) else ""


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
    number, username = str(data.get("phone_number_id") or ""), str(data.get("owner_username") or "")
    return {
        "enabled": data.get("enabled") is True and bool(number) and bool(username) and ready(),
        "phone_number_id": number or None,
        "owner_username": username or None,
        "creds_print": str(data.get("creds_print") or ""),
    }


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
        .select("number, display_name, meta_phone_number_id, role, paused_outbound, status")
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
        elif not row.get("paused_outbound"):
            blocked = "Anril still sends on this number. Pause it on the client's Numbers page first."
        out.append({"phone_number_id": pid, "number": row.get("number"), "display_name": row.get("display_name"), "blocked": blocked})
    return out


def is_attendance_number(tenant_id: str, phone_number_id: str | None) -> bool:
    """Attendance is using this number, so Anril must not send on it or make it Main: customers' answers would go to
    attendance instead of the chats."""
    if not tenant_id or not phone_number_id:
        return False
    config = get_config(tenant_id)
    return config["enabled"] and config["phone_number_id"] == phone_number_id


def _creds(tenant_id: str) -> tuple[str, str, str]:
    """(token, waba id, a fingerprint of both). The fingerprint is stored with the switch; the token never is."""
    token = get_setting("meta_access_token", tenant_id=tenant_id) or ""
    waba = get_setting("meta_waba_id", tenant_id=tenant_id) or ""
    return token, waba, hashlib.sha256(f"{waba}.{token}".encode()).hexdigest()[:16]


def switch_on(tenant_id: str, name: str, phone_number_id: str | None, owner_whatsapp: str | None) -> dict:
    """Make (or update) the company on the attendance service, then save the switch. ValueError = the operator must fix
    something; AttendanceError = the service did not accept, nothing is saved."""
    if not ready():
        raise ValueError("Attendance is not set up on this server yet (ATTENDANCE_URL, ANRIL_PARTNER_SECRET, ANRIL_SSO_SECRET).")
    if not phone_number_id:
        raise ValueError("Pick the WhatsApp number the staff will write to.")
    row = next((n for n in numbers(tenant_id) if n["phone_number_id"] == phone_number_id), None)
    if row is None:
        raise ValueError("That number does not belong to this client.")
    if row["blocked"]:
        raise ValueError(row["blocked"])
    token, waba, fingerprint = _creds(tenant_id)
    if not token or not waba:
        raise ValueError("Connect this client's WhatsApp first: their access token or WhatsApp account is missing.")
    whatsapp = re.sub(r"\D", "", owner_whatsapp or "")
    if whatsapp and not 11 <= len(whatsapp) <= 15:
        raise ValueError("The owner's WhatsApp number needs the country code, like 919876543210.")

    old = get_config(tenant_id, strict=True)
    owner = {"name": name[:60], "username": old["owner_username"] or f"t-{tenant_id}"}  # read only when the company is made
    if whatsapp:
        owner["whatsapp"] = whatsapp
    body = {
        "anril_business_id": tenant_id, "name": name[:100], "phone_number_id": phone_number_id,
        "waba_id": waba, "wa_token": token, "owner": owner,
    }
    if not old["enabled"]:  # only on a change: the attendance seller page can pause a company too
        body["status"] = "active"
    answer = _partner_call(body)
    new = {"enabled": True, "phone_number_id": phone_number_id, "creds_print": fingerprint,
           "owner_username": answer.get("owner_username") or owner["username"]}
    _save_config(tenant_id, new)
    return new


def switch_off(tenant_id: str) -> dict:
    """Pause the company (nothing is deleted there), then save. If the service can't be told, the switch stays on:
    otherwise it would keep messaging the staff while Anril says it is off."""
    old = get_config(tenant_id, strict=True)
    if old["enabled"]:
        _partner_call({"anril_business_id": tenant_id, "status": "suspended"})
    new = {**old, "enabled": False}
    _save_config(tenant_id, new)
    return new


def client_status_changed(tenant_id: str, status: str) -> bool:
    """The client was suspended (or let back in) in Anril: attendance follows. It must not block that, so a failure is
    returned as False for the console to show."""
    try:
        if get_config(tenant_id)["enabled"]:
            _partner_call({"anril_business_id": tenant_id, "status": status})
        return True
    except Exception:
        logger.exception("staff attendance was not told that tenant %s is now %s", tenant_id, status)
        return False


def _partner_call(body: dict, timeout: float = 20) -> dict:
    """POST /api/partner/companies, signed over the exact bytes sent. Upsert by anril_business_id, so it is safe to repeat."""
    raw = json.dumps(body, separators=(",", ":")).encode()
    ts = str(int(time.time()))
    signature = hmac.new((settings.anril_partner_secret or "").encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    try:
        res = httpx.post(
            f"{_base()}/api/partner/companies", content=raw, timeout=timeout,
            headers={"Content-Type": "application/json", "X-Anril-Timestamp": ts, "X-Anril-Signature": signature},
        )
    except httpx.HTTPError as e:
        logger.warning("attendance partner call failed: %s", type(e).__name__)
        raise AttendanceError("The attendance service did not answer. Please try again.") from e
    try:
        answer = res.json()
    except ValueError:
        answer = {}
    if not isinstance(answer, dict):
        answer = {}
    if res.status_code not in (200, 201):
        reason = str(answer.get("error") or "")[:200]
        logger.warning("attendance partner call refused: HTTP %s %s", res.status_code, reason)
        raise AttendanceError(f"The attendance service said no ({res.status_code}). {reason}".strip())
    return answer


def sync_token(tenant_id: str) -> None:
    """Pass on the client's WhatsApp token when it changed. Several places save it, so the change is noticed here, on use."""
    try:
        config = get_config(tenant_id)
        if not config["enabled"]:
            return
        token, waba, fingerprint = _creds(tenant_id)
        if not token or not waba or fingerprint == config["creds_print"] or time.monotonic() < _token_wait.get(tenant_id, 0):
            return
        _token_wait[tenant_id] = time.monotonic() + TOKEN_RETRY_SECONDS
        _partner_call({"anril_business_id": tenant_id, "wa_token": token, "waba_id": waba}, timeout=5)
        invalidate_cache(SETTINGS_KEY)
        now = get_config(tenant_id, strict=True)
        if now == config:  # the operator changed the switch meanwhile: never put the old one back
            _save_config(tenant_id, {**config, "creds_print": fingerprint})
        _token_wait.pop(tenant_id, None)
    except Exception:
        logger.exception("staff attendance did not get tenant %s's new WhatsApp token; trying again on next use", tenant_id)


# ---------- the owner's page ----------

def can_open(ctx: dict) -> bool:
    """The client's own owner. Never Anril staff looking in: they would be signed in there as the owner."""
    return ctx.get("role") == "owner" and not ctx.get("acting_admin")


def with_feature(features: list[str], ctx: dict) -> list[str]:
    """/team/me's feature list plus "staff_attendance" for the owner of a client that has it. Display only: the link
    route checks again."""
    out = [f for f in features if f != FEATURE]
    try:
        if can_open(ctx) and get_config(ctx["tenant_id"])["enabled"]:
            out.append(FEATURE)
    except Exception:
        logger.warning("staff_attendance switch unreadable for /team/me, tenant %s", ctx.get("tenant_id"), exc_info=True)
    return out


def sign_in_link(username: str, tenant_id: str) -> str:
    """A one-time link that opens the attendance panel signed in as `username`. The service refuses it unless that login
    belongs to this tenant's company, so even a wrong stored username can't open another client's."""
    exp, nonce = int(time.time()) + LINK_SECONDS, secrets.token_urlsafe(12)
    signature = hmac.new((settings.anril_sso_secret or "").encode(), f"{username}.{exp}.{nonce}.{tenant_id}".encode(), hashlib.sha256).hexdigest()
    return f"{_base()}/sso?" + urlencode({"u": username, "exp": exp, "n": nonce, "b": tenant_id, "sig": signature})


# ---------- WhatsApp messages ----------

def take(payload: dict, tenant_id: str) -> tuple[bool, dict]:
    """(True, the payload without them) when it holds messages for this client's attendance number, else (False, payload).
    Call it only after Meta's signature was checked for tenant_id."""
    try:
        config = get_config(tenant_id)
        if not config["enabled"]:
            return False, payload
        if config["phone_number_id"] == get_setting("meta_phone_number_id", tenant_id=tenant_id):
            # It became the client's main number (WhatsApp was connected again): customers write to it, never lose them.
            logger.error("tenant %s's attendance number is now their main number; its messages stay in Anril", tenant_id)
            return False, payload

        def ours(change: dict) -> bool:
            if change.get("field") != "messages":
                return False
            return (change["value"].get("metadata") or {}).get("phone_number_id") == config["phone_number_id"]

        taken, entries = False, []
        for entry in payload["entry"]:
            rest = [c for c in entry["changes"] if not ours(c)]
            taken = taken or len(rest) != len(entry["changes"])
            entries.append({**entry, "changes": rest})
        return (True, {**payload, "entry": entries}) if taken else (False, payload)
    except (KeyError, TypeError, AttributeError):  # an odd body: the normal handling deals with it
        return False, payload


def hand_over(raw: bytes, signature: str, tenant_id: str) -> None:
    """Start forward() on its own: the other messages in the same body never wait for its retries, and can't stop it."""
    task = asyncio.get_running_loop().create_task(forward(raw, signature, tenant_id))
    _running.add(task)
    task.add_done_callback(_running.discard)


async def forward(raw: bytes, signature: str, tenant_id: str) -> bool:
    """Hand Meta's body over byte for byte with Meta's own signature (the service checks it again)."""
    await asyncio.to_thread(sync_token, tenant_id)
    async with httpx.AsyncClient(timeout=10) as client:
        for delay in RETRY_DELAYS:
            if delay:
                await asyncio.sleep(delay)
            try:
                res = await client.post(f"{_base()}/webhook", content=raw,
                                        headers={"Content-Type": "application/json", "X-Hub-Signature-256": signature})
            except httpx.HTTPError as e:
                logger.warning("attendance forward failed for tenant %s: %s", tenant_id, type(e).__name__)
                continue
            if res.status_code == 200:
                return True
            if res.status_code == 401:  # its META_APP_SECRET differs from ours: trying again can't help
                logger.error("attendance refused the signature of tenant %s's message; not retrying", tenant_id)
                return False
            logger.warning("attendance forward for tenant %s: HTTP %s", tenant_id, res.status_code)
    logger.error("attendance forward for tenant %s gave up after %d tries", tenant_id, len(RETRY_DELAYS))
    return False
