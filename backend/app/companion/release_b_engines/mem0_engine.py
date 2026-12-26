"""Release B memory engine on top of the real Mem0 OSS Native code.

Mem0 keeps its own extraction, dedup and retrieval (``Mem0NativeRuntime`` -> ``Mem0NativeEngine`` ->
``mem0.Memory``). The only things replaced are the two paid hooks: the writer and the embedder forward to
the ``ProviderCalls`` object bound to the current operation. Nothing is pre-extracted or kept in process.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import pathlib
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.companion.memory_v3.contracts import ScopeError
from app.companion.memory_v3.live_providers import WRITER_MODEL
from app.companion.memory_v3.mem0_host import _NoSideNotes
from app.companion.memory_v3.mem0_native import (Mem0NativeEngine, NativeEmbedderBridge,
                                                 NativeWriterAdapter, anril_rules, said_on)
from app.companion.memory_v3.mem0_storage import DedicatedQdrantConfig, StorageConfigError
from app.companion.memory_v3.mem0_native_runtime import Mem0NativeRuntime, RuntimeIdentity
from app.companion.memory_v3.memory_rules import (INVENTED_DATES_KEY, LOSES_TO_KEY, LOST_WORDS_KEY,
                                                    PARTIALLY_OUTDATED_KEY, REPLACES_KEY, SAID_AT_KEY, SLOT_KEY,
                                                    text_key)

from .jobs import JobQueue
from .contract import (Exchange, Owner, ProviderCallBlocked, ProviderCalls, ProviderCallUncertain,
                       RecordView, Retrieved, RetrievedItem, SaveOutcome, WriterSelection)

CLIENT_ID = "release_b_mem0"
LOCAL_COLLECTION = "anril_mem0_release_b_local"
WRITER_TOKENS = 1000


@dataclass
class _Operation:
    """What one save or lookup is allowed to call, and what happened when it did."""

    calls: ProviderCalls
    key_root: str
    model_id: str | None = None
    fixed_embed_key: str | None = None
    writes: int = 0
    answered: int = 0   # writer replies received; a refused write never counts as a writer that ran
    embeds: int = 0
    error: Exception | None = None

    def forward(self, send):
        """Mem0 retries and swallows errors, so the first one is kept and nothing more is sent."""
        if self.error is not None:
            raise self.error
        try:
            return send()
        except Exception as exc:
            self.error = exc
            raise


_OPERATION: ContextVar[_Operation | None] = ContextVar("release_b_mem0_operation", default=None)


def _operation() -> _Operation:
    op = _OPERATION.get()
    if op is None:
        raise RuntimeError("Mem0 may only call a provider inside a Release B operation")
    return op


class WriterTruncated(RuntimeError):
    """The writer stopped at its output limit. Its answer is never used, even when the cut JSON still parses."""

    code = "writer_truncated"


def _no_transport(*_args, **_kwargs):
    raise RuntimeError("Mem0 calls must go through ProviderCalls")


class _Writer(NativeWriterAdapter):
    def __init__(self) -> None:
        # The registry id only satisfies the adapter; the model actually asked for is per operation.
        super().__init__(WRITER_MODEL, transport=_no_transport)

    def generate_response(self, messages, *, scope=None) -> str:
        op = _operation()
        if not op.model_id:
            raise RuntimeError("No writer model is selected for this operation")

        def send():
            op.writes += 1
            reply = op.calls.write(messages, model_id=op.model_id, idempotency_key=f"{op.key_root}:w:{op.writes}",
                                   max_output_tokens=WRITER_TOKENS, json_mode=True)
            if reply.truncated:   # half a list of memories is never saved as if it were the whole answer
                raise WriterTruncated("writer_truncated")
            return reply

        reply = op.forward(send)
        op.answered += 1
        self.model_id = reply.model_id   # Memory Lab reads it straight after, under the engine's write lock
        self.last_usage = {"input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens}
        return reply.text


class _Embedder(NativeEmbedderBridge):
    def __init__(self) -> None:
        # No in-process vector cache: cached hits would shift the numbered idempotency keys on a retry.
        super().__init__(self._send, enable_cache=False)

    def _send(self, text, task):
        op = _operation()
        kind = "query" if task == self.query_task else "document"

        def send():
            op.embeds += 1
            key = (
                op.fixed_embed_key
                if op.fixed_embed_key and op.embeds == 1
                else f"{op.key_root}:e:{op.embeds}"
            )
            return op.calls.embed(text, kind=kind, idempotency_key=key)

        return op.forward(send)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class Mem0ReleaseBEngine:
    """One opened store, shared by every owner. ``ProviderCalls`` is bound per operation."""

    engine_id = "mem0_oss"

    def __init__(self, engine: Mem0NativeEngine, *, environment: str) -> None:
        self.environment = environment
        self._runtime = Mem0NativeRuntime(engine, preference_layer=_NoSideNotes())

    @classmethod
    def open_production(cls, target: Any, environment: str = "production") -> "Mem0ReleaseBEngine":
        """Memories (pgvector) and Mem0's change history in the Release B Postgres schema: nothing on local disk.

        ``target`` is the ``release_b_pg.PgTarget`` the server already opened. A schema that is missing or
        behind refuses to start (``check_ready``). String targets are only for offline legacy comparison.
        """
        if isinstance(target, str):
            return cls._open_legacy_qdrant(target)
        from app.companion import release_b_pg
        release_b_pg.check_ready(target)
        engine = Mem0NativeEngine(postgres=target, embedder=_Embedder(), writer=_Writer())
        return cls(engine, environment=environment)

    @classmethod
    def _open_legacy_qdrant(cls, environment: str) -> "Mem0ReleaseBEngine":
        """The legacy host's storage rules, in Release B's own directory and collection, so both can be open.

        Built here because ``open_dedicated_engine`` fixes the directory and collection the legacy host uses.
        Keeps a history.db on a volume: the Postgres opener above is what Release B production uses.
        """
        from app.companion.release_b_pg import require_local_allowed
        require_local_allowed("Legacy Qdrant")
        if environment not in ("staging", "production") or os.getenv("MEM0_STORAGE_ENV") != environment:
            raise StorageConfigError("Storage environment is not explicitly configured")
        root = pathlib.Path(os.environ.get("MEM0_HISTORY_ROOT", ""))
        if not root.is_absolute() or not root.is_dir() or root.is_symlink():
            raise StorageConfigError("Provision an absolute persistent history volume first")
        directory = root / "release_b" / environment
        if directory.parent.is_symlink() or directory.is_symlink():
            raise StorageConfigError("Invalid history directory")
        config = DedicatedQdrantConfig(url=os.getenv("MEM0_QDRANT_URL"),
                                       collection_name=f"anril_release_b_mem0_{environment}")
        engine = Mem0NativeEngine(storage_dir=directory, dedicated_storage=config,
                                  embedder=_Embedder(), writer=_Writer())
        return cls(engine, environment=environment)

    @classmethod
    def open_local(cls, storage_dir: pathlib.Path) -> "Mem0ReleaseBEngine":
        """Embedded Qdrant and history.db on disk. Offline tests only."""
        names = (os.getenv(name, "").strip().lower() for name in ("ANRIL_ENV", "ENVIRONMENT"))
        if os.getenv("RENDER") or any(name in ("production", "prod") for name in names):
            raise RuntimeError("Local Mem0 storage is refused in production")
        engine = Mem0NativeEngine(storage_dir=storage_dir, collection_name=LOCAL_COLLECTION,
                                  embedder=_Embedder(), writer=_Writer())
        return cls(engine, environment="offline")

    def _identity(self, owner: Owner) -> RuntimeIdentity:
        return RuntimeIdentity(environment=self.environment, tenant_id=owner.tenant_id, client_id=CLIENT_ID,
                               user_id=owner.user_id, profile_id=owner.user_id, agent_id=owner.agent_id,
                               conversation_id=owner.conversation_id)

    # -- saving --

    def save_exchanges(self, owner: Owner, exchanges: list[Exchange], *, writer: WriterSelection,
                       calls: ProviderCalls, custom_instructions: str = "") -> SaveOutcome:
        out = SaveOutcome(status="nothing_to_store", writers_requested=["single"],
                          completed_exchange_ids=[], stored_ids_by_exchange={})
        try:
            model_id = writer.model_for("single")   # before anything is paid for
        except ValueError:
            out.status, out.code = "failed", "writer_selection_invalid"
            return out
        identity = self._identity(owner)
        begin_exchange = getattr(calls, "begin_exchange", None)
        finish_exchange = getattr(calls, "finish_exchange", None)
        for exchange in exchanges:
            if begin_exchange is not None and not begin_exchange(exchange.exchange_id):
                out.status, out.code = "blocked", "exchange_write_not_claimed"
                return out
            first_new = len(out.stored_ids)
            if custom_instructions:
                status, code = self._save_one(identity, exchange, model_id, calls, out,
                                              custom_instructions=custom_instructions)
            else:
                status, code = self._save_one(identity, exchange, model_id, calls, out)
            out.stored_ids_by_exchange[exchange.exchange_id] = out.stored_ids[first_new:]
            if status in ("blocked", "uncertain", "failed"):
                out.status, out.code = status, code
                if status == "uncertain":
                    out.uncertain_exchange_id = exchange.exchange_id
                return out   # later exchanges are not sent; the caller decides about a retry
            out.completed_exchange_ids.append(exchange.exchange_id)
            if finish_exchange is not None:
                finish_exchange(exchange.exchange_id)
            out.code = code or out.code
        if out.stored_ids or out.updated_ids or out.deleted_ids:
            out.status, out.code = "stored", None
        return out

    def _save_one(self, identity, exchange, model_id, calls, out, *,
                  custom_instructions: str = "") -> tuple[str, str | None]:
        messages = [{"role": "user", "content": exchange.user_text},
                    {"role": "assistant", "content": exchange.assistant_text}]
        op = _Operation(calls=calls, key_root=exchange.exchange_id, model_id=model_id)
        token = _OPERATION.set(op)
        result: dict[str, Any] = {}
        failure: Exception | None = None
        try:
            with said_on(exchange.said_on, exchange.observed_at), anril_rules(
                exchange.user_text, custom_instructions=custom_instructions
            ):
                result = self._runtime.ingest_messages(identity, messages,
                                                       message_id=exchange.exchange_id)["native_result"]
        except Exception as exc:
            failure = exc
        finally:
            _OPERATION.reset(token)

        status = result.get("native_status")
        out.llm_calls += result.get("llm_calls", 0)
        out.embed_calls += result.get("embed_calls", 0)
        trace = ["Mem0NativeRuntime.ingest_messages"]
        if result and status != "deduplicated":
            trace += ["Mem0NativeEngine.add_messages", "mem0.Memory.add"]
        out.native_trace += [name for name in trace if name not in out.native_trace]
        if op.answered and "single" not in out.writers_ran:
            out.writers_ran.append("single")
        buckets = {
            "ADD": out.stored_ids,
            "UPDATE": out.updated_ids,
            "DELETE": out.deleted_ids,
            "NONE": out.ignored_ids,
        }
        for row in result.get("results") or []:
            event_name = str(row.get("event", "ADD")).upper()
            item_id = str(row.get("id") or "")
            if item_id and (bucket := buckets.get(event_name)) is not None:
                bucket.append(item_id)
            if event_name in buckets:
                out.extraction_events.append({
                    "event": event_name,
                    "id": item_id or None,
                    "exchange_id": exchange.exchange_id,
                })

        error = op.error or failure
        if isinstance(error, ProviderCallUncertain):
            return "uncertain", error.code
        if isinstance(error, ProviderCallBlocked):
            return "blocked", error.code
        if isinstance(error, WriterTruncated):
            return "failed", error.code
        if error is not None:
            return "failed", type(error).__name__
        if status == "ok":
            return "stored", None
        if status in ("no_memory", "deduplicated"):
            return "nothing_to_store", status if status == "deduplicated" else None
        return "failed", status or "unclear"

    # -- reading --

    def retrieve(self, owner: Owner, query: str, *, calls: ProviderCalls, now: datetime,
                 limit: int = 8) -> Retrieved:
        identity = self._identity(owner)
        digest = hashlib.sha256(json.dumps([identity.idempotency_key("query"), query, now.isoformat()],
                                           ensure_ascii=False).encode("utf-8")).hexdigest()
        op = _Operation(calls=calls, key_root=f"mem0-q-{digest[:32]}")
        token = _OPERATION.set(op)
        try:
            # The two steps of Mem0NativeRuntime.retrieve_context, kept apart so scores survive
            # without paying for a second lookup.
            views = self._runtime.search(identity, query, top_k=limit, threshold=0.0)
            block = self._runtime.adapter.build_reply_context(identity.to_scope(), views)
            context_text = block.context_text
            if views:
                # Note any recalled memory that a newer card flagged as partially outdated (unsafe split refused).
                flagged_keys: set[str] = set()
                for row in self._runtime.engine.get_all(identity.to_scope()):
                    kept = row.get("metadata") or {}
                    flagged_keys.update(kept.get(PARTIALLY_OUTDATED_KEY) or ())
                if flagged_keys:
                    for v in views:
                        if text_key(v.text) in flagged_keys and v.text in context_text:
                            context_text = context_text.replace(
                                v.text,
                                f"{v.text} [partially outdated — verify before stating as current]",
                                1,
                            )
        except Exception as exc:
            if op.error is not None and op.error is not exc:
                raise op.error from exc
            raise
        finally:
            _OPERATION.reset(token)
        if op.error is not None:
            raise op.error
        return Retrieved(context_text=context_text,
                         items=[RetrievedItem(v.native_id, v.text, v.score, v.observed_at or (v.native_metadata or {}).get("created_at")) for v in views],
                         embed_calls=op.embeds,
                         native_trace=["Mem0NativeRuntime.search", "Mem0NativeEngine.search", "mem0.Memory.search",
                                       "Mem0NativeCommonAdapter.build_reply_context"])

    def list_records(self, owner: Owner) -> list[RecordView]:
        rows = self._runtime.engine.get_all(self._identity(owner).to_scope())
        outdated_at_by_key: dict[str, str] = {}
        for row in rows:
            kept = row.get("metadata") or {}
            marker_time = str(kept.get(SAID_AT_KEY) or row.get("created_at") or "")
            for ref in kept.get(PARTIALLY_OUTDATED_KEY) or ():
                prev = outdated_at_by_key.get(ref)
                if prev is None or (marker_time and marker_time > prev):
                    outdated_at_by_key[ref] = marker_time
        result: list[RecordView] = []
        for row in rows:
            kept = row.get("metadata") or {}
            text = str(row.get("memory") or "")
            tkey = text_key(text)
            is_partial = tkey in outdated_at_by_key
            result.append(RecordView(
                record_id=str(row["id"]),
                text=text,
                created_at=row.get("created_at"),
                slot=kept.get(SLOT_KEY),
                said_at=kept.get(SAID_AT_KEY),
                replaces=tuple(kept.get(REPLACES_KEY) or ()),
                loses_to=tuple(kept.get(LOSES_TO_KEY) or ()),
                lost_words=tuple(kept.get(LOST_WORDS_KEY) or ()),
                partially_outdated_refs=tuple(kept.get(PARTIALLY_OUTDATED_KEY) or ()),
                partially_outdated=is_partial,
                outdated_at=(outdated_at_by_key.get(tkey) or None) if is_partial else None,
                invented_dates=tuple(kept.get(INVENTED_DATES_KEY) or ()),
            ))
        return result

    def fact_history(self, owner: Owner, record_id: str, *, include_details: bool = False) -> list[dict]:
        """Return dates and operations by default. When `include_details=True`, also include
        previous/current values and source metadata for an authorised view of a live memory
        (deleted/forgotten memories already have their history scrubbed)."""
        rows = self._runtime.engine.history(self._identity(owner).to_scope(), record_id)
        if not include_details:
            return [{"event": row["event"], "at": row.get("updated_at") or row.get("created_at")}
                    for row in rows if row.get("event") in ("ADD", "UPDATE")]
        out: list[dict] = []
        for row in rows:
            ev = row.get("event")
            if ev not in ("ADD", "UPDATE", "DELETE"):
                continue
            out.append({
                "event": ev,
                "at": row.get("updated_at") or row.get("created_at"),
                "old_memory": row.get("old_memory"),
                "new_memory": row.get("new_memory"),
                "actor_id": row.get("actor_id"),
                "role": row.get("role"),
            })
        return out

    def correct_fact(
        self,
        owner: Owner,
        record_id: str,
        expected: str,
        text: str,
        *,
        calls: ProviderCalls,
        expiration_date: str | None = None,
        update_expiration: bool = False,
    ) -> str:
        """Use the scoped native update and the normal metered embedding provider."""
        native = self._runtime.engine
        scope = self._identity(owner).to_scope()
        transaction = (native._pgmod.correction_transaction(native._pg, owner.tenant_id)
                       if native._pg is not None else nullcontext())
        with native._lock, transaction as tx:
            if tx is not None:
                who = (owner.tenant_id, owner.agent_id, owner.user_id)
                if not tx.try_lock(JobQueue._claim_key(*who)) or tx.execute(
                    "SELECT 1 FROM rb_jobs WHERE tenant_id=? AND agent_id=? AND user_id=? "
                    "AND state IN ('pending','leased') LIMIT 1", who,
                ).fetchone():
                    raise ValueError("Memory save in progress")
            current = native.get(scope, record_id)
            if not current or current.get("memory") != expected:
                raise ValueError("Memory changed")
            if expected == text and not update_expiration:
                return text
            existing_meta = current.get("metadata") or {}
            next_meta: dict[str, Any] = {
                SAID_AT_KEY: datetime.now(timezone.utc).isoformat(),
                REPLACES_KEY: [],
                LOSES_TO_KEY: [],
                LOST_WORDS_KEY: [],
                PARTIALLY_OUTDATED_KEY: [],
                INVENTED_DATES_KEY: [],
                "anril_edit_source": "owner_edit",
            }
            if update_expiration:
                if expiration_date is not None:
                    next_meta["expiration_date"] = expiration_date
            elif existing_meta.get("expiration_date") is not None:
                next_meta["expiration_date"] = existing_meta["expiration_date"]
            revision = [
                owner.tenant_id,
                owner.agent_id,
                owner.user_id,
                record_id,
                current.get("updated_at"),
                expected,
                text,
                next_meta.get("expiration_date"),
            ]
            key = hashlib.sha256(json.dumps(revision, default=str).encode()).hexdigest()
            op = _Operation(calls=calls, key_root=f"edit-{key[:32]}")
            # Mem0 logs the full replacement text. Filter only this operation.
            logger = logging.getLogger("mem0.memory.main")
            def keep_other_operations(record):
                return _OPERATION.get() is not op
            logger.addFilter(keep_other_operations)
            token = _OPERATION.set(op)
            try:
                updated = native.update(scope, record_id, text=text, metadata=next_meta)
            finally:
                _OPERATION.reset(token)
                logger.removeFilter(keep_other_operations)
            if op.error is not None:
                raise op.error
            if updated.get("memory") != text:
                raise ValueError("Correction was not saved")
            return updated["memory"]

    # -- direct non-inference import (migration) --

    def import_records(
        self,
        owner: Owner,
        records: list[dict[str, Any]],
        *,
        migration_id: str,
        calls: ProviderCalls,
    ) -> dict[str, Any]:
        """Import pre-existing memory facts directly (`infer=False`, zero LLM calls).

        Each record dict must include `source_record_id` (or `record_id`) and `text`, and may
        include `metadata`, `created_at`, `expiration_date`, and `import_key`.
        Uses `ProviderCalls.embed(..., kind='document', idempotency_key=f'mig:{migration_id}:{source_record_id}')`.
        """
        identity = self._identity(owner)
        imported: list[dict[str, Any]] = []
        already_imported: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        total_embeds = 0
        total_llms = 0

        for rec in records:
            src_id = str(rec.get("source_record_id") or rec.get("record_id") or "").strip()
            text = str(rec.get("text") or "")
            if not src_id:
                failed.append({"source_record_id": "", "code": "missing_source_record_id", "error": "Missing source_record_id"})
                continue
            explicit_key = str(rec.get("import_key") or "").strip()
            idem_key = f"mig:{explicit_key}" if explicit_key else f"mig:{migration_id}:{src_id}"
            attempt = rec.get("embed_attempt")
            if isinstance(attempt, int) and not isinstance(attempt, bool) and attempt > 1:
                idem_key = f"{idem_key}:a{attempt}"     # a retry pays under its own key; Mem0 dedupes by import key
            op = _Operation(calls=calls, key_root=idem_key, model_id=None, fixed_embed_key=idem_key)
            token = _OPERATION.set(op)
            try:
                res = self._runtime.import_fact(
                    identity,
                    text,
                    source_record_id=src_id,
                    migration_id=migration_id,
                    metadata=rec.get("metadata"),
                    created_at=rec.get("created_at"),
                    expiration_date=rec.get("expiration_date"),
                    import_key=rec.get("import_key"),
                )
            except Exception as exc:
                err = op.error or exc
                code = getattr(err, "code", None) or type(err).__name__
                failed.append({"source_record_id": src_id, "code": str(code), "error": str(err)})
                continue
            finally:
                _OPERATION.reset(token)

            total_embeds += int(res.get("embed_calls", 0))
            total_llms += int(res.get("llm_calls", 0))
            entry = {
                "source_record_id": src_id,
                "id": str(res["id"]),
                "status": res["status"],
                "import_key": res.get("import_key"),
            }
            if res.get("status") == "already_imported":
                already_imported.append(entry)
            else:
                imported.append(entry)

        return {
            "migration_id": migration_id,
            "imported": imported,
            "already_imported": already_imported,
            "failed": failed,
            "embed_calls": total_embeds,
            "llm_calls": total_llms,
        }

    def list_imported_records(
        self,
        owner: Owner,
        *,
        migration_id: str | None = None,
        include_expired: bool = True,
    ) -> list[dict[str, Any]]:
        """List records imported directly into this engine strictly for `owner`."""
        return self._runtime.list_imported_records(
            self._identity(owner),
            migration_id=migration_id,
            include_expired=include_expired,
        )

    # -- forgetting --

    def forget_one(self, owner: Owner, record_id: str) -> bool:
        try:
            return bool(self._runtime.engine.delete(self._identity(owner).to_scope(), record_id)["deleted"])
        except ScopeError:   # somebody else's record: left alone
            return False

    def forget_all(self, owner: Owner, *, all_agents: bool = False) -> int:
        scope = self._identity(owner).to_scope()
        return self._runtime.engine.delete_scope(scope, user_level=all_agents)["deleted_count"]

    def erase_partition(self, tenant_id: str, agent_id: str | None = None) -> int:
        """Everything stored for one client, or one of its characters, whoever it is about. Raises if any is left."""
        namespace = self._identity(Owner(tenant_id, agent_id or "*", "*")).recall_namespace
        return self._runtime.engine.delete_partition(namespace=namespace, tenant_id=tenant_id,
                                                     agent_id=agent_id)["deleted_count"]

    def expire_messages(self, tenant_id: str, agent_id: str, cutoff: datetime) -> int:
        """Mem0 keeps each person's last ten chat messages as context: delete the ones older than ``cutoff``."""
        namespace = self._identity(Owner(tenant_id, agent_id, "*")).recall_namespace
        return self._runtime.engine.expire_messages(namespace=namespace, tenant_id=tenant_id, agent_id=agent_id,
                                                    cutoff=_aware(cutoff))

    def expire_before(self, owner: Owner, cutoff: datetime) -> int:
        removed = 0
        for record in self.list_records(owner):
            if record.created_at and _aware(datetime.fromisoformat(record.created_at)) < _aware(cutoff):
                removed += self.forget_one(owner, record.record_id)
        return removed

    def verify_absent(self, owner: Owner, record_ids: list[str]) -> bool:
        scope = self._identity(owner).to_scope()
        wanted = {str(i) for i in record_ids}
        if wanted & {record.record_id for record in self.list_records(owner)}:
            return False
        for record_id in wanted:
            try:
                if self._runtime.engine.get(scope, record_id) is not None:
                    return False
            except ScopeError:   # still stored under another scope, so it cannot be called gone
                return False
        return True

    def close(self) -> None:
        self._runtime.close()
