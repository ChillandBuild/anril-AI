"""The Developer console's Logs and webhooks page: failures already stored in the database, read only.

Repeats are one line with a count, so 139 copies of a harmless notice cannot bury one lost payment. Lines
carry the business name and the fault, never phone numbers or message contents: developers do not see client
data. Webhook calls we refused or crashed on are NOT here, because they leave only a line in the server log."""
import logging
import re
from datetime import datetime, timedelta, timezone

from app.services.fee_plans import fetch_all
from app.services.razorpay_events import STALE_AFTER

logger = logging.getLogger(__name__)

_LEVELS = ("error", "warning", "info")
# What an error text can hold about a person. Order matters: whole copied rows first.
_PERSONAL = (
    (re.compile(r"Failing row contains.*", re.S), "Failing row contains (hidden)"),
    (re.compile(r"\)=\([^)]*\)"), ")=(hidden)"),
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "(email hidden)"),
    (re.compile(r"\+\d[\d\s-]{7,}\d|\b\d{5}[\s-]\d{5}\b|\d{7,}"), "(number hidden)"),
)
_SMS_MATCHER_RUNS_EVERY = timedelta(minutes=15)  # a report may arrive before its SMS is recorded


def hide_people(text: str | None) -> str | None:
    """Free error text, safe for a developer: database and provider errors can repeat a customer's phone number,
    email or a whole row."""
    if not text:
        return text
    for pattern, shown in _PERSONAL:
        text = pattern.sub(shown, text)
    return text[:300]


def _payments(db, since, now):
    rows = (db.table("razorpay_webhook_events").select("tenant_id, event, claimed_at, received_at")
            .eq("status", "processing").gte("received_at", since)
            .lte("claimed_at", (now - STALE_AFTER).isoformat()).limit(1000).execute()).data or []
    for r in rows:
        yield r, "error", "Payment webhook started but never finished", r["event"], r["received_at"]


def _otp(db, since, _now):
    rows = fetch_all(lambda: db.table("otp_status_events").select("id, tenant_id, status, last_error, created_at")
                     .in_("status", ["failed", "pending"]).gt("attempts", 0).gte("created_at", since))
    for r in rows:
        gave_up = r["status"] == "failed"
        if not gave_up and not r["last_error"]:
            continue  # first try still under way
        title = "OTP update not delivered to the client's server" if gave_up else "OTP update being retried"
        yield r, "error" if gave_up else "warning", title, r["last_error"] or "No reason stored", r["created_at"]


def _sms(db, since, now):
    rows = fetch_all(lambda: db.table("sms_delivery_events").select("id, tenant_id, status, received_at")
                     .eq("matched", False).gte("received_at", since)
                     .lte("received_at", (now - _SMS_MATCHER_RUNS_EVERY).isoformat()))
    for r in rows:
        yield (r, "info", "Delivery report for an SMS Anril has no record of",
               f"Status: {r['status'] or 'none'}. Usually an SMS sent outside Anril on the same SMS account.", r["received_at"])


def _pages(db, since, _now):
    rows = fetch_all(lambda: db.table("client_error_reports").select("id, tenant_id, path, digest, created_at")
                     .gte("created_at", since))
    for r in rows:
        code = f" (error code {r['digest']})" if r["digest"] else ""
        yield r, "error", "A dashboard page crashed", f"{r['path'] or 'Unknown page'}{code}", r["created_at"]


def _channels(db, since, _now):
    rows = fetch_all(lambda: db.table("incidents").select("id, tenant_id, detail, created_at")
                     .eq("type", "token_invalid").gte("created_at", since))
    for r in rows:
        d = r["detail"] if isinstance(r["detail"], dict) else {}
        channel = str(d.get("channel") or "channel").capitalize()
        yield r, "error", "A channel's access token stopped working", hide_people(f"{channel}: {d.get('error') or 'no reason given'}"), r["created_at"]


_SOURCES = {"payments": _payments, "otp": _otp, "sms": _sms, "pages": _pages, "channels": _channels}


def _names(db) -> dict:
    try:
        return {t["id"]: t["name"] for t in fetch_all(lambda: db.table("tenants").select("id, name"))}
    except Exception as e:  # noqa: BLE001  a failure without its business name is still worth showing
        logger.warning("developer logs: business names unavailable (%s)", type(e).__name__)
        return {}


def recent(db, days: int, now: datetime | None = None) -> dict:
    """{"days", "items": worst first then newest, "unavailable": sources that could not be read}."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).isoformat()
    names, groups, unavailable = _names(db), {}, []
    for source, read in _SOURCES.items():
        try:
            rows = list(read(db, since, now))
        except Exception as e:  # noqa: BLE001  one unreadable table must not hide the others
            logger.warning("developer logs: %s unavailable (%s)", source, type(e).__name__)
            unavailable.append(source)
            continue
        for row, level, title, detail, at in rows:
            key = (source, level, title, detail, row["tenant_id"])
            g = groups.setdefault(key, {
                "source": source, "level": level, "title": title, "detail": detail,
                "tenant_id": row["tenant_id"], "business": names.get(row["tenant_id"]), "count": 0, "last_at": at,
            })
            g["count"] += 1
            g["last_at"] = max(g["last_at"], at)
    items = sorted(groups.values(), key=lambda g: g["last_at"], reverse=True)
    items.sort(key=lambda g: _LEVELS.index(g["level"]))
    return {"days": days, "items": items, "unavailable": unavailable}
