"""Everything waiting on an Anril admin, most urgent first, for the Admin console's Needs attention page.

Reuses the existing lists (alerts feed and the four open-request lists) and only orders and counts them.
The page links to the screen where each item is acted on, so no action logic is copied here.
Only titles, client names and dates are returned: never message text, notes, tokens or contact details.
"""
from __future__ import annotations

import asyncio
import logging

from app.db.supabase import get_supabase

logger = logging.getLogger(__name__)

_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


async def _fetch_alerts() -> list[dict]:
    from app.routes import operator
    return (await operator.operator_alerts({}))["data"]


def _fetch_subscription_requests() -> list[dict]:
    db = get_supabase()
    rows = (
        db.table("subscription_requests").select("id, tenant_id, submitted_at")
        .eq("status", "submitted").order("submitted_at").limit(100).execute()
    ).data or []
    ids = list({r["tenant_id"] for r in rows})
    names: dict[str, str] = {}
    if ids:
        for t in (db.table("tenants").select("id, name").in_("id", ids).execute()).data or []:
            names[t["id"]] = t.get("name")
    return [{**r, "tenant_name": names.get(r["tenant_id"])} for r in rows]


def _fetch_password_help() -> list[dict]:
    from app.services import password_help
    return password_help.list_requests("open")


def _fetch_sms_credits() -> list[dict]:
    from app.services import sms_setup
    return sms_setup.open_credit_requests(get_supabase())


def _fetch_setup_help() -> list[dict]:
    from app.services import setup_help
    return setup_help.list_open(get_supabase())


def _item(kind, severity, title, detail, tenant_id, tenant_name, created_at, href) -> dict:
    return {
        "kind": kind, "severity": severity, "title": title, "detail": detail,
        "tenant_id": tenant_id, "tenant_name": tenant_name, "created_at": created_at, "href": href,
    }


def build_attention(*, alerts, subscription_requests, password_help, sms_credits, setup_help) -> dict:
    """Pure: turns the already-fetched lists into counts and one urgency-ordered list."""
    alert_items = [
        _item("alert", a.get("severity", "info"), a.get("title", "Alert"), a.get("detail", ""),
              a.get("tenant_id"), None, None, a.get("href") or "/operator")
        for a in alerts
    ]
    urgent = [i for i in alert_items if i["severity"] == "critical"]
    rest = sorted((i for i in alert_items if i["severity"] != "critical"), key=lambda i: _SEVERITY_ORDER.get(i["severity"], 3))

    requests: list[dict] = []
    for r in subscription_requests:
        requests.append(_item("subscription_request", "request", "Subscription request", "Waiting for approval",
                              r.get("tenant_id"), r.get("tenant_name"), r.get("submitted_at"), "/operator/subscription-requests"))
    for r in password_help:
        requests.append(_item("password_help", "request", "Password help", r.get("business_name") or "A client asked for help signing in",
                              None, r.get("business_name"), r.get("created_at"), "/operator/password-help"))
    for r in sms_credits:
        requests.append(_item("sms_credits", "request", "SMS credits request", "A client asked for more SMS credits",
                              r.get("tenant_id"), r.get("tenant_name"), r.get("created_at"), "/operator/attention#sms-credits"))
    for r in setup_help:
        requests.append(_item("setup_help", "request", "Setup help request", "A client asked the Anril team to set something up",
                              r.get("tenant_id"), r.get("tenant_name"), r.get("created_at"), "/operator/clients"))
    requests.sort(key=lambda i: i["created_at"] or "")  # waiting longest first

    return {
        "counts": {
            "alerts_critical": len(urgent),
            "alerts_warning": sum(1 for i in alert_items if i["severity"] != "critical"),
            "subscription_requests": len(subscription_requests),
            "password_help": len(password_help),
            "sms_credits": len(sms_credits),
            "setup_help": len(setup_help),
        },
        "items": urgent + requests + rest,
    }


async def gather() -> dict:
    """Fetch every source; one that fails is logged and counted as empty, never blanks the page."""
    async def safe(name, fn, *args):
        try:
            res = fn(*args)
            return await res if asyncio.iscoroutine(res) else res
        except Exception:  # noqa: BLE001
            logger.warning("operator attention: %s unavailable", name, exc_info=True)
            return []

    alerts = await safe("alerts", _fetch_alerts)
    subs, pw, sms, setup = await asyncio.gather(
        asyncio.to_thread(lambda: _sync_safe("subscription_requests", _fetch_subscription_requests)),
        asyncio.to_thread(lambda: _sync_safe("password_help", _fetch_password_help)),
        asyncio.to_thread(lambda: _sync_safe("sms_credits", _fetch_sms_credits)),
        asyncio.to_thread(lambda: _sync_safe("setup_help", _fetch_setup_help)),
    )
    return build_attention(alerts=alerts, subscription_requests=subs, password_help=pw, sms_credits=sms, setup_help=setup)


def _sync_safe(name, fn):
    try:
        return fn()
    except Exception:  # noqa: BLE001
        logger.warning("operator attention: %s unavailable", name, exc_info=True)
        return []
