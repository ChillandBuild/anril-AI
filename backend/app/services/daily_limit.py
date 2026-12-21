"""One daily limit per customer: "Automatic messages per customer per day" (docs/plans/group6-journey-safety.md, D).

What it HOLDS is marketing only: journey steps (offer reminders are journeys too) and follow-ups. They wait for the
next day. Journeys that are service messages (journey_runs.SERVICE_TRIGGERS) and steps set to go out on time are
not held.

What it COUNTS is every automatic WhatsApp message the customer got today (IST), from any sender:
- chat rows: an outbound row not typed by staff (`sent_by_user_id`, services/actor.py) and not an answer to the
  customer's own message (`reply_source` ai / knowledge, or the chat menu's quick_reply_block / business_picker /
  expert_handoff). Auto-messages, order and booking updates, fee reminders and journeys all write one;
- broadcasts that reached them (a broadcast doesn't always leave a chat row);
- automatic_notices: payment links and receipts, which write no chat row (note_sent below).
The Meta message id tells when two of these are the same message, so nothing counts twice. deal_messages is not
read: orders.notify always writes the chat row first. OTPs and SMS are in none of these, so they don't count.

Broadcasts, auto-messages, and order, booking and payment messages never ask this module anything: they always go
(tests/test_journey_safety.py checks who reads the limit).
"""
import logging
from datetime import datetime

from app.config_dynamic import get_setting, save_setting
from app.services.call_rules import ist_day_start_utc as ist_day_start

logger = logging.getLogger(__name__)

CAP_KEY = "journey_daily_cap"      # its first name, kept so saved values stay
DEFAULT_CAP, MAX_CAP = 3, 10
NOTICES = "automatic_notices"
_ANSWERS = frozenset({"ai", "knowledge", "quick_reply_block", "business_picker", "expert_handoff"})


def cap(tenant_id: str) -> int:
    try:
        value = int((get_setting(CAP_KEY, tenant_id=tenant_id) or "").strip())
    except ValueError:
        return DEFAULT_CAP
    return value if 1 <= value <= MAX_CAP else DEFAULT_CAP


def set_cap(tenant_id: str, value: int) -> int:
    if not 1 <= value <= MAX_CAP:
        raise ValueError(f"The daily limit is from 1 to {MAX_CAP}")
    save_setting(CAP_KEY, str(value), tenant_id=tenant_id)
    return value


def automatic_sent_today(db, tenant_id: str, lead_id: str, now: datetime) -> int:
    since = ist_day_start(now).isoformat()

    def today(table: str, columns: str):
        return (db.table(table).select(columns).eq("tenant_id", tenant_id).eq("lead_id", lead_id)
                .gte("created_at", since))

    rows = today("messages", "reply_source, sent_by_user_id, meta_message_id").eq("direction", "outbound").execute().data or []
    in_chat = {r.get("meta_message_id") for r in rows}
    count = sum(1 for r in rows if not r.get("sent_by_user_id") and r.get("reply_source") not in _ANSWERS)
    elsewhere = (today("broadcast_recipients", "meta_message_id").eq("send_status", "sent").execute().data or []) \
        + (today(NOTICES, "meta_message_id").execute().data or [])
    # A row with no Meta id can't be matched to its chat row, so it is left out rather than counted twice.
    return count + len({r["meta_message_id"] for r in elsewhere if r.get("meta_message_id")} - in_chat)


def reached(db, tenant_id: str, lead_id: str, now: datetime) -> bool:
    """Whether marketing has to wait until tomorrow for this customer."""
    sent = automatic_sent_today(db, tenant_id, lead_id, now)
    return sent > 0 and sent >= cap(tenant_id)


def note_sent(db, tenant_id: str, lead_id: str | None, kind: str, meta_message_id: str | None) -> None:
    """Count an automatic message that writes no chat row. Without a message id it never left, so it is not
    noted. Never raises: the message has already gone."""
    if not (lead_id and meta_message_id):
        return
    try:
        db.table(NOTICES).insert({"tenant_id": tenant_id, "lead_id": str(lead_id), "kind": kind,
                                  "meta_message_id": meta_message_id}).execute()
    except Exception as e:  # noqa: BLE001
        logger.warning("daily limit: %s message to lead %s not counted: %s", kind, lead_id, e)
