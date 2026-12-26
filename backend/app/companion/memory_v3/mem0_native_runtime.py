"""Phase 3B Mem0 Native runtime integration (default-OFF, zero silent fallback).

Wires the full opt-in path:
    Conversation -> Engine selection -> Mem0NativeEngine(infer=True)
                 -> Persistent storage -> Mem0NativeCommonAdapter(enable_classification=False)
                 -> ReplyContextBlock

Safety invariants:
1. Feature flag ``MEM0_NATIVE_RUNTIME_FLAG`` defaults to ``False``. When disabled,
   ``select_runtime_engine()`` returns ``None`` immediately without importing ``mem0``
   or touching existing ``card`` / ``pilot`` engines.
2. Zero silent fallback: when enabled, any missing/unconfigured engine, writer, or
   embedder raises ``ProviderUnavailableError``. Never falls back to OpenAI or any
   other memory engine.
3. Preserves native Mem0 intelligence: no mandatory add-on extraction, no mandatory
   classification (default ``False``), no post-extraction rewriting, no forced
   semantic/episodic/procedural conversion, no second extraction call, and no
   forced reranking.
4. Full identity boundary:
       (environment, tenant_id, client_id, user_id, profile_id, agent_id,
        conversation_id, session_id, engine)
   - Idempotency tokens include ``conversation_id`` and ``session_id`` so two
     different conversations reusing an external message ID (e.g. ``"m1"``) never
     collide or suppress each other.
   - Memory recall for the same authorised user shares the boundary
     ``(environment, tenant_id, client_id, user_id, profile_id, agent_id, engine)``,
     enabling legitimate cross-session recall while blocking cross-tenant,
     cross-user, cross-profile, cross-agent, cross-client, cross-env, and
     cross-engine leakage.
5. Honest optional-dependency reporting: inspects ``fastembed``, ``spacy``,
   ``rank_bm25``, ``mem0``, and ``qdrant_client`` without claiming full hybrid
   search when optional packages are missing.
"""

from __future__ import annotations

from app.companion import request_diagnostics
from app.companion import memory_lab as lab

import asyncio
import hashlib
import importlib.util
import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .contracts import ProviderUnavailableError, Scope, ScopeError
from .native_adapter import (
    CommonMemoryView,
    Mem0NativeCommonAdapter,
    Mem0NativeEngineProtocol,
    ReplyContextBlock,
    SharedPreferenceLayer,
)

MEM0_NATIVE_RUNTIME_FLAG = "mem0_native_runtime_enabled"
MEM0_NATIVE_ENGINE_NAME = "mem0_native"
DEFAULT_RUNTIME_FLAG_VALUE = False


# ---------------------------------------------------------------------------
# Honest optional dependency inspection
# ---------------------------------------------------------------------------


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def get_optional_deps_status() -> dict[str, Any]:
    """Inspect optional Mem0 runtime dependencies honestly (never over-claims)."""
    mem0_ok = _has_module("mem0")
    qdrant_ok = _has_module("qdrant_client")
    fastembed_ok = _has_module("fastembed")
    spacy_ok = _has_module("spacy")
    bm25_ok = _has_module("rank_bm25")
    hybrid_ok = bool(fastembed_ok and bm25_ok)

    missing: list[str] = []
    if not mem0_ok:
        missing.append("mem0")
    if not qdrant_ok:
        missing.append("qdrant_client")
    if not fastembed_ok:
        missing.append("fastembed")
    if not spacy_ok:
        missing.append("spacy")
    if not bm25_ok:
        missing.append("rank_bm25")

    notes: list[str] = []
    if not hybrid_ok:
        notes.append(
            "Full hybrid search (dense + sparse/BM25) is unavailable because "
            "fastembed and/or rank_bm25 is not installed; retrieval uses dense vector search only."
        )
    if not spacy_ok:
        notes.append(
            "spaCy entity extraction/boost is unavailable because spacy is not installed."
        )

    return {
        "mem0_available": mem0_ok,
        "qdrant_client_available": qdrant_ok,
        "fastembed_available": fastembed_ok,
        "spacy_available": spacy_ok,
        "rank_bm25_available": bm25_ok,
        "hybrid_search_available": hybrid_ok,
        "entity_boost_available": spacy_ok,
        "bm25_available": bm25_ok,
        "missing_optional_deps": tuple(missing),
        "notes": tuple(notes),
    }


OPTIONAL_DEPS_STATUS: dict[str, Any] = get_optional_deps_status()


# ---------------------------------------------------------------------------
# Feature flag resolution (strictly disabled by default)
# ---------------------------------------------------------------------------


def is_mem0_native_runtime_enabled(
    *,
    flag_enabled: bool | None = None,
    companion: Mapping[str, Any] | None = None,
    tenant_flags: Mapping[str, Any] | None = None,
) -> bool:
    """Resolve ``mem0_native_runtime_enabled`` with default ``False``."""
    if flag_enabled is not None:
        return flag_enabled is True
    if isinstance(tenant_flags, Mapping) and MEM0_NATIVE_RUNTIME_FLAG in tenant_flags:
        return tenant_flags[MEM0_NATIVE_RUNTIME_FLAG] is True
    if isinstance(companion, Mapping) and MEM0_NATIVE_RUNTIME_FLAG in companion:
        return companion[MEM0_NATIVE_RUNTIME_FLAG] is True
    env_val = os.getenv("ANRIL_MEM0_NATIVE_RUNTIME_ENABLED", "")
    if env_val.strip().lower() in ("1", "true", "yes", "on"):
        return True
    return DEFAULT_RUNTIME_FLAG_VALUE


# ---------------------------------------------------------------------------
# Full identity boundary (8 parts + engine)
# ---------------------------------------------------------------------------


def _require_part(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ScopeError(f"Identity field {name!r} must be a non-empty string, got {value!r}")
    return value.strip()


def _optional_part(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ScopeError(
            f"Optional identity field {name!r} must be None or a non-empty string, got {value!r}"
        )
    return value.strip()


@dataclass(frozen=True)
class RuntimeIdentity:
    """Full identity boundary separating conversation idempotency from user recall.

    Parts:
      - ``environment``: deployment/test environment (e.g. ``"offline"``, ``"staging"``, ``"production"``)
      - ``tenant_id``: Anril business tenant
      - ``client_id``: client / namespace partition (maps to ``Scope.namespace``)
      - ``user_id``: authorised end user inside tenant
      - ``profile_id``: family/sub-profile under user
      - ``agent_id``: companion / agent identifier
      - ``conversation_id``: optional conversation ID (scoped on idempotency, open for user recall)
      - ``session_id``: optional session ID (scoped on idempotency, open for user recall)
      - ``engine``: memory engine identifier (default ``"mem0_native"``)
    """

    environment: str
    tenant_id: str
    client_id: str
    user_id: str
    profile_id: str
    agent_id: str
    conversation_id: str | None = None
    session_id: str | None = None
    engine: str = MEM0_NATIVE_ENGINE_NAME

    def __post_init__(self) -> None:
        object.__setattr__(self, "environment", _require_part("environment", self.environment))
        object.__setattr__(self, "tenant_id", _require_part("tenant_id", self.tenant_id))
        object.__setattr__(self, "client_id", _require_part("client_id", self.client_id))
        object.__setattr__(self, "user_id", _require_part("user_id", self.user_id))
        object.__setattr__(self, "profile_id", _require_part("profile_id", self.profile_id))
        object.__setattr__(self, "agent_id", _require_part("agent_id", self.agent_id))
        object.__setattr__(
            self, "conversation_id", _optional_part("conversation_id", self.conversation_id)
        )
        object.__setattr__(self, "session_id", _optional_part("session_id", self.session_id))
        object.__setattr__(self, "engine", _require_part("engine", self.engine))

    @property
    def recall_namespace(self) -> str:
        """Namespace encoding ``(environment, engine, client_id)`` to prevent cross-env/engine recall."""
        parts = [self.environment, self.engine, self.client_id]
        if any(":" in part for part in parts):
            return "v2-" + hashlib.sha256(json.dumps(parts).encode()).hexdigest()
        return ":".join(parts)

    def to_scope(self) -> Scope:
        """Build the Anril ``Scope`` enforcing environment, client, and engine isolation."""
        return Scope(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            profile_id=self.profile_id,
            agent_id=self.agent_id,
            conversation_id=self.conversation_id,
            namespace=self.recall_namespace,
        )

    def user_recall_key(self) -> str:
        """Boundary key for legitimate cross-session memory recall for the same authorised user."""
        payload = json.dumps(
            [
                self.environment,
                self.tenant_id,
                self.client_id,
                self.user_id,
                self.profile_id,
                self.agent_id,
                self.engine,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def idempotency_key(self, message_id: str) -> str:
        """Conversation- and session-scoped idempotency key for message ingestion."""
        mid = _require_part("message_id", message_id)
        payload = json.dumps(
            [
                self.environment,
                self.tenant_id,
                self.client_id,
                self.user_id,
                self.profile_id,
                self.agent_id,
                self.conversation_id or "",
                self.session_id or "",
                self.engine,
                mid,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def assert_same_recall_boundary(self, other: "RuntimeIdentity") -> None:
        """Allow cross-session/cross-conversation recall ONLY for the exact same authorised boundary."""
        if not isinstance(other, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(other).__name__}")
        if (
            self.environment != other.environment
            or self.tenant_id != other.tenant_id
            or self.client_id != other.client_id
            or self.user_id != other.user_id
            or self.profile_id != other.profile_id
            or self.agent_id != other.agent_id
            or self.engine != other.engine
        ):
            raise ScopeError(
                "Cross-boundary access blocked: identity mismatch across "
                "(environment, tenant_id, client_id, user_id, profile_id, agent_id, engine)."
            )

    def assert_exact_match(self, other: "RuntimeIdentity") -> None:
        """Require exact match on all 9 identity fields including conversation_id and session_id."""
        self.assert_same_recall_boundary(other)
        if self.conversation_id != other.conversation_id or self.session_id != other.session_id:
            raise ScopeError(
                "Exact identity mismatch: conversation_id or session_id differs."
            )

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "tenant_id": self.tenant_id,
            "client_id": self.client_id,
            "user_id": self.user_id,
            "profile_id": self.profile_id,
            "agent_id": self.agent_id,
            "conversation_id": self.conversation_id,
            "session_id": self.session_id,
            "engine": self.engine,
        }


# ---------------------------------------------------------------------------
# Mem0 Native Runtime (preserves native intelligence, zero silent fallback)
# ---------------------------------------------------------------------------

_REQUIRED_ENGINE_METHODS: tuple[str, ...] = (
    "add_messages",
    "search",
    "get",
    "get_all",
    "update",
    "delete",
    "delete_scope",
    "history",
    "get_capabilities",
)


def _validate_native_engine(engine: Any) -> Mem0NativeEngineProtocol:
    if engine is None:
        raise ProviderUnavailableError(
            "Mem0NativeEngine is required when mem0_native_runtime_enabled=True; "
            "silent fallback to another engine is forbidden."
        )
    missing = [m for m in _REQUIRED_ENGINE_METHODS if not callable(getattr(engine, m, None))]
    if missing:
        raise ProviderUnavailableError(
            f"Configured Mem0 engine is incomplete (missing: {', '.join(missing)}); "
            "silent fallback is forbidden."
        )
    # Check explicit embedder/writer/llm attributes when present on Mem0NativeEngine.
    if hasattr(engine, "embedder") and getattr(engine, "embedder") is None:
        raise ProviderUnavailableError(
            "Configured Mem0 engine has no embedder; silent fallback is forbidden."
        )
    if hasattr(engine, "writer") and hasattr(engine, "_llm_fn"):
        if getattr(engine, "writer") is None and getattr(engine, "_llm_fn") is None:
            raise ProviderUnavailableError(
                "Configured Mem0 engine has no writer or llm_fn; silent fallback is forbidden."
            )
    return engine


class Mem0NativeRuntime:
    """Thin runtime wrapper connecting Anril engine selection to native Mem0 OSS 2.2.1.

    Routes:
        messages -> Mem0NativeCommonAdapter(enable_classification=False)
                 -> Mem0NativeEngine(infer=True) -> persistent storage
                 -> ReplyContextBlock
    """

    def __init__(
        self,
        engine: Mem0NativeEngineProtocol,
        *,
        enable_classification: bool = False,
        preference_layer: SharedPreferenceLayer | None = None,
        privacy_mode: str | None = None,
    ) -> None:
        self._engine = _validate_native_engine(engine)
        self.enable_classification = bool(enable_classification)
        self.adapter = Mem0NativeCommonAdapter(
            self._engine,
            enable_classification=self.enable_classification,
            preference_layer=preference_layer,
            privacy_mode=privacy_mode,
        )
        self._seen_idempotency_keys: set[str] = set()
        self._delivery_locks = tuple(threading.Lock() for _ in range(64))
        self._lock = threading.RLock()

    @property
    def engine(self) -> Mem0NativeEngineProtocol:
        return self._engine

    def ingest_messages(
        self,
        identity: RuntimeIdentity,
        messages: Sequence[Mapping[str, Any]],
        *,
        message_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        expiration_date: str | None = None,
        companion_metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Ingest messages through native Mem0 ``infer=True`` with conversation-scoped idempotency."""
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        # Concurrent redeliveries must observe the first outcome before deciding
        # whether to retry. Locks are bounded and shared only within this runtime.
        key = identity.idempotency_key(message_id) if message_id is not None else identity.user_recall_key()
        with self._delivery_locks[int(key[:2], 16) % len(self._delivery_locks)]:
            return self._ingest_once(identity, messages, message_id, metadata, expiration_date, companion_metadata)

    def _ingest_once(self, identity, messages, message_id, metadata, expiration_date, companion_metadata):
        scope = identity.to_scope()

        # Optional idempotency guard keyed by full 9-part identity (includes conversation_id & session_id).
        idem_key: str | None = None
        if message_id is not None:
            idem_key = identity.idempotency_key(message_id)
            with self._lock:
                if idem_key in self._seen_idempotency_keys:
                    lab.emit(scope, "mem0_oss", "exact_text_dedup", "passed", message=message_id, code="duplicate")
                    return {
                        "deduplicated": True,
                        "idempotency_key": idem_key,
                        "identity": identity.to_safe_dict(),
                        "native_result": {"results": [], "native_status": "deduplicated"},
                        "native_ids": [],
                        "views": [],
                        "preferences_captured": [],
                        "future_plan_detected": False,
                        "future_plans": [],
                        "outgoing_reminder_created": False,
                    }

        result = self.adapter.ingest_messages(
            scope,
            messages,
            metadata=metadata,
            expiration_date=expiration_date,
            companion_metadata=companion_metadata,
        )

        # Record idempotency key only after successful native call.
        native_status = (result.get("native_result") or {}).get("native_status")
        if idem_key is not None and native_status not in ("error", "partial", "malformed_llm_output"):
            with self._lock:
                self._seen_idempotency_keys.add(idem_key)

        return {
            **result,
            "deduplicated": False,
            "idempotency_key": idem_key,
            "identity": identity.to_safe_dict(),
        }

    def search(
        self,
        identity: RuntimeIdentity,
        query: str,
        *,
        top_k: int = 20,
        threshold: float = 0.0,
        filters: Mapping[str, Any] | None = None,
        explain: bool = True,
        show_expired: bool = False,
    ) -> list[CommonMemoryView]:
        """Search memories across authorised sessions for the same identity boundary."""
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        return self.adapter.search(
            identity.to_scope(),
            query,
            top_k=top_k,
            threshold=threshold,
            filters=filters,
            explain=explain,
            show_expired=show_expired,
        )

    def retrieve_context(
        self,
        identity: RuntimeIdentity,
        query: str,
        *,
        top_k: int = 20,
        threshold: float = 0.0,
        filters: Mapping[str, Any] | None = None,
        explain: bool = True,
        show_expired: bool = False,
    ) -> ReplyContextBlock:
        """Retrieve memories and build a ``ReplyContextBlock`` with active preferences."""
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        return self.adapter.retrieve_context(
            identity.to_scope(),
            query,
            top_k=top_k,
            threshold=threshold,
            filters=filters,
            explain=explain,
            show_expired=show_expired,
        )

    def delete_memory(self, identity: RuntimeIdentity, memory_id: str) -> dict[str, Any]:
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        return self.adapter.delete_memory(identity.to_scope(), memory_id)

    def forget_profile(self, identity: RuntimeIdentity) -> dict[str, Any]:
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        return self.adapter.forget_profile(identity.to_scope())

    def forget_user(self, identity: RuntimeIdentity) -> dict[str, Any]:
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        return self.adapter.forget_user(identity.to_scope())

    def import_fact(
        self,
        identity: RuntimeIdentity,
        text: str,
        *,
        source_record_id: str,
        migration_id: str,
        metadata: Mapping[str, Any] | None = None,
        created_at: str | None = None,
        expiration_date: Any = None,
        import_key: str | None = None,
    ) -> dict[str, Any]:
        """Direct non-inference import (`infer=False`) scoped strictly to `identity`."""
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        fn = getattr(self._engine, "import_fact", None)
        if not callable(fn):
            raise ProviderUnavailableError(
                "Configured Mem0 engine does not support direct non-inference import_fact."
            )
        return fn(
            identity.to_scope(),
            text,
            source_record_id=source_record_id,
            migration_id=migration_id,
            metadata=dict(metadata) if metadata is not None else None,
            created_at=created_at,
            expiration_date=expiration_date,
            import_key=import_key,
        )

    def list_imported_records(
        self,
        identity: RuntimeIdentity,
        *,
        migration_id: str | None = None,
        include_expired: bool = True,
    ) -> list[dict[str, Any]]:
        """List direct-imported records strictly within `identity`."""
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        fn = getattr(self._engine, "list_imported_records", None)
        if not callable(fn):
            raise ProviderUnavailableError(
                "Configured Mem0 engine does not support list_imported_records."
            )
        return fn(
            identity.to_scope(),
            migration_id=migration_id,
            include_expired=include_expired,
        )

    def export_memories(self, identity: RuntimeIdentity, *, limit: int | None = None) -> dict[str, Any]:
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        return self.adapter.export_memories(identity.to_scope(), limit=limit)

    def inspect_memory(self, identity: RuntimeIdentity, memory_id: str) -> dict[str, Any] | None:
        if not isinstance(identity, RuntimeIdentity):
            raise ScopeError(f"Expected RuntimeIdentity, got {type(identity).__name__}")
        return self.adapter.inspect_memory(identity.to_scope(), memory_id)

    def get_capabilities(self) -> dict[str, Any]:
        """Return honest runtime capabilities including optional dependency status."""
        deps = get_optional_deps_status()
        adapter_caps = self.adapter.get_capabilities()
        return {
            "runtime": "mem0_native_runtime",
            "flag_name": MEM0_NATIVE_RUNTIME_FLAG,
            "flag_default": DEFAULT_RUNTIME_FLAG_VALUE,
            "engine": MEM0_NATIVE_ENGINE_NAME,
            "adapter": adapter_caps,
            "classification_enabled": self.enable_classification,
            "mandatory_ninai_extraction": False,
            "mandatory_classification": False,
            "post_extraction_rewriting": False,
            "forced_category_conversion": False,
            "second_extraction_call": False,
            "forced_reranking": False,
            "silent_fallback_allowed": False,
            "cross_session_user_recall": True,
            "conversation_scoped_idempotency": True,
            "optional_deps": deps,
            "hybrid_search_available": deps["hybrid_search_available"],
        }

    def close(self) -> None:
        closer = getattr(self._engine, "close", None)
        if callable(closer):
            closer()


# ---------------------------------------------------------------------------
# Anril-style session handle returned by select_runtime_engine()
# ---------------------------------------------------------------------------


@dataclass
class RuntimeSession:
    """Session handle mirroring ``pilot.Session`` for Mem0 Native runtime integration."""

    runtime: Mem0NativeRuntime
    identity: RuntimeIdentity
    privacy_mode: str | None = None
    strict_lookup = True
    searches: bool = False  # Native retrieval needs no extra Anril rewrite call.
    history: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @property
    def scope(self) -> Scope:
        return self.identity.to_scope()

    def ingest(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        message_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        expiration_date: str | None = None,
        companion_metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.runtime.ingest_messages(
            self.identity,
            messages,
            message_id=message_id,
            metadata=metadata,
            expiration_date=expiration_date,
            companion_metadata=companion_metadata,
        )

    def retrieve_context(
        self,
        query: str,
        *,
        top_k: int = 20,
        threshold: float = 0.0,
        filters: Mapping[str, Any] | None = None,
        explain: bool = True,
        show_expired: bool = False,
    ) -> ReplyContextBlock:
        return self.runtime.retrieve_context(
            self.identity,
            query,
            top_k=top_k,
            threshold=threshold,
            filters=filters,
            explain=explain,
            show_expired=show_expired,
        )

    async def context_for(
        self,
        tenant_id: str,
        companion_id: str,
        end_user_id: str,
        message: str,
        *,
        conversation_id: str | None = None,
        session_id: str | None = None,
        top_k: int = 8,
        threshold: float = 0.0,
        **kwargs: Any,
    ) -> str:
        """Async ``MemoryProvider``/``pilot.Session``-compatible context lookup."""
        probe = RuntimeIdentity(
            environment=self.identity.environment,
            tenant_id=tenant_id,
            client_id=self.identity.client_id,
            user_id=end_user_id,
            profile_id=kwargs.get("profile_id") or self.identity.profile_id,
            agent_id=companion_id,
            conversation_id=conversation_id if conversation_id is not None else self.identity.conversation_id,
            session_id=session_id if session_id is not None else self.identity.session_id,
            engine=self.identity.engine,
        )
        self.identity.assert_same_recall_boundary(probe)
        block = await asyncio.to_thread(
            self.runtime.retrieve_context, probe,
            message,
            top_k=top_k,
            threshold=threshold,
        )
        request_diagnostics.retrieved(prepared=len(block.native_ids))
        lab.prompt_memory(block.native_ids)
        return block.context_text

    def saved_messages(self, user_row, assistant_row) -> tuple[str, list[dict[str, str]]]:
        """The user message id and both texts, once checked to belong to this conversation."""
        if not user_row or not assistant_row:
            raise ProviderUnavailableError("The turn was not saved, so it is not remembered")
        mid = _require_part("message_id", user_row.get("id"))
        messages = []
        for role, row in (("user", user_row), ("assistant", assistant_row)):
            if (row.get("role") != role or row.get("conversation_id") != self.identity.conversation_id
                    or row.get("tenant_id") != self.identity.tenant_id
                    or row.get("companion_id") != self.identity.agent_id
                    or row.get("end_user_id") != self.identity.user_id):
                raise ScopeError("Saved message does not belong to this conversation")
            messages.append({"role": role, "content": _require_part("content", row.get("content"))})
        return mid, messages

    async def record_saved_turn(self, user_row: Mapping[str, Any], assistant_row: Mapping[str, Any],
                                *, said_at: float | None = None, said_on: str | None = None) -> None:
        """Only persist already-masked, successfully saved conversation messages."""
        mid, messages = self.saved_messages(user_row, assistant_row)
        from .mem0_native import said_on as mem0_said_on

        with mem0_said_on(said_on):   # to_thread carries it along
            result = await asyncio.to_thread(self.ingest, messages, message_id=mid)
        if result["native_result"].get("native_status") not in {"ok", "no_memory", "deduplicated"}:
            raise ProviderUnavailableError("Native ingestion failed")

    def forget_profile(self) -> dict[str, Any]:
        return self.runtime.forget_profile(self.identity)

    def forget_user(self) -> dict[str, Any]:
        return self.runtime.forget_user(self.identity)

    def close(self) -> None:
        self.runtime.close()


# ---------------------------------------------------------------------------
# Engine selection entrypoint (matches Anril pilot.select / memory.py style)
# ---------------------------------------------------------------------------


def select_runtime_engine(
    tenant_id: str,
    companion: Mapping[str, Any],
    end_user_id: str,
    conversation_id: str | None = None,
    *,
    flag_enabled: bool | None = None,
    engine_factory: Callable[..., Any] | None = None,
    environment: str = "offline",
    client_id: str = "mem0_native",
    profile_id: str | None = None,
    session_id: str | None = None,
    enable_classification: bool = False,
    preference_layer: SharedPreferenceLayer | None = None,
    privacy_mode: str | None = None,
    tenant_flags: Mapping[str, Any] | None = None,
) -> RuntimeSession | None:
    """Select the Mem0 Native runtime session when explicitly enabled.

    Returns ``None`` immediately when the flag is ``False`` (default) so existing
    engines (``card``, ``pilot``) are completely untouched.

    Raises ``ProviderUnavailableError`` if the flag is ``True`` and the configured
    engine, writer, or embedder is unavailable — zero silent fallback.
    """
    enabled = is_mem0_native_runtime_enabled(
        flag_enabled=flag_enabled,
        companion=companion,
        tenant_flags=tenant_flags,
    )
    if not enabled:
        return None

    if not isinstance(companion, Mapping) or not companion.get("id"):
        raise ScopeError("companion mapping with non-empty 'id' is required.")

    # Respect Anril Level 1 history-only companions when explicitly set < 2.
    memory_level = companion.get("memory_level")
    if memory_level is not None and int(memory_level) < 2:
        return None

    if engine_factory is None or not callable(engine_factory):
        raise ProviderUnavailableError(
            "mem0_native_runtime_enabled is True, but no engine_factory was provided; "
            "silent fallback to another engine, writer, or embedder is forbidden."
        )

    effective_profile = profile_id if profile_id is not None else end_user_id
    identity = RuntimeIdentity(
        environment=environment,
        tenant_id=tenant_id,
        client_id=client_id,
        user_id=end_user_id,
        profile_id=effective_profile,
        agent_id=str(companion["id"]),
        conversation_id=conversation_id,
        session_id=session_id,
        engine=MEM0_NATIVE_ENGINE_NAME,
    )

    try:
        engine = engine_factory(identity)
    except ProviderUnavailableError:
        raise
    except Exception as exc:
        raise ProviderUnavailableError(
            f"Mem0 Native engine factory failed ({type(exc).__name__}: {exc}); "
            "silent fallback is forbidden."
        ) from exc

    resolved_privacy = privacy_mode
    if resolved_privacy is None:
        raw_mode = companion.get("privacy_mode")
        if raw_mode in ("A", "B"):
            resolved_privacy = raw_mode

    runtime = Mem0NativeRuntime(
        engine,
        enable_classification=enable_classification,
        preference_layer=preference_layer,
        privacy_mode=resolved_privacy,
    )
    return RuntimeSession(
        runtime=runtime,
        identity=identity,
        privacy_mode=resolved_privacy,
    )
