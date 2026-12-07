# backend/app/services/razorpay_events.py
"""Razorpay webhook repeats (migration 364). Razorpay delivers each event at least once and says to
drop repeats by the x-razorpay-event-id header, so both webhook routes claim the id before acting.

A claim is a 'processing' row; finish() marks it 'done'. Of two deliveries at once, exactly one wins
(ON CONFLICT DO NOTHING). A handler that raises calls release() so the retry runs it again. A server
killed mid-handler can't release, so a 'processing' row older than STALE_AFTER may be taken over by
the next delivery -- otherwise a restart during a payment would turn Razorpay's retry into a skip.
The handlers behind it are idempotent on their own (paid once, refund moves only from pending), so a
takeover that overlaps a slow first run is harmless."""
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

TABLE = "razorpay_webhook_events"
STALE_AFTER = timedelta(minutes=2)  # Razorpay waits 5 seconds for an answer; 2 minutes is a dead run.
KEEP_FOR = timedelta(days=7)        # Razorpay retries for 24 hours.


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def claim(db, event_id: str, tenant_id: str | None, event: str, now: datetime | None = None) -> bool:
    """True when this delivery should run the handler: a first sighting, or a takeover of a run
    that died. False for a repeat of a finished or still-running event."""
    now = now or _now()
    inserted = (
        db.table(TABLE)
        .upsert({"event_id": event_id, "tenant_id": tenant_id, "event": event[:80],
                 "status": "processing", "claimed_at": now.isoformat()},
                on_conflict="event_id", ignore_duplicates=True)
        .execute()
    ).data
    if inserted:
        return True
    row = (db.table(TABLE).select("status, claimed_at").eq("event_id", event_id).maybe_single().execute())
    row = row.data if row else None
    if not row or row.get("status") != "processing":
        return False
    claimed_at = _ts(row.get("claimed_at"))
    if claimed_at and now - claimed_at < STALE_AFTER:
        return False
    # Compare-and-swap on the old claimed_at: of two retries taking over one dead run, one wins.
    taken = (
        db.table(TABLE).update({"claimed_at": now.isoformat()})
        .eq("event_id", event_id).eq("status", "processing").eq("claimed_at", row.get("claimed_at"))
        .execute()
    ).data
    if taken:
        logger.warning(f"Razorpay event {event_id} ({event}): took over a run that never finished")
    return bool(taken)


def finish(db, event_id: str) -> None:
    try:
        db.table(TABLE).update({"status": "done"}).eq("event_id", event_id).execute()
    except Exception as e:  # the work is done; at worst a retry after 2 minutes repeats an idempotent handler
        logger.warning(f"Razorpay event {event_id} not marked done: {e}")


def release(db, event_id: str) -> None:
    """Forget a claimed id after the handler failed, so the retry isn't dropped as a repeat."""
    try:
        db.table(TABLE).delete().eq("event_id", event_id).execute()
    except Exception as e:  # the row stays 'processing' and goes stale, so the retry still runs
        logger.error(f"Razorpay event {event_id} not released after a failed handler: {e}")


def prune(db, now: datetime | None = None) -> None:
    cutoff = (now or _now()) - KEEP_FOR
    db.table(TABLE).delete().lt("received_at", cutoff.isoformat()).execute()
