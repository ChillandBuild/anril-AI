"""Meta's 24-hour free-reply window, remembered per business number.

A customer who writes to number A opens a window with A only. Meta does not count a template sent inside that window
toward the messaging limit, so outbound_router.count_template_send asks window_open() for the number the template is
actually sent from. One row per (business, Meta number, customer address) in whatsapp_windows (migration 400),
stamped with Meta's own message time; rows older than 2 days are pruned daily (queue/tasks.py)."""
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

TABLE = "whatsapp_windows"
WINDOW = timedelta(hours=24)
# Meta counts a template when it is DELIVERED outside the window. One sent in the last minutes can arrive after the
# window shut (phone offline), so the last hour counts as closed: Anril may stop a little early, never late.
SAFETY_MARGIN = timedelta(hours=1)
# The message types the webhook treats as the customer writing in. An allow-list: a new Meta type does not open a
# window until it is added here (recording one that doesn't open it would under-count).
CUSTOMER_MESSAGE_TYPES = frozenset({
    "text", "button", "interactive", "audio", "image", "document", "video", "sticker", "location", "contacts", "order",
})


def _key(address: str | None) -> str:
    from app.services.outbound_router import recipient_key  # outbound_router imports this module
    return recipient_key(address or "")


def note_inbound(db, tenant_id: str, meta_phone_number_id: str, phone: str | None, user_id: str | None,
                 at: datetime) -> None:
    """Record that this customer wrote to this number at `at`. Both addresses are recorded (a send may use either).
    Never moves the time back (Meta retries late). Never raises."""
    keys = sorted({k for k in (_key(phone), _key(user_id)) if k})
    if not (tenant_id and meta_phone_number_id and keys):
        return
    try:
        db.rpc("note_whatsapp_inbound", {
            "p_tenant": tenant_id, "p_number": meta_phone_number_id, "p_recipients": keys, "p_at": at.isoformat(),
        }).execute()
    except Exception as e:
        logger.warning(f"wa_windows: window not recorded for tenant {tenant_id}: {e}")


def window_open(db, tenant_id: str, meta_phone_number_id: str, to_number: str, now: datetime | None = None) -> bool:
    """Did this person write to this same number recently enough that a template now is inside the window?
    Unknown or unreadable -> closed (count it: the safe side)."""
    key = _key(to_number)
    if not key:
        return False
    try:
        rows = (
            db.table(TABLE).select("last_inbound_at")
            .eq("tenant_id", tenant_id).eq("meta_phone_number_id", meta_phone_number_id)
            .in_("recipient", [key]).execute().data or []
        )
    except Exception as e:
        logger.warning(f"wa_windows: window unknown for tenant {tenant_id}: {e}")
        return False
    if not rows:
        return False
    last = max(datetime.fromisoformat(str(r["last_inbound_at"]).replace("Z", "+00:00")) for r in rows)
    return (now or datetime.now(timezone.utc)) - last < WINDOW - SAFETY_MARGIN


def prune(db, now: datetime | None = None) -> None:
    """Drop windows that closed long ago (older than 2 days)."""
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=2)).isoformat()
    db.table(TABLE).delete().lt("last_inbound_at", cutoff).execute()
