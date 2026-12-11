"""One AI reply for a burst of quick messages (P2-77).

A customer who sends "Hi" / "price?" / "22 carat" within seconds used to get one reply per
message. Now each message's reply first waits QUIET_SECONDS, then goes ahead only if that message
is still the customer's newest. The survivor reads the whole recent thread (ai_reply._recent_thread),
so it answers everything at once.

Stateless and read from the database, so it holds when several backend workers take the
messages of one burst. Any doubt (no message id, a failed read) means reply: silence is worse
than a rare double reply."""
from __future__ import annotations

import asyncio
import logging

from app.db.supabase import get_supabase

logger = logging.getLogger(__name__)

QUIET_SECONDS = 3.0


def _base(message_id: str | None) -> str:
    # The 2nd, 3rd file of one Instagram / Facebook message is saved as "<mid>#1": same message.
    return str(message_id or "").split("#", 1)[0]


async def wait_for_quiet(db, tenant_id: str, lead_id: str, id_field: str, message_id: str | None) -> bool:
    """Wait QUIET_SECONDS; True when this message is still the lead's newest inbound one (reply),
    False when a newer one arrived (its own reply will answer both)."""
    if not message_id:
        return True  # nothing to compare against: waiting would only delay the reply
    await asyncio.sleep(QUIET_SECONDS)
    try:
        rows = (db.table("messages").select(id_field).eq("tenant_id", tenant_id).eq("lead_id", lead_id)
                .eq("direction", "inbound").order("created_at", desc=True).limit(1).execute()).data or []
    except Exception as e:
        logger.warning("Burst check failed for lead %s, replying anyway: %s", lead_id, e)
        return True
    newest = _base(rows[0].get(id_field)) if rows else ""
    if newest and newest != _base(message_id):
        logger.info("Lead %s sent a newer message: its reply covers this one too", lead_id)
        return False
    return True


async def reply_when_quiet(id_field: str, message_id: str | None, *, tenant_id: str, **reply_kwargs) -> None:
    """Background task for the Instagram / Facebook / Telegram webhooks: generate_reply, unless a
    newer message from the same customer takes over."""
    lead_id = str(reply_kwargs.get("lead_id") or "")
    if not await wait_for_quiet(get_supabase(), tenant_id, lead_id, id_field, message_id):
        return
    from app.services.ai_reply import generate_reply
    await generate_reply(**reply_kwargs)
