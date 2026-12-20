"""Personal shop link: one unguessable token per customer, valid 30 days, no login.

The token is the only credential: `resolve` reads tenant and lead from the stored row, never from the caller.
"""
import os
import secrets
from datetime import datetime, timedelta, timezone

_VALID_DAYS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _base() -> str:
    return (os.environ.get("FRONTEND_URL") or "https://www.anrilaitech.com").rstrip("/")


def shop_url(token: str, code: str | None = None) -> str:
    """The customer's shop. With a coupon code (Offers), the shop opens with it applied at checkout."""
    from urllib.parse import quote
    return f"{_base()}/shop/{token}" + (f"?code={quote(code)}" if code else "")


def product_url(token: str, item_id: str) -> str:
    return f"{_base()}/shop/{token}/p/{item_id}"


def issue_token(db, tenant_id: str, lead_id: str) -> str:
    """Reuse the lead's unexpired token (pushing expiry 30 days out), else create a new one."""
    now = _now()
    new_expiry = (now + timedelta(days=_VALID_DAYS)).isoformat()
    rows = (db.table("shop_links").select("id, token, expires_at")
            .eq("tenant_id", tenant_id).eq("lead_id", lead_id).execute().data or [])
    live = [r for r in rows if (_parse(r.get("expires_at")) or now) > now]
    if live:
        best = max(live, key=lambda r: _parse(r["expires_at"]))
        db.table("shop_links").update({"expires_at": new_expiry}).eq("id", best["id"]).execute()
        return best["token"]
    token = secrets.token_urlsafe(24)
    db.table("shop_links").insert({
        "tenant_id": tenant_id, "lead_id": lead_id, "token": token, "expires_at": new_expiry,
    }).execute()
    return token


def resolve(db, token: str) -> dict | None:
    """The customer behind a live token, or None (unknown, expired, or lead deleted)."""
    if not token:
        return None
    link = (db.table("shop_links").select("id, tenant_id, lead_id, expires_at, last_opened_at")
            .eq("token", token).limit(1).execute().data or [None])[0]
    if not link:
        return None
    now = _now()
    expires = _parse(link.get("expires_at"))
    if not expires or expires <= now:
        return None
    lead = (db.table("leads").select("id, name, phone, deleted_at")
            .eq("id", link["lead_id"]).eq("tenant_id", link["tenant_id"]).limit(1).execute().data or [None])[0]
    if not lead or lead.get("deleted_at"):
        return None
    opened = _parse(link.get("last_opened_at"))
    if not opened or now - opened > timedelta(hours=1):  # every page call resolves the token: write at most hourly
        db.table("shop_links").update({"last_opened_at": now.isoformat()}).eq("id", link["id"]).execute()
    return {"tenant_id": link["tenant_id"], "lead_id": link["lead_id"],
            "name": lead.get("name"), "phone": lead.get("phone")}
