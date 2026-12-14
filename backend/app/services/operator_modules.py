"""Per-client status of every client dashboard module, for the operator console's Modules tab.

One ModuleSpec per client dashboard module. The frontend keeps the matching list in
frontend/app/operator/(console)/client/[id]/modules.ts, and a frontend test fails the build
when a client menu page has no entry there, so a new client feature cannot ship without a row here.

Status is read-only and cheap: is the module switched on for this client, and when did it last do
anything. Modules with no reliable activity table are reported as "unchecked", never as "unused".
Nothing from the client's own data (messages, tokens, keys) is returned, only dates and counts.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

STALE_DAYS = 30
SMS_FAILED_WINDOW_DAYS = 7
MESSAGING = ("inbound_messaging", "outbound_messaging")
TELECALLING = ("telecalling",)  # prefix match: telecalling_sim, telecalling.dialer, ...


@dataclass(frozen=True)
class ModuleSpec:
    key: str
    label: str
    priority: str  # high | medium | low
    gate: tuple[str, ...] | None = None  # any of these feature keys (prefix match); None = not gated
    table: str | None = None  # activity source; None = no reliable source yet
    ts_col: str = "created_at"


MODULES: tuple[ModuleSpec, ...] = (
    ModuleSpec("sms", "SMS (DLT, send, reports)", "high", ("sms",), "sms_messages"),
    ModuleSpec("otp", "OTP", "high", None, "otp_requests"),
    ModuleSpec("meta-ads", "Meta Ads", "high", None, "meta_ad_registry"),
    ModuleSpec("google-ads", "Google Ads", "high", None, "google_ads_spend", "updated_at"),
    ModuleSpec("auto-messages", "Auto-Messages and follow-ups", "high", MESSAGING, "scheduled_template_sends"),
    ModuleSpec("orders", "Orders and payments", "high", None, "deals"),
    ModuleSpec("calling", "Calling and bulk calls", "medium", TELECALLING, "call_logs"),
    ModuleSpec("call-reviews", "Call reviews and Call IQ", "medium", TELECALLING, "call_logs"),
    ModuleSpec("bookings", "Bookings", "medium", None, "bookings"),
    ModuleSpec("expenses", "Expenses", "medium", None, "cash_expenses"),
    ModuleSpec("purchases", "Purchases and suppliers", "medium", None, "purchase_orders"),
    ModuleSpec("catalogue", "Catalogue and stock", "medium", None, "catalog_items"),
    ModuleSpec("conversations", "Chats", "medium", MESSAGING, "messages"),
    ModuleSpec("customers", "Customers", "medium", MESSAGING, "leads"),
    ModuleSpec("inbound-leads", "Inbound leads", "medium", ("inbound_leads",), "leads"),
    ModuleSpec("reach", "Reach (outbound)", "medium", ("outbound_leads", "outbound_messaging"), None),
    ModuleSpec("templates", "Templates", "medium", ("templates",), None),
    ModuleSpec("numbers", "Numbers pool", "medium", ("numbers_pool",), "phone_numbers"),
    ModuleSpec("qr-links", "QR and links", "low", None, "qr_links"),
    ModuleSpec("brain", "Anril Brain, scoring and teach", "medium", MESSAGING, None),
    ModuleSpec("knowledge", "Knowledge base", "medium", MESSAGING, "knowledge_documents"),
    ModuleSpec("team", "Team", "low", None, "tenant_users"),
    ModuleSpec("reports", "Reports", "low", None, None),
    ModuleSpec("settings", "Settings", "low", None, "app_settings", "updated_at"),
)


def _latest_ts(db, table: str, ts_col: str, tenant_id: str) -> str | None:
    res = (
        db.table(table)
        .select(ts_col)
        .eq("tenant_id", tenant_id)
        .order(ts_col, desc=True)
        .limit(1)
        .execute()
    )
    rows = (res.data if res else None) or []
    return rows[0].get(ts_col) if rows else None


def _failed_sms_7d(db, tenant_id: str, now: datetime) -> int:
    since = (now - timedelta(days=SMS_FAILED_WINDOW_DAYS)).isoformat()
    res = (
        db.table("sms_messages")
        .select("id", count="exact")
        .eq("tenant_id", tenant_id)
        .eq("status", "failed")
        .gte("created_at", since)
        .execute()
    )
    return int((res.count if res else 0) or 0)


def _gate_open(gate: tuple[str, ...] | None, features: list[str]) -> bool:
    if gate is None:
        return True
    return any(f == g or f.startswith(g + ".") or f.startswith(g + "_") for f in features for g in gate)


def _parse(ts: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _state(spec: ModuleSpec, features: list[str], last: str | None, looked_up: bool, now: datetime) -> str:
    if not _gate_open(spec.gate, features):
        return "off"
    if spec.table is None or not looked_up:
        return "unchecked"
    parsed = _parse(last) if last else None
    if parsed is None:
        return "unused"
    return "active" if now - parsed <= timedelta(days=STALE_DAYS) else "idle"


def statuses(db, tenant_id: str, enabled_features: list[str] | None, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    features = list(enabled_features or [])
    rows: list[dict] = []
    for spec in MODULES:
        last: str | None = None
        looked_up = False
        if spec.table and _gate_open(spec.gate, features):
            try:
                last = _latest_ts(db, spec.table, spec.ts_col, tenant_id)
                looked_up = True
            except Exception:  # one broken lookup must not blank the whole tab
                logger.warning("operator modules: lookup failed for %s", spec.key, exc_info=True)
        problem: str | None = None
        if spec.key == "sms" and _gate_open(spec.gate, features):
            try:
                failed = _failed_sms_7d(db, tenant_id, now)
                if failed:
                    problem = f"{failed} SMS failed in the last {SMS_FAILED_WINDOW_DAYS} days"
            except Exception:
                logger.warning("operator modules: sms failed-count lookup failed", exc_info=True)
        rows.append({
            "key": spec.key,
            "label": spec.label,
            "priority": spec.priority,
            "state": _state(spec, features, last, looked_up, now),
            "last_activity": last,
            "problem": problem,
        })
    return rows
