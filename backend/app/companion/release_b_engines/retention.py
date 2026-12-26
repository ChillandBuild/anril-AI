"""Retention: memories and chat copies older than the agent's saved number of days are deleted.

Runs every hour from release_b_bootstrap, with zero model calls. Memory and chat retention are separate,
and both apply even while memory is switched off. An agent with no limit of its own gets the Anril admin's
maximum for the client, if there is one; with neither, nothing of it ages out.

What it covers here: the engines' stored memories (Mem0 vectors + history), a migration's recovery snapshots,
the copies of exchange text in the job queue and in Mem0's own "last messages" window, and, through
``chat_deleter``, chat history and its search index in the main database (delete_old_chat below).
That last one removes customers' chat rows for good, so release_b_bootstrap passes a deleter only on the
production server with ANRIL_RELEASE_B_CHAT_DELETION=on. Until then the result lists the agents whose chat
limit is saved but not enforced, instead of claiming success.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from ..lifecycle.retention import compute_effective_retention

logger = logging.getLogger(__name__)

CHAT_DELETE_BATCH = 200          # ids per delete: keeps each statement short
CHAT_DELETE_MAX_PER_PASS = 20_000  # per agent and hour; a longer backlog continues next hour


@dataclass
class RetentionReport:
    memories_removed: int = 0
    queue_rows_removed: int = 0
    chat_rows_removed: int = 0
    context_rows_removed: int = 0                                   # Mem0's own copy of the last messages
    chat_history_pending: list[str] = field(default_factory=list)   # agents whose chat deletion has no deleter
    errors: list[str] = field(default_factory=list)


def delete_old_chat(db, tenant_id: str, agent_id: str, cutoff: datetime, *, now: datetime | None = None) -> int:
    """Delete one agent's chat messages said before ``cutoff``, oldest first, then conversations left empty.

    Rows tied to a message (its trace, grade, feedback, app data) go with it by the database's own cascade.
    The search index has no such tie, so its copies go first. One search row holds a few consecutive messages
    and is named after the oldest: it goes as soon as that one does, with any newer message beside it.
    Memories already learned stay: they have their own limit. Safe to repeat or to stop half-way."""
    now = now or datetime.now(timezone.utc)
    if not tenant_id or not agent_id:
        raise ValueError("Chat deletion needs a client and an agent")
    if cutoff.tzinfo is None or cutoff > now - timedelta(days=1):
        raise ValueError("Chat deletion needs a time-zoned cutoff at least one day old")
    edge, removed = cutoff.isoformat(), 0

    def old(query):
        return query.eq("tenant_id", tenant_id).eq("companion_id", agent_id)

    while removed < CHAT_DELETE_MAX_PER_PASS:
        ids = [row["id"] for row in (old(db.table("companion_messages").select("id")).lt("created_at", edge)
                                     .order("created_at").limit(CHAT_DELETE_BATCH).execute().data or [])]
        if not ids:
            break
        (old(db.table("companion_memory_chunks").delete()).eq("kind", "messages")
         .in_("source_key", [str(i) for i in ids]).execute())
        gone = (old(db.table("companion_messages").delete()).lt("created_at", edge)
                .in_("id", ids).execute().data or [])
        if not gone:
            raise RuntimeError("Old chat messages could not be deleted")     # never loop on rows that stay
        removed += len(gone)
    else:
        return removed                        # more to do next hour; its conversations are not empty yet

    # A conversation takes new messages for 24 hours, so only ones quiet for a day beyond the cutoff can go.
    # Deleting one cascades to its messages: skip any that still holds one.
    quiet, after = (cutoff - timedelta(days=1)).isoformat(), None
    while True:
        page = old(db.table("companion_conversations").select("id")).lt("last_message_at", quiet)
        if after is not None:
            page = page.gt("id", after)
        ids = [row["id"] for row in (page.order("id").limit(CHAT_DELETE_BATCH).execute().data or [])]
        if not ids:
            return removed
        after = ids[-1]
        for conversation in ids:
            if not (db.table("companion_messages").select("id").eq("tenant_id", tenant_id)
                    .eq("conversation_id", conversation).limit(1).execute().data):
                (old(db.table("companion_conversations").delete()).eq("id", conversation)
                 .lt("last_message_at", quiet).execute())


def run_retention(svc, *, now: datetime | None = None,
                  chat_deleter: Callable[[str, str, datetime], int] | None = None) -> RetentionReport:
    now = now or datetime.now(timezone.utc)
    report = RetentionReport()
    shortest_chat: dict[str, int] = {}
    for owner, engine_id in svc.jobs.owners():
        cfg = svc.config_store.get_agent_config_internal(owner.tenant_id, owner.agent_id)
        if cfg is None:
            continue
        policy = svc.config_store.get_policy_internal(owner.tenant_id)
        try:
            eff = svc.config_store.resolve_effective(owner.tenant_id, owner.agent_id)
            keep = compute_effective_retention(eff, policy)
        except Exception as exc:
            report.errors.append(f"{type(exc).__name__}")
            continue
        engine = svc.engines.get(engine_id)
        if keep.memory_days is not None and engine is not None:
            try:
                report.memories_removed += engine.expire_before(owner, now - timedelta(days=keep.memory_days))
            except Exception as exc:
                report.errors.append(f"expire:{type(exc).__name__}")
        upkeep = getattr(svc.service, "upkeep", None)
        if keep.memory_days is not None and upkeep is not None:   # archived (tidied) cards age out the same way
            try:
                report.memories_removed += upkeep.expire_before(owner, now - timedelta(days=keep.memory_days))
            except Exception as exc:
                report.errors.append(f"expire_archive:{type(exc).__name__}")
    # Chat has its own list of agents: one with memory switched off never saved a memory, so it has no owner above.
    for tenant_id, agent_id in svc.config_store.list_agent_keys():
        try:
            keep = compute_effective_retention(svc.config_store.resolve_effective(tenant_id, agent_id),
                                               svc.config_store.get_policy_internal(tenant_id))
            if keep.memory_days is not None and getattr(svc, "migration", None) is not None:
                svc.migration.expire_snapshots(tenant_id, agent_id, now - timedelta(days=keep.memory_days))
            if keep.chat_days is None:
                continue
            shortest_chat[tenant_id] = min(keep.chat_days, shortest_chat.get(tenant_id, keep.chat_days))
            for engine in svc.engines.values():
                if hasattr(engine, "expire_messages"):
                    report.context_rows_removed += engine.expire_messages(
                        tenant_id, agent_id, now - timedelta(days=keep.chat_days))
            if chat_deleter is None:
                report.chat_history_pending.append(agent_id)
            else:
                report.chat_rows_removed += chat_deleter(tenant_id, agent_id, now - timedelta(days=keep.chat_days))
        except Exception as exc:                # one agent's trouble must not stop the others or the queue below
            report.errors.append(f"chat:{type(exc).__name__}")
    # Finished queue rows hold exchange text: keep them no longer than the client's own shortest chat limit,
    # and never longer than 30 days even without one (they are only needed to explain a parked job).
    for tenant_id, days in shortest_chat.items():
        if days < 30:
            report.queue_rows_removed += svc.jobs.expire_older_than((now - timedelta(days=days)).timestamp(), tenant_id)
    report.queue_rows_removed += svc.jobs.expire_older_than((now - timedelta(days=30)).timestamp())
    if report.errors:
        logger.error("release_b: retention could not finish for some agents (%s)", ", ".join(sorted(set(report.errors))))
    if report.chat_history_pending:
        logger.warning("release_b: chat-history retention is set for %d agent(s) but not yet enforced",
                       len(report.chat_history_pending))
    return report
