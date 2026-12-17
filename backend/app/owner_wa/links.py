"""Which phone may act for which business.

The team writes to the business's own primary WhatsApp number. Someone whose role has "Use Anril in WhatsApp"
asks for a code in Anril, sends it from their WhatsApp to that number, then confirms the phone's last digits
back in Anril. Only that makes a link active. The role, the client's switch and the client's status are read
again on every message, so taking the permission away stops the phone at once."""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

from app.db.supabase import get_supabase

FEATURE = "owner_whatsapp"          # the tenants.enabled_features key that switches a client on
PERMISSION = "owner_whatsapp.use"   # Settings › Roles: "Use Anril in WhatsApp". The owner always has it.
LINKS, CODES = "owner_wa_links", "owner_wa_codes"
CODE_MINUTES = 10
CONFIRM_MINUTES = 30                # a phone nobody confirmed in this long is forgotten
IDLE_DAYS = 60                      # a number can be given to someone else: an unused link stops working
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"   # no 0/O, 1/I/L
CODE_LENGTH = 8
CODE_RE = re.compile(rf"^\s*connect\s+anril\s+([{_ALPHABET}]{{4}})[\s-]?([{_ALPHABET}]{{4}})\s*$", re.IGNORECASE)
CUSTOMER_QUIET = timedelta(hours=2)  # customer mode ends by itself after this long with no message


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse(value) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def digits(phone: str | None) -> str:
    return re.sub(r"\D", "", phone or "")


def _rows(result) -> list[dict]:
    return (result.data if result else None) or []


def _hash(code: str) -> str:
    return hashlib.sha256(code.upper().encode()).hexdigest()


def switched_on(db, tenant_id: str) -> bool:
    """The Anril team switched it on for this client, and the client is not suspended."""
    rows = _rows(db.table("tenants").select("status, enabled_features").eq("id", tenant_id).limit(1).execute())
    return bool(rows) and rows[0].get("status") != "suspended" and FEATURE in (rows[0].get("enabled_features") or [])


def feature_on(db, tenant_id: str) -> bool:
    """Switched on, and the business has a working primary number for its team to write to."""
    return switched_on(db, tenant_id) and primary_number(db, tenant_id) is not None


def primary_number(db, tenant_id: str) -> dict | None:
    """{"id": Meta's phone_number_id, "number": digits} of the business's active primary WhatsApp number, or None.
    The phone_numbers role column marks the primary (is_primary does not)."""
    rows = _rows(db.table("phone_numbers").select("meta_phone_number_id, number, role, status").eq("tenant_id", tenant_id)
                 .eq("role", "primary").execute())
    row = next((r for r in rows if r.get("status") == "active" and r.get("meta_phone_number_id")), None)
    return {"id": row["meta_phone_number_id"], "number": digits(row.get("number"))} if row else None


def live_number(db, tenant_id: str) -> str | None:
    """The phone_number_id the team writes to, while the feature is on. Asked for every customer message the
    business gets, so remembered for a minute, a "no" included."""
    key = ("number", str(tenant_id))
    hit = _cache.get(key)
    if hit and (now_utc() - hit[0]).total_seconds() < _CACHE_SECONDS:
        return hit[1]
    number = primary_number(db, tenant_id) if switched_on(db, tenant_id) else None
    _cache[key] = (now_utc(), number["id"] if number else None)
    return _cache[key][1]


MODE_KEY = "owner_whatsapp_mode"    # app_settings, set only by the Anril team
MODES = ("menus", "ai")             # menus: taps only, the AI is never called


def mode(db, tenant_id: str) -> str:
    """Menus or AI for this business. Not set, unknown or unreadable: menus, so the AI is never used by mistake."""
    try:
        rows = _rows(db.table("app_settings").select("value").eq("tenant_id", tenant_id).eq("key", MODE_KEY)
                     .limit(1).execute())
    except Exception:
        return "menus"
    value = str(rows[0].get("value") or "").strip().lower() if rows else ""
    return value if value in MODES else "menus"


def access(db, tenant_id: str, user_id: str) -> dict | None:
    """The person as the dashboard sees them: {"role", "permissions", "caller_id"}. None: not in this business.
    Read fresh from the database, never from the sign-in cache, so a role changed a moment ago counts."""
    from app.services.rbac import resolve_permissions
    rows = _rows(db.table("tenant_users").select("role").eq("tenant_id", tenant_id).eq("user_id", user_id)
                 .limit(1).execute())
    if not rows:
        return None
    role = rows[0].get("role") or ""
    callers = _rows(db.table("callers").select("id").eq("tenant_id", tenant_id).eq("user_id", user_id).eq("active", True)
                    .limit(1).execute()) if role == "caller" else []        # only a caller is narrowed by it
    return {"role": role, "permissions": list(resolve_permissions(db, tenant_id, user_id, role).get("permissions") or []),
            "caller_id": callers[0]["id"] if callers else None}


def may_use(db, tenant_id: str, user_id: str) -> bool:
    from app.dependencies.tenant import _has_permission
    found = access(db, tenant_id, user_id)
    return bool(found) and _has_permission(found, PERMISSION)


# ── in Anril (the signed-in owner) ────────────────────────────────────────────

def new_code(db, tenant_id: str, user_id: str) -> str:
    """A fresh code; the owner's earlier unused ones stop working."""
    db.table(CODES).delete().eq("tenant_id", tenant_id).eq("user_id", user_id).execute()
    code = "".join(secrets.choice(_ALPHABET) for _ in range(CODE_LENGTH))
    db.table(CODES).insert({
        "code_hash": _hash(code), "tenant_id": tenant_id, "user_id": user_id,
        "expires_at": (now_utc() + timedelta(minutes=CODE_MINUTES)).isoformat(),
    }).execute()
    return f"{code[:4]}-{code[4:]}"


def mine(db, tenant_id: str, user_id: str) -> dict:
    """{"active": link or None, "pending": link or None} for this owner's own login."""
    rows = _rows(db.table(LINKS).select("*").eq("tenant_id", tenant_id).eq("user_id", user_id)
                 .in_("status", ["active", "pending"]).execute())
    active = next((r for r in rows if r["status"] == "active" and not _idle(r)), None)
    pending = next((r for r in rows if r["status"] == "pending" and not _stale_pending(r)), None)
    return {"active": active, "pending": pending}


def confirm(db, tenant_id: str, user_id: str, link_id: str) -> dict | None:
    """The owner says "yes, that is my phone". Any phone connected before is dropped first."""
    pending = mine(db, tenant_id, user_id)["pending"]
    if not pending or str(pending["id"]) != str(link_id):
        return None
    now = now_utc().isoformat()
    (db.table(LINKS).update({"status": "revoked", "revoked_at": now}).eq("tenant_id", tenant_id)
     .eq("user_id", user_id).eq("status", "active").execute())
    # The phone that sent the code is this person's now: whoever in the business had it before stops using it.
    (db.table(LINKS).update({"status": "revoked", "revoked_at": now}).eq("tenant_id", tenant_id)
     .eq("wa_id", pending["wa_id"]).eq("status", "active").execute())
    rows = _rows(db.table(LINKS).update({"status": "active", "confirmed_at": now})
                 .eq("id", link_id).eq("tenant_id", tenant_id).eq("user_id", user_id).eq("status", "pending").execute())
    forget_cache()
    return rows[0] if rows else None


def reject(db, tenant_id: str, user_id: str) -> None:
    """The owner says "not my phone": the waiting phone and any unused code are forgotten."""
    db.table(CODES).delete().eq("tenant_id", tenant_id).eq("user_id", user_id).execute()
    db.table(LINKS).delete().eq("tenant_id", tenant_id).eq("user_id", user_id).eq("status", "pending").execute()


def revoke_mine(db, tenant_id: str, user_id: str) -> int:
    """Disconnect: the phone and any unused code stop working at once."""
    db.table(CODES).delete().eq("tenant_id", tenant_id).eq("user_id", user_id).execute()
    rows = _rows(db.table(LINKS).update({"status": "revoked", "revoked_at": now_utc().isoformat(), "awaiting": None})
                 .eq("tenant_id", tenant_id).eq("user_id", user_id).in_("status", ["active", "pending"]).execute())
    forget_cache()
    return len(rows)


# ── on WhatsApp (a phone) ─────────────────────────────────────────────────────

def use_code(db, text: str, wa_id: str, tenant_id: str) -> dict | None:
    """The phone that sent a good code to this business's number becomes a pending link. None for a wrong, old or
    used code, or one made for another business (which stays unused: it still works on its own number)."""
    found = CODE_RE.match(text or "")
    if not found:
        return None
    now = now_utc()
    # Used in one step, so two phones sending the same code can never both get it.
    rows = _rows(db.table(CODES).update({"used_at": now.isoformat()}).eq("code_hash", _hash("".join(found.groups())))
                 .eq("tenant_id", tenant_id).is_("used_at", "null").gt("expires_at", now.isoformat()).execute())
    if not rows:
        return None
    user_id = rows[0]["user_id"]
    if not (feature_on(db, tenant_id) and may_use(db, tenant_id, user_id)):
        return None
    db.table(LINKS).delete().eq("tenant_id", tenant_id).eq("user_id", user_id).eq("status", "pending").execute()
    made = _rows(db.table(LINKS).insert({
        "tenant_id": tenant_id, "user_id": user_id, "wa_id": wa_id, "status": "pending",
        "last_inbound_at": now.isoformat(),
    }).execute())
    return made[0] if made else None


def _idle(link: dict) -> bool:
    last = parse(link.get("last_inbound_at") or link.get("confirmed_at") or link.get("created_at"))
    return last is None or now_utc() - last > timedelta(days=IDLE_DAYS)


def _stale_pending(link: dict) -> bool:
    made = parse(link.get("created_at"))
    return made is None or now_utc() - made > timedelta(minutes=CONFIRM_MINUTES)


def active_for_phone(db, tenant_id: str, wa_id: str) -> list[dict]:
    """This phone's working link for this business: one at most (a phone is one person in a business)."""
    if not wa_id:
        return []
    rows = _rows(db.table(LINKS).select("*").eq("wa_id", wa_id).eq("tenant_id", tenant_id).eq("status", "active").execute())
    return [r for r in rows if not _idle(r)][:1]


def in_customer_mode(link: dict) -> bool:
    at = parse(link.get("customer_mode_at")) if link.get("customer_mode_at") else None
    return bool(at) and now_utc() - at < CUSTOMER_QUIET


def set_customer_mode(db, link_id: str, on: bool) -> None:
    db.table(LINKS).update({"customer_mode_at": now_utc().isoformat() if on else None}).eq("id", link_id).execute()


def wrote(db, link: dict, number_id: str, customer_mode: bool = False) -> None:
    """They wrote, so WhatsApp's free 24 hours on this number start again (and customer mode stays on)."""
    now = now_utc().isoformat()
    change = {"last_inbound_at": now, "last_number_id": number_id, **({"customer_mode_at": now} if customer_mode else {})}
    db.table(LINKS).update(change).eq("id", link["id"]).execute()
    link.update(change)                                 # the alert cache only needs the link's id: nothing to forget


def still_allowed(db, link: dict) -> bool:
    """Asked on every message: still allowed by their role, still switched on. If not, the link is closed."""
    if feature_on(db, link["tenant_id"]) and may_use(db, link["tenant_id"], link["user_id"]):
        return True
    db.table(LINKS).update({"status": "revoked", "revoked_at": now_utc().isoformat()}).eq("id", link["id"]).execute()
    forget_cache()
    return False


def revoke_phone(db, wa_id: str) -> None:
    """This WhatsApp number was changed or given up: it may no longer act for anybody."""
    (db.table(LINKS).update({"status": "revoked", "revoked_at": now_utc().isoformat()})
     .eq("wa_id", wa_id).in_("status", ["active", "pending"]).execute())
    forget_cache()


def set_awaiting(db, link_id: str, awaiting: dict | None) -> None:
    db.table(LINKS).update({"awaiting": awaiting}).eq("id", link_id).execute()


def without_connected(db, tenant_id: str, phones: list[str], lead_id: str, handover_id: str) -> list[str]:
    """The phones the older paid handover alert still has to reach: not one that has been told about this very
    handover here, or will be within the minute for free. Any doubt keeps the older alert."""
    if not phones:
        return phones
    try:
        from app.owner_wa.send import window_open
        rows = _rows(db.table("owner_wa_alerts").select("link_id, status, send_after").eq("tenant_id", tenant_id)
                     .eq("subject", f"lead:{lead_id}:{handover_id}").in_("status", ["waiting", "sending", "nudged", "shown"]).execute())
        if not rows:
            return phones
        told = {r["link_id"]: r for r in rows}
        active = _rows(db.table(LINKS).select("*").eq("tenant_id", tenant_id).eq("status", "active")
                       .in_("id", list(told)).execute())
        here = {link["wa_id"] for link in active if told[link["id"]]["status"] != "waiting"
                or (window_open(db, link) and (parse(told[link["id"]]["send_after"]) or now_utc() + timedelta(days=1)) <= now_utc())}
        return [p for p in phones if digits(p) not in here]
    except Exception:
        return phones


# ── who to alert: asked for every alert Anril raises, so remembered for a minute ──

_CACHE_SECONDS = 60
_cache: dict[tuple[str, str], tuple[datetime, object]] = {}


def forget_cache() -> None:
    _cache.clear()


def active_for_user(tenant_id: str, user_id: str, db=None) -> dict | None:
    key = (str(tenant_id), str(user_id))
    hit = _cache.get(key)
    if hit and (now_utc() - hit[0]).total_seconds() < _CACHE_SECONDS:
        return hit[1]
    db = db or get_supabase()
    link = mine(db, tenant_id, user_id)["active"] if feature_on(db, tenant_id) else None
    _cache[key] = (now_utc(), link)
    return link
