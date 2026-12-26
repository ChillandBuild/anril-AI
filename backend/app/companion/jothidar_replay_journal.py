"""Durable checkpoints and cumulative rehearsal charges in an isolated Postgres target."""

from __future__ import annotations

from contextlib import contextmanager
from hmac import compare_digest, digest, new
import os
import re
from pathlib import Path
from uuid import UUID

from psycopg.conninfo import conninfo_to_dict

from app.companion import release_b_pg
from app.companion.jothidar_replay_inventory import Inventory, ReplayItem, ReplayScope
from app.companion.release_b_engines.contract import ProviderCallBlocked, ProviderCallUncertain

CAP_MICROINR = 50_000_000


def require_offline_target(target: release_b_pg.PgTarget) -> None:
    release_b_pg.require_local_allowed("Jothidar rehearsal")
    args = conninfo_to_dict(target.dsn)
    host = Path(args.get("host", ""))
    if (set(args) != {"host", "dbname", "user"} or not host.is_absolute() or "," in str(host)
            or not host.is_dir() or any(os.getenv(name) for name in release_b_pg.LIBPQ_ROUTING_ENV)
            or any(not re.fullmatch(r"[A-Za-z0-9_]+", args[name]) for name in ("dbname", "user"))
            or target.schema != release_b_pg.SCHEMA or target.role != release_b_pg.RUNTIME_ROLE):
        raise ValueError("Jothidar rehearsal requires an explicit local socket database and runtime role")


class ReplayJournal:
    """One scope and one cumulative budget per isolated rehearsal database."""

    def __init__(self, target: release_b_pg.PgTarget, scope: ReplayScope, *, content_key: bytes,
                 carried_microinr: int | None = None) -> None:
        require_offline_target(target)
        if not isinstance(content_key, bytes) or len(content_key) < 32:
            raise ValueError("A stable rehearsal content key of at least 32 bytes is required")
        if carried_microinr is not None and (type(carried_microinr) is not int or carried_microinr < 0):
            raise ValueError("Earlier spending must be zero or more")
        self._content_key = content_key
        key_check = digest(content_key, b"jothidar-replay-key-check", "sha256").hex()
        self.target = target
        self.scope = scope
        self.db = release_b_pg.open_db(target)
        self.keys = (scope.tenant_id, scope.agent_id)
        with self._tx() as tx:
            if not tx.execute(
                "SELECT inet_server_addr() IS NULL AND current_setting('listen_addresses') = ''"
            ).fetchone()[0]:
                raise ValueError("Rehearsal Postgres must accept Unix socket connections only")
            tx.execute(
                "INSERT INTO jothidar_replay (singleton, tenant_id, agent_id, content_key_check, carried_microinr) "
                "VALUES (1, ?, ?, ?, ?) ON CONFLICT (singleton) DO NOTHING",
                (*self.keys, key_check, carried_microinr or 0),
            )
            # With another key every saved message would look edited, and a clean-up would erase paid work.
            state = self._state(tx)
            if not compare_digest(state["content_key_check"], key_check):
                raise ValueError("content_key_does_not_match")
            # Another database starts with its own empty charges; what was spent before it still counts against the cap.
            if carried_microinr is not None and state["carried_microinr"] != carried_microinr:
                raise ValueError("earlier_spending_does_not_match")

    @contextmanager
    def _tx(self):
        with self.db.tx(tenant=self.scope.tenant_id, lock="jothidar-replay") as tx:
            yield tx

    def _state(self, tx):
        row = tx.execute(
            "SELECT paused, active_exchange, content_key_check, carried_microinr FROM jothidar_replay "
            "WHERE tenant_id = ? AND agent_id = ?",
            self.keys,
        ).fetchone()
        if row is None:
            raise ValueError("This journal belongs to another business or character")
        return row

    def _checkpoints(self, tx):
        return tx.execute(
            "SELECT * FROM jothidar_replay_exchanges WHERE tenant_id = ? AND agent_id = ?", self.keys,
        ).fetchall()

    def set_paused(self, paused: bool) -> None:
        with self._tx() as tx:
            self._state(tx)
            if not paused and tx.execute(
                "SELECT 1 FROM jothidar_replay_charges WHERE tenant_id = ? AND agent_id = ? "
                "AND actual_microinr > reserved_microinr LIMIT 1", self.keys,
            ).fetchone():
                raise ProviderCallUncertain("replay_reservation_overrun")
            tx.execute(
                "UPDATE jothidar_replay SET paused = ? WHERE tenant_id = ? AND agent_id = ?",
                (int(paused), *self.keys),
            )

    def _binding(self, item: ReplayItem) -> str:
        return self._text_binding(item.source_id, item.exchange.user_text)

    def _text_binding(self, exchange_id: str, text: str) -> str:
        return digest(self._content_key, (exchange_id + "\n" + text).encode(), "sha256").hex()

    def _check_binding(self, item: ReplayItem, binding: str) -> None:
        if not compare_digest(binding, self._binding(item)):
            raise ProviderCallBlocked("source_content_changed")

    def pending(self, inventory: Inventory) -> tuple[ReplayItem, ...]:
        if inventory.scope != self.scope:
            raise ValueError("Inventory and journal scope differ")
        items = {item.source_id: item for item in inventory.items}
        with self._tx() as tx:
            state = self._state(tx)
            if state["paused"]:
                raise ProviderCallBlocked("replay_paused")
            if state["active_exchange"]:
                raise ProviderCallUncertain("replay_requires_reconciliation")
            checkpoints = self._checkpoints(tx)
        latest = {}
        for checkpoint in checkpoints:
            source_id = checkpoint["exchange_id"]
            item = items.get(source_id)
            if item is None:
                raise ProviderCallBlocked("stored_exchange_removed")
            if (checkpoint["person_id"], checkpoint["conversation_id"], checkpoint["observed_at"],
                checkpoint["local_timezone"], checkpoint["source_sequence"]) != (
                    item.owner.user_id, item.owner.conversation_id, item.exchange.observed_at,
                    item.exchange.timezone_name, item.source_sequence):
                raise ProviderCallBlocked("source_metadata_changed")
            self._check_binding(item, checkpoint["content_binding"])
            if checkpoint["state"] != "retryable":
                items.pop(source_id)
                latest[item.owner.user_id] = max(latest.get(item.owner.user_id, item.order), item.order)
        if any(item.owner.user_id in latest and item.order <= latest[item.owner.user_id]
               for item in items.values()):
            raise ProviderCallBlocked("out_of_order_catchup")
        return tuple(items.values())

    def _state_binding(self, tx, user_key: str, session_key: str) -> str:
        tenant, agent = self.keys
        owner = (tenant, user_key, agent)
        # History has no end-user column. Include the tenant journal to detect orphaned changes.
        rows = tx.execute(
            "SELECT 'vector' AS kind, id::text AS key, to_jsonb(mem0_vectors)::text AS row "
            "FROM mem0_vectors WHERE tenant_id = ? AND payload ->> 'user_id' = ? AND payload ->> 'agent_id' = ? "
            "UNION ALL SELECT 'entity', id::text, to_jsonb(mem0_vectors_entities)::text FROM mem0_vectors_entities "
            "WHERE tenant_id = ? AND payload ->> 'user_id' = ? AND payload ->> 'agent_id' = ? "
            "UNION ALL SELECT 'message', id, to_jsonb(mem0_messages)::text FROM mem0_messages "
            "WHERE tenant_id = ? AND session_scope = ? "
            "UNION ALL SELECT 'history', id, to_jsonb(mem0_history)::text FROM mem0_history WHERE tenant_id = ? "
            "ORDER BY kind, key", (*owner, *owner, tenant, session_key, tenant),
        )
        signer = new(self._content_key, b"jothidar-storage-state-v1\n", "sha256")
        for kind, _, row in rows:
            signer.update(kind.encode() + b" " + row.encode() + b"\n")
        return signer.hexdigest()

    def _check_storage_state(self, baseline: str | None, current: str | None) -> None:
        if baseline is None or current is None:
            raise ProviderCallBlocked("replay_retry_baseline_missing")
        if not compare_digest(baseline, current):
            raise ProviderCallBlocked("replay_retry_target_changed")

    def claim(self, item: ReplayItem, *, storage_scope: tuple[str, str] | None = None) -> int | None:
        owner = item.owner
        if (owner.tenant_id, owner.agent_id) != self.keys:
            raise ValueError("Exchange and journal scope differ")
        with self._tx() as tx:
            state = self._state(tx)
            if state["paused"]:
                raise ProviderCallBlocked("replay_paused")
            if state["active_exchange"]:
                raise ProviderCallUncertain("replay_requires_reconciliation")
            existing = tx.execute(
                "SELECT content_binding, state, prewrite_binding FROM jothidar_replay_exchanges "
                "WHERE tenant_id = ? AND agent_id = ? AND exchange_id = ?", (*self.keys, item.source_id),
            ).fetchone()
            if existing is not None:
                self._check_binding(item, existing["content_binding"])
                if existing["state"] != "retryable":
                    return None
            if tx.execute(
                "SELECT 1 FROM jothidar_replay_exchanges WHERE tenant_id = ? AND agent_id = ? "
                "AND person_id = ? AND exchange_id <> ? AND (observed_at, source_sequence) >= (?, ?) LIMIT 1",
                (*self.keys, owner.user_id, item.source_id, item.exchange.observed_at, item.source_sequence),
            ).fetchone():
                raise ProviderCallBlocked("out_of_order_catchup")
            prewrite = self._state_binding(tx, *storage_scope) if storage_scope is not None else None
            if existing is not None:
                self._check_storage_state(existing["prewrite_binding"], prewrite)
            result = tx.execute(
                "INSERT INTO jothidar_replay_exchanges (tenant_id, agent_id, exchange_id, person_id, "
                "conversation_id, observed_at, local_timezone, source_sequence, content_binding, prewrite_binding, state) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active') "
                "ON CONFLICT (tenant_id, agent_id, exchange_id) DO UPDATE "
                "SET state = 'active', attempt = jothidar_replay_exchanges.attempt + 1 "
                "WHERE jothidar_replay_exchanges.state = 'retryable' RETURNING attempt",
                (*self.keys, item.source_id, owner.user_id, owner.conversation_id,
                 item.exchange.observed_at, item.exchange.timezone_name, item.source_sequence, self._binding(item), prewrite),
            ).fetchone()
            tx.execute(
                "UPDATE jothidar_replay SET active_exchange = ? WHERE tenant_id = ? AND agent_id = ?",
                (item.source_id, *self.keys),
            )
            return result["attempt"]

    def _charges(self, tx):
        return tx.execute(
            "SELECT (SELECT carried_microinr FROM jothidar_replay WHERE singleton = 1) "
            "+ COALESCE(SUM(COALESCE(actual_microinr, reserved_microinr)), 0) AS exposure, "
            "SUM(actual_microinr) AS charged, COUNT(*) FILTER (WHERE actual_microinr IS NULL) AS unresolved, "
            "COUNT(*) FILTER (WHERE role = 'writer') AS writer_calls, "
            "COUNT(*) FILTER (WHERE role = 'embedding') AS embedding_calls "
            "FROM jothidar_replay_charges WHERE tenant_id = ? AND agent_id = ?", self.keys,
        ).fetchone()

    def require_same_writer(self, model_id: str) -> None:
        """Half the memories from one writer and half from another could not be judged as either."""
        with self._tx() as tx:
            if tx.execute(
                "SELECT 1 FROM jothidar_replay_charges WHERE tenant_id = ? AND agent_id = ? AND role = 'writer' "
                "AND model_id <> ? LIMIT 1", (*self.keys, model_id),
            ).fetchone():
                raise ProviderCallBlocked("replay_writer_changed")

    def _active_attempt(self, tx, exchange_id: str) -> int:
        return tx.execute(
            "SELECT attempt FROM jothidar_replay_exchanges WHERE tenant_id = ? AND agent_id = ? AND exchange_id = ?",
            (*self.keys, exchange_id),
        ).fetchone()["attempt"]

    def reserve(self, exchange_id: str, call_id: str, role: str, model_id: str, upper_bound: int,
                *, attempt: int = 1) -> None:
        if type(upper_bound) is not int or upper_bound <= 0:
            raise ProviderCallBlocked("replay_price_unavailable")
        with self._tx() as tx:
            state = self._state(tx)
            if (state["paused"] or state["active_exchange"] != exchange_id
                    or self._active_attempt(tx, exchange_id) != attempt):
                raise ProviderCallBlocked("replay_dispatch_not_allowed")
            totals = self._charges(tx)
            if totals["unresolved"]:
                raise ProviderCallUncertain("replay_unresolved_charge")
            if (totals["exposure"] or 0) + upper_bound > CAP_MICROINR:
                raise ProviderCallBlocked("replay_budget_exhausted")
            count = tx.execute(
                "INSERT INTO jothidar_replay_charges (tenant_id, agent_id, exchange_id, call_id, role, "
                "model_id, reserved_microinr) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (*self.keys, exchange_id, call_id, role, model_id, upper_bound),
            ).rowcount
            if not count:
                raise ProviderCallUncertain("replay_duplicate_call")

    def settle(self, call_id: str, actual: int, receipt: UUID) -> None:
        if type(actual) is not int or not 0 <= actual < 2**63 or not isinstance(receipt, UUID):
            raise ProviderCallUncertain("replay_receipt_invalid")
        with self._tx() as tx:
            row = tx.execute(
                "SELECT actual_microinr, receipt_id, reserved_microinr FROM jothidar_replay_charges "
                "WHERE tenant_id = ? AND agent_id = ? AND call_id = ?", (*self.keys, call_id),
            ).fetchone()
            if row is None:
                raise ValueError("Unknown call")
            if row["actual_microinr"] is None:
                tx.execute(
                    "UPDATE jothidar_replay_charges SET actual_microinr = ?, receipt_id = ? "
                    "WHERE tenant_id = ? AND agent_id = ? AND call_id = ?",
                    (actual, receipt, *self.keys, call_id),
                )
            elif (actual, receipt) != (row["actual_microinr"], row["receipt_id"]):
                raise ProviderCallUncertain("replay_receipt_conflict")
            overrun = actual > row["reserved_microinr"]
            if overrun:
                tx.execute("UPDATE jothidar_replay SET paused = 1 WHERE tenant_id = ? AND agent_id = ?", self.keys)
        if overrun:
            raise ProviderCallUncertain("replay_reservation_overrun")

    def finish(self, exchange_id: str, outcome: str | None, *, verification: UUID | None = None,
               attempt: int | None = None) -> None:
        with self._tx() as tx:
            state = self._state(tx)
            if (state["active_exchange"] != exchange_id
                    or (attempt is not None and self._active_attempt(tx, exchange_id) != attempt)):
                raise ValueError("Exchange attempt is not active")
            if verification is not None and not state["paused"]:
                raise ValueError("Pause the replay and stop its worker before reconciling")
            if outcome is not None and self._charges(tx)["unresolved"]:
                raise ProviderCallUncertain("replay_unresolved_charge")
            tx.execute(
                "UPDATE jothidar_replay_exchanges SET state = ?, outcome = ?, "
                "verification_ref = COALESCE(?, verification_ref) "
                "WHERE tenant_id = ? AND agent_id = ? AND exchange_id = ?",
                ("done" if outcome else "interrupted", outcome, verification, *self.keys, exchange_id),
            )
            if outcome is not None:
                tx.execute("UPDATE jothidar_replay SET active_exchange = NULL WHERE tenant_id = ? AND agent_id = ?",
                           self.keys)

    def _retry_verified_unchanged_target(
        self, item: ReplayItem, verification_ref: UUID, *, storage_scope: tuple[str, str],
    ) -> None:
        if not isinstance(verification_ref, UUID):
            raise ValueError("A scoped storage verification reference is required")
        with self._tx() as tx:
            state = self._state(tx)
            if not state["paused"] or state["active_exchange"] != item.source_id:
                raise ValueError("Pause the active exchange and stop its worker before reconciling")
            checkpoint = tx.execute(
                "SELECT person_id, content_binding, prewrite_binding FROM jothidar_replay_exchanges "
                "WHERE tenant_id = ? AND agent_id = ? AND exchange_id = ?", (*self.keys, item.source_id),
            ).fetchone()
            if checkpoint["person_id"] != item.owner.user_id:
                raise ValueError("Storage verification scope differs from the checkpoint")
            self._check_binding(item, checkpoint["content_binding"])
            if self._charges(tx)["unresolved"]:
                raise ProviderCallUncertain("replay_unresolved_charge")
            self._check_storage_state(checkpoint["prewrite_binding"], self._state_binding(tx, *storage_scope))
            tx.execute(
                "UPDATE jothidar_replay_exchanges SET state = 'retryable', verification_ref = ? "
                "WHERE tenant_id = ? AND agent_id = ? AND exchange_id = ?",
                (verification_ref, *self.keys, item.source_id),
            )
            tx.execute(
                "UPDATE jothidar_replay SET active_exchange = NULL WHERE tenant_id = ? AND agent_id = ?",
                self.keys,
            )

    def check_attempt(self, exchange_id: str, attempt: int) -> None:
        """A worker that was replaced while it waited for an answer must not store that answer."""
        with self._tx() as tx:
            if (self._state(tx)["active_exchange"] != exchange_id
                    or self._active_attempt(tx, exchange_id) != attempt):
                raise ProviderCallUncertain("replay_attempt_replaced")

    def settle_unresolved_at_reservation(self, exchange_id: str, reference: UUID) -> int:
        """Close calls whose bill will never be known (a crash, a lost answer) at the most they were allowed to
        cost. The money stays counted against the cap; this only ends the wait, so the exchange can be
        reconciled or tried again. Returns how many calls were closed."""
        if not isinstance(reference, UUID):
            raise ValueError("A billing review reference is required")
        with self._tx() as tx:
            state = self._state(tx)
            if not state["paused"] or state["active_exchange"] != exchange_id:
                raise ValueError("Pause the active exchange and stop its worker before reconciling")
            return tx.execute(
                "UPDATE jothidar_replay_charges SET actual_microinr = reserved_microinr, receipt_id = ? "
                "WHERE tenant_id = ? AND agent_id = ? AND exchange_id = ? AND actual_microinr IS NULL",
                (reference, *self.keys, exchange_id),
            ).rowcount

    def _require_stored(self, exchange_id: str) -> None:
        """Refuse to call an exchange complete when the memory store is exactly as it was before it."""
        from app.companion.jothidar_replay import rehearsal_storage_scope
        from app.companion.release_b_engines.contract import Owner
        with self._tx() as tx:
            row = tx.execute(
                "SELECT person_id, conversation_id, prewrite_binding FROM jothidar_replay_exchanges "
                "WHERE tenant_id = ? AND agent_id = ? AND exchange_id = ?", (*self.keys, exchange_id),
            ).fetchone()
            if self._charges(tx)["unresolved"]:
                raise ProviderCallUncertain("replay_unresolved_charge")
            if row is None or row["prewrite_binding"] is None:   # claimed without a store (journal-only use)
                return
            scope = rehearsal_storage_scope(Owner(*self.keys, row["person_id"], row["conversation_id"]))
            if compare_digest(row["prewrite_binding"], self._state_binding(tx, *scope)):
                raise ProviderCallBlocked("replay_completion_not_stored")

    def reconcile_completed(self, exchange_id: str, verified_storage_ref: UUID) -> None:
        """Record verified completion after the previous worker has stopped. The store itself must show a change:
        an exchange that left nothing behind is tried again instead, never skipped on somebody's word."""
        if not isinstance(verified_storage_ref, UUID):
            raise ValueError("A scoped storage verification reference is required")
        self._require_stored(exchange_id)
        self.finish(exchange_id, "reconciled", verification=verified_storage_ref)

    def withdrawn_people(self, still_there: dict[str, str]) -> set[str]:
        """Who has a replayed message that is no longer there word for word. still_there: exchange id → its text now"""
        with self._tx() as tx:
            return {row["person_id"] for row in self._checkpoints(tx)
                    if row["exchange_id"] not in still_there or not compare_digest(
                        row["content_binding"], self._text_binding(row["exchange_id"], still_there[row["exchange_id"]]))}

    def exchange_states(self) -> list[dict]:
        """Where each exchange stands and whether its money is settled. No chat text."""
        with self._tx() as tx:
            self._state(tx)
            return [dict(row) for row in tx.execute(
                "SELECT e.exchange_id, e.person_id, e.observed_at, e.state, e.outcome, e.attempt, "
                "COUNT(c.call_id) AS calls, COUNT(c.call_id) - COUNT(c.actual_microinr) AS unsettled, "
                "MAX(c.model_id) FILTER (WHERE c.role = 'writer') AS writer_model "
                "FROM jothidar_replay_exchanges e LEFT JOIN jothidar_replay_charges c "
                "USING (tenant_id, agent_id, exchange_id) WHERE e.tenant_id = ? AND e.agent_id = ? "
                "GROUP BY e.tenant_id, e.agent_id, e.exchange_id ORDER BY e.source_sequence", self.keys,
            ).fetchall()]

    def report(self) -> dict:
        with self._tx() as tx:
            state = self._state(tx)
            charges = dict(self._charges(tx))
            counts = tx.execute(
                "SELECT state, COUNT(*) FROM jothidar_replay_exchanges WHERE tenant_id = ? AND agent_id = ? "
                "GROUP BY state", self.keys,
            ).fetchall()
        numbers = {key: int(value or 0) for key, value in charges.items()}
        return {
            **numbers, "carried": int(state["carried_microinr"]), "cap_microinr": CAP_MICROINR,
            "remaining_microinr": max(0, CAP_MICROINR - numbers["exposure"]),
            "paused": bool(state["paused"]), "checkpoints": dict(counts),
        }
