"""A broadcast that never reached a lead keeps no hot/warm/cold score for them.

The score row is made when WhatsApp accepts the message; the failure can come later, on a receipt. Left in
place, the row takes the credit for every chat the lead starts on their own, and the last broadcast that did
reach them stays closed. The lead's own segment (leads.segment) is never touched here.
"""
import logging

logger = logging.getLogger(__name__)

_CHUNK = 100


def drop_failed(db, tenant_id: str, message_id: str) -> None:
    """WhatsApp said this message failed. Safe to repeat, and does nothing for a message that was not a broadcast."""
    recipients = (
        db.table("broadcast_recipients").select("broadcast_id,lead_id")
        .eq("tenant_id", tenant_id).eq("meta_message_id", message_id).execute()
    ).data or []
    for r in recipients:
        if r.get("broadcast_id") and r.get("lead_id"):
            _drop(db, tenant_id, r["broadcast_id"], r["lead_id"])


def not_failed(db, tenant_id: str, recipient_rows: list[dict]) -> list[dict]:
    """The sent rows with a lead that get a score: not the ones WhatsApp has already said failed. Asked before the
    scores are made, so a run where every message failed does not make and remove one score per lead."""
    sent = [r for r in recipient_rows if r.get("send_status") == "sent" and r.get("lead_id")]
    try:
        failed = failed_messages(db, tenant_id, _message_ids(sent))
    except Exception as e:
        logger.warning(f"Failed-send lookup before scoring failed: {e}")
        return sent
    return [r for r in sent if r.get("meta_message_id") not in failed]


def drop_already_failed(db, tenant_id: str, scored_rows: list[dict]) -> None:
    """Run right after these recipients' scores are made: a receipt that came just before found nothing to remove.
    Never raises, and one lead's error does not stop the others."""
    try:
        failed = failed_messages(db, tenant_id, _message_ids(scored_rows))
    except Exception as e:
        logger.warning(f"Failed-send lookup after scoring failed: {e}")
        return
    for message_id in failed:
        try:
            drop_failed(db, tenant_id, message_id)
        except Exception as e:
            logger.warning(f"Removing the broadcast score for failed {message_id} failed: {e}")


def _message_ids(rows: list[dict]) -> list[str]:
    return [r["meta_message_id"] for r in rows if r.get("meta_message_id")]


def failed_messages(db, tenant_id: str, message_ids: list[str]) -> set[str]:
    """Which of these messages WhatsApp said failed."""
    failed: set[str] = set()
    for i in range(0, len(message_ids), _CHUNK):
        rows = (
            db.table("messages").select("meta_message_id")
            .eq("tenant_id", tenant_id).eq("delivery_status", "failed")
            .in_("meta_message_id", message_ids[i:i + _CHUNK]).execute()
        ).data or []
        failed.update(m["meta_message_id"] for m in rows)
    return failed


def _drop(db, tenant_id: str, broadcast_id: str, lead_id: str) -> None:
    (db.table("broadcast_lead_scores").delete()
     .eq("tenant_id", tenant_id).eq("broadcast_id", broadcast_id).eq("lead_id", lead_id).execute())
    # The newest score left is the one new chats belong to, so it must be open. (If a newer broadcast is making its
    # own score this very moment, two are open for a while: readers take the newest.)
    latest = (
        db.table("broadcast_lead_scores").select("id,finalized_at")
        .eq("tenant_id", tenant_id).eq("lead_id", lead_id)
        .order("broadcast_sent_at", desc=True).limit(1).execute()
    ).data or []
    if latest and latest[0].get("finalized_at"):
        (db.table("broadcast_lead_scores").update({"finalized_at": None})
         .eq("tenant_id", tenant_id).eq("id", latest[0]["id"]).execute())
