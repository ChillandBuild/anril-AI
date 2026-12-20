"""Journeys' daily limit per customer (docs/plans/journeys-engine-step-1.md, section B).

Separate from the follow-ups' own limit (`lead_reply_daily_cap`), by owner decision on 20 Dec 2026: only
journey steps are held by it. What it counts is every automatic message the customer got today (IST), from
any sender, so a journey never adds a 4th message on a day a broadcast and two reminders already went out.

"Automatic" is read from the chat: an outbound row not typed by staff (`sent_by_user_id`, services/actor.py)
and not an answer to the customer's own message (`reply_source` ai / knowledge, or the chat menu's
quick_reply_block / business_picker / expert_handoff). The send logs can't tell automatic
sends apart (many template rows carry no source). Known gap: payment messages from services/deals.py
write no chat row, so they aren't counted.
"""
from datetime import datetime

from app.config_dynamic import get_setting, save_setting
from app.services.call_rules import ist_day_start_utc as ist_day_start

CAP_KEY = "journey_daily_cap"
DEFAULT_CAP, MAX_CAP = 3, 10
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
    rows = (db.table("messages").select("reply_source")
            .eq("tenant_id", tenant_id).eq("lead_id", lead_id).eq("direction", "outbound")
            .gte("created_at", ist_day_start(now).isoformat()).is_("sent_by_user_id", "null")
            .execute().data or [])
    return sum(1 for r in rows if r.get("reply_source") not in _ANSWERS)
