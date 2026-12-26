"""Phase 3B offline tests: Mem0 Native runtime integration, storage prep & identity fixes.

Strictly offline (Rs 0, MEM0_TELEMETRY=false, network blocked via netblock plugin).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import pathlib
from datetime import UTC, datetime

import pytest

from app.companion.memory_v3 import durable, pilot
from app.companion.memory_v3.contracts import ProviderUnavailableError, Scope, ScopeError
from app.companion.memory_v3.mem0_native import Mem0NativeEngine, NativeEmbedderBridge
from app.companion.memory_v3.mem0_native_runtime import (
    DEFAULT_RUNTIME_FLAG_VALUE,
    MEM0_NATIVE_RUNTIME_FLAG,
    OPTIONAL_DEPS_STATUS,
    Mem0NativeRuntime,
    RuntimeIdentity,
    get_optional_deps_status,
    select_runtime_engine,
)
from app.companion.memory_v3.mem0_storage import (
    PRODUCTION_STORAGE_CHECKLIST,
    DedicatedQdrantConfig,
    LocalEmbeddedQdrantConfig,
    PostgresPgvectorConfig,
    StorageConfigError,
    build_mem0_vector_store_config,
    describe_local_test_storage,
    validate_production_storage_config,
)
from app.companion.memory_v3.native_adapter import ReplyContextBlock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Deterministic offline fake LLM & 768-dim embedder (no network, Rs 0)
# ---------------------------------------------------------------------------


def _fake_embed_768(text: str, task_type: str) -> list[float]:
    seed = hashlib.sha256(text.lower().encode("utf-8")).digest()
    vec = [0.0] * 768
    # Blend token hashes so semantically overlapping words get higher cosine similarity.
    tokens = [t.strip(".,!?;:'\"").lower() for t in text.split() if t.strip()]
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        h = hashlib.sha256(tok.encode("utf-8")).digest()
        for i in range(16):
            idx = (h[i] + i * 47) % 768
            vec[idx] += 1.0
    for i in range(8):
        vec[seed[i] % 768] += 0.1
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _make_fake_llm(extracted_facts: dict[str, list[str]] | None = None):
    calls: list[list[dict[str, str]]] = []

    def llm_fn(messages: list[dict[str, str]]) -> str:
        calls.append(messages)
        user_blob = "\n".join(m.get("content", "") for m in messages if m.get("role") == "user")
        if extracted_facts:
            for needle, facts in extracted_facts.items():
                if needle.lower() in user_blob.lower():
                    return json.dumps({"memory": [{"text": f} for f in facts]})
        # Extract last non-empty user line cleanly.
        lines = [ln.strip() for ln in user_blob.splitlines() if ln.strip()]
        fact = lines[-1] if lines else "user statement"
        # Strip Mem0 prompt wrappers if present.
        if fact.startswith("Input:"):
            fact = fact[len("Input:") :].strip()
        return json.dumps({"memory": [{"text": fact}]})

    return llm_fn, calls


def _make_real_native_engine(tmp_path: pathlib.Path, *, llm_fn=None, embed_fn=None):
    pytest.importorskip("mem0")
    if llm_fn is None:
        llm_fn, _ = _make_fake_llm()
    if embed_fn is None:
        embed_fn = _fake_embed_768
    embedder = NativeEmbedderBridge(embed_fn)
    return Mem0NativeEngine(
        storage_dir=tmp_path,
        collection_name="anril_test_3b",
        embedder=embedder,
        llm_fn=llm_fn,
    )


# ---------------------------------------------------------------------------
# 1. Feature flag & zero silent fallback
# ---------------------------------------------------------------------------


def test_feature_flag_defaults_false_and_skips_factory():
    assert MEM0_NATIVE_RUNTIME_FLAG == "mem0_native_runtime_enabled"
    assert DEFAULT_RUNTIME_FLAG_VALUE is False

    called = False

    def boom_factory(_identity):
        nonlocal called
        called = True
        raise AssertionError("Factory must not be called when flag is False")

    companion = {"id": "agent_1", "memory_level": 2, "privacy_mode": "A"}
    result = select_runtime_engine("t1", companion, "u1", "c1", engine_factory=boom_factory)
    assert result is None
    assert called is False

    result_explicit = select_runtime_engine(
        "t1", companion, "u1", "c1", flag_enabled=False, engine_factory=boom_factory
    )
    assert result_explicit is None
    assert called is False


def test_zero_silent_fallback_when_enabled():
    companion = {"id": "agent_1", "memory_level": 2, "privacy_mode": "A"}

    # No engine_factory supplied
    with pytest.raises(ProviderUnavailableError, match="silent fallback"):
        select_runtime_engine("t1", companion, "u1", "c1", flag_enabled=True)

    # Factory returns None
    with pytest.raises(ProviderUnavailableError, match="silent fallback"):
        select_runtime_engine(
            "t1", companion, "u1", "c1", flag_enabled=True, engine_factory=lambda _id: None
        )

    # Factory fails due to missing writer/embedder/SDK
    def fail_factory(_id):
        raise RuntimeError("embedder unavailable")

    with pytest.raises(ProviderUnavailableError, match="embedder unavailable"):
        select_runtime_engine(
            "t1", companion, "u1", "c1", flag_enabled=True, engine_factory=fail_factory
        )

    # Direct Mem0NativeRuntime with incomplete engine
    class IncompleteEngine:
        def search(self, *a, **kw):
            return []

    with pytest.raises(ProviderUnavailableError, match="incomplete"):
        Mem0NativeRuntime(IncompleteEngine())  # type: ignore[arg-type]

    # Engine with missing embedder or writer/llm_fn
    class NoEmbedder:
        embedder = None
        writer = None
        _llm_fn = None

        def add_messages(self, *a, **kw):
            return {}

        def search(self, *a, **kw):
            return []

        def get(self, *a, **kw):
            return None

        def get_all(self, *a, **kw):
            return []

        def update(self, *a, **kw):
            return {}

        def delete(self, *a, **kw):
            return {}

        def delete_scope(self, *a, **kw):
            return {}

        def history(self, *a, **kw):
            return []

        def get_capabilities(self):
            return {}

    with pytest.raises(ProviderUnavailableError, match="embedder"):
        Mem0NativeRuntime(NoEmbedder())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. Full end-to-end runtime path (real Mem0NativeEngine + CommonAdapter)
# ---------------------------------------------------------------------------


def test_full_end_to_end_runtime_path_preserves_native_intelligence(tmp_path):
    llm_fn, llm_calls = _make_fake_llm(
        {
            "filter coffee": ["User prefers filter coffee without sugar"],
            "sir nu koopidadha": ["Inimey enna sir nu koopidadha"],
        }
    )
    engine = _make_real_native_engine(tmp_path, llm_fn=llm_fn)
    companion = {"id": "agent_a", "memory_level": 2, "privacy_mode": "A"}
    try:
        session = select_runtime_engine(
            "tenant_1",
            companion,
            "user_1",
            "conv_1",
            flag_enabled=True,
            engine_factory=lambda _id: engine,
            environment="offline",
            client_id="client_main",
            session_id="sess_1",
        )
        assert session is not None
        assert session.runtime.enable_classification is False

        caps = session.runtime.get_capabilities()
        assert caps["mandatory_ninai_extraction"] is False
        assert caps["mandatory_classification"] is False
        assert caps["post_extraction_rewriting"] is False
        assert caps["forced_category_conversion"] is False
        assert caps["second_extraction_call"] is False
        assert caps["forced_reranking"] is False
        assert caps["silent_fallback_allowed"] is False

        # Ingest message with infer=True (exactly 1 LLM call, classification disabled).
        res = session.ingest(
            [{"role": "user", "content": "I drink filter coffee every morning"}],
            message_id="m1",
        )
        assert res["deduplicated"] is False
        assert len(res["native_ids"]) == 1
        assert len(llm_calls) == 1
        assert res["views"][0].classification_status == "disabled"
        assert res["views"][0].categories == ()
        assert res["views"][0].text == "User prefers filter coffee without sugar"

        # Duplicate message_id in SAME conversation/session is deduplicated (zero extra LLM calls).
        dup = session.ingest(
            [{"role": "user", "content": "I drink filter coffee every morning"}],
            message_id="m1",
        )
        assert dup["deduplicated"] is True
        assert len(llm_calls) == 1

        # Reused message_id "m1" in DIFFERENT conversation conv_2 is NOT suppressed.
        conv2_id = RuntimeIdentity(
            environment="offline",
            tenant_id="tenant_1",
            client_id="client_main",
            user_id="user_1",
            profile_id="user_1",
            agent_id="agent_a",
            conversation_id="conv_2",
            session_id="sess_2",
        )
        res2 = session.runtime.ingest_messages(
            conv2_id,
            [{"role": "user", "content": "Inimey enna sir nu koopidadha"}],
            message_id="m1",
        )
        assert res2["deduplicated"] is False
        assert len(llm_calls) == 2

        # Cross-session recall from conv_2 retrieves conv_1's memory AND active preference!
        block = session.runtime.retrieve_context(conv2_id, "filter coffee", top_k=5)
        assert isinstance(block, ReplyContextBlock)
        assert any("filter coffee" in line.lower() for line in block.memory_lines)
        assert any("sir" in pref.lower() for pref in block.active_preferences)
        assert "Active Preferences:" in block.context_text
        assert "Memories:" in block.context_text

        # Async context_for matches pilot/MemoryProvider contract.
        ctx_text = asyncio.run(
            session.context_for("tenant_1", "agent_a", "user_1", "filter coffee", conversation_id="conv_2")
        )
        assert "filter coffee" in ctx_text.lower()

        # Cross-tenant / cross-user / cross-profile / cross-agent / cross-client / cross-env / cross-engine isolation.
        for bad_override in [
            {"tenant_id": "tenant_2"},
            {"user_id": "user_2"},
            {"profile_id": "profile_2"},
            {"agent_id": "agent_b"},
            {"client_id": "client_other"},
            {"environment": "production"},
            {"engine": "other_engine"},
        ]:
            base = dict(
                environment="offline",
                tenant_id="tenant_1",
                client_id="client_main",
                user_id="user_1",
                profile_id="user_1",
                agent_id="agent_a",
                conversation_id="conv_1",
                session_id="sess_1",
                engine="mem0_native",
            )
            base.update(bad_override)
            other_id = RuntimeIdentity(**base)
            assert not session.runtime.search(other_id, "filter coffee", top_k=5)
            with pytest.raises(ScopeError):
                session.identity.assert_same_recall_boundary(other_id)
    finally:
        engine.close()


def test_classification_is_advisory_only_when_enabled(tmp_path):
    llm_fn, _ = _make_fake_llm(
        {"purple teapot": ["User owns a quirky purple teapot"]}
    )
    engine = _make_real_native_engine(tmp_path, llm_fn=llm_fn)
    try:
        rt_disabled = Mem0NativeRuntime(engine, enable_classification=False)
        rt_enabled = Mem0NativeRuntime(engine, enable_classification=True)
        ident = RuntimeIdentity(
            environment="offline",
            tenant_id="t1",
            client_id="c1",
            user_id="u1",
            profile_id="u1",
            agent_id="a1",
            conversation_id="conv_1",
        )
        rt_disabled.ingest_messages(
            ident, [{"role": "user", "content": "I have a purple teapot"}], message_id="m1"
        )

        views_off = rt_disabled.search(ident, "purple teapot", top_k=5)
        views_on = rt_enabled.search(ident, "purple teapot", top_k=5)
        assert len(views_off) == len(views_on) == 1
        assert views_off[0].classification_status == "disabled"
        # Advisory-only: exact text, score, rank, and native_id preserved verbatim even if unclassified.
        assert views_on[0].text == views_off[0].text
        assert views_on[0].score == views_off[0].score
        assert views_on[0].rank == views_off[0].rank
        assert views_on[0].native_id == views_off[0].native_id
        assert views_on[0].classification_status in ("classified", "unclassified")
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# 3. durable.py & pilot.py conversation_id fix (B5)
# ---------------------------------------------------------------------------


def _turn(mid: str, text: str) -> dict:
    return {
        "id": mid,
        "role": "user",
        "content": text,
        "ts": datetime.now(UTC).isoformat(),
    }


def _dummy_embed(text: str, kind: str) -> list[float]:
    return _fake_embed_768(text, kind)


def _dummy_writer(scope, messages, existing):
    return [
        {
            "fact": messages[-1]["content"],
            "status": "confirmed",
            "source_message_ids": [messages[-1]["id"]],
            "reason_status": "unknown",
            "reason": None,
        }
    ]


def test_durable_reused_message_id_across_conversations(tmp_path):
    store = durable.DurableStore(tmp_path, _dummy_embed)
    s_c1 = Scope("t1", "u1", "p1", "a1", conversation_id="c1")
    s_c2 = Scope("t1", "u1", "p1", "a1", conversation_id="c2")

    assert store.enqueue(s_c1, [_turn("m1", "I like green tea")]) is True
    # Same message ID in SAME conversation MUST still deduplicate.
    assert store.enqueue(s_c1, [_turn("m1", "I like green tea")]) is False
    # Reused message ID "m1" in DIFFERENT conversation MUST enqueue cleanly.
    assert store.enqueue(s_c2, [_turn("m1", "I live in Madurai")]) is True
    assert store.enqueue(s_c2, [_turn("m1", "I live in Madurai")]) is False

    assert len(store.pending(s_c1)) == 2  # same user recall scope (sid excludes conversation_id)
    assert store.process_one(_dummy_writer) is True
    assert store.process_one(_dummy_writer) is True
    assert store.process_one(_dummy_writer) is False

    exported = store.export(s_c1)
    assert {r["fact"] for r in exported} == {"I like green tea", "I live in Madurai"}


def test_pilot_threads_conversation_id_and_preserves_cross_session_recall(tmp_path, monkeypatch):
    class FakeProvider:
        def write(self, messages):
            data = json.loads(messages[-1]["content"])
            cur = data["current"]
            return json.dumps(
                {
                    "memory": [
                        {
                            "fact": cur["content"],
                            "status": "confirmed",
                            "source_message_ids": [cur["id"]],
                        }
                    ]
                }
            )

        def embed(self, text, kind):
            return _fake_embed_768(text, kind)

    companion = {"id": "a1", "memory_level": 2, "privacy_mode": "A", "language": "en"}
    service = pilot.Pilot(
        tmp_path,
        {"t1": {"daily_cap_inr": 5, "agents": {"a1": ["u1"]}}},
        lambda *_: FakeProvider(),
    )
    monkeypatch.setattr(pilot, "_service", service)

    s1 = pilot.select("t1", companion, "u1", conversation_id="c1")
    s2 = pilot.select("t1", companion, "u1", conversation_id="c2")
    assert s1 is not None and s2 is not None
    assert s1.scope.conversation_id == "c1"
    assert s2.scope.conversation_id == "c2"

    # Reused message id "m1" across c1 and c2 both enqueue.
    asyncio.run(s1.enqueue({"id": "m1", "role": "user", "content": "I like quiet parks", "created_at": datetime.now(UTC).isoformat()}))
    asyncio.run(s1.enqueue({"id": "m1", "role": "user", "content": "I like quiet parks", "created_at": datetime.now(UTC).isoformat()}))
    asyncio.run(s2.enqueue({"id": "m1", "role": "user", "content": "My cat is named Nilaa", "created_at": datetime.now(UTC).isoformat()}))

    # Mismatched conversation_id on enqueue is rejected.
    with pytest.raises(ValueError, match="Conversation scope mismatch"):
        asyncio.run(
            s1.enqueue(
                {
                    "id": "m2",
                    "role": "user",
                    "content": "Wrong conv",
                    "conversation_id": "c2",
                    "created_at": datetime.now(UTC).isoformat(),
                }
            )
        )

    assert service.drain("t1") is True
    assert service.drain("t1") is True
    assert service.drain("t1") is False

    records = asyncio.run(pilot.visible_records("t1", "a1", "u1"))
    assert {r["fact"] for r in records} == {"I like quiet parks", "My cat is named Nilaa"}

    # Mismatched conversation_id on Session.context_for is rejected.
    with pytest.raises(ValueError, match="Memory scope mismatch"):
        asyncio.run(s1.context_for("t1", "a1", "u1", "parks", conversation_id="c2"))

    # Legacy caller omitting conversation_id still works when select() had no conversation_id.
    s_legacy = pilot.select("t1", companion, "u1")
    assert s_legacy is not None and s_legacy.scope.conversation_id is None


# ---------------------------------------------------------------------------
# 4. Production storage validation & Mem0 2.2.1 config compatibility
# ---------------------------------------------------------------------------


def test_validate_production_storage_config_and_mem0_schemas(tmp_path):
    local_cfg = LocalEmbeddedQdrantConfig(storage_dir=str(tmp_path))

    # Ephemeral local disk MUST be refused in production and staging.
    with pytest.raises(StorageConfigError, match="Refusing LocalEmbeddedQdrantConfig"):
        validate_production_storage_config(local_cfg, environment="production")
    with pytest.raises(StorageConfigError, match="Refusing LocalEmbeddedQdrantConfig"):
        validate_production_storage_config(local_cfg, environment="staging")

    # Allowed in offline/dev with honest production_safe=False.
    local_ok = validate_production_storage_config(local_cfg, environment="offline")
    assert local_ok["ok"] is True and local_ok["production_safe"] is False

    # Dedicated Qdrant server over HTTPS with env placeholder is accepted.
    qdrant_cfg = DedicatedQdrantConfig(
        url="https://qdrant.example.internal:6333",
        https=True,
        api_key_env="QDRANT_API_KEY",
    )
    q_res = validate_production_storage_config(qdrant_cfg, environment="production")
    assert q_res["ok"] is True and q_res["production_safe"] is True and q_res["multi_worker_safe"] is True

    # Non-HTTPS or raw-looking secret MUST be refused in production.
    with pytest.raises(StorageConfigError, match="https://"):
        validate_production_storage_config(
            DedicatedQdrantConfig(url="http://qdrant.example.internal:6333", https=False),
            environment="production",
        )
    with pytest.raises(StorageConfigError, match="environment variable placeholder"):
        validate_production_storage_config(
            DedicatedQdrantConfig(url="https://qdrant.example.internal:6333", api_key_env="sk-real-secret-123"),
            environment="production",
        )

    # Postgres + pgvector with safe sslmode & env placeholders is accepted.
    pg_cfg = PostgresPgvectorConfig(
        host="pg.example.internal",
        port=5432,
        user_env="PGVECTOR_USER",
        password_env="PGVECTOR_PASSWORD",
        connection_string_env=None,
        sslmode="verify-full",
    )
    pg_res = validate_production_storage_config(pg_cfg, environment="production")
    assert pg_res["ok"] is True and pg_res["production_safe"] is True

    with pytest.raises(StorageConfigError, match="sslmode"):
        validate_production_storage_config(
            PostgresPgvectorConfig(connection_string_env="PGVECTOR_DATABASE_URL", sslmode="disable"),
            environment="production",
        )

    # Wrong embedding dimensions refused.
    with pytest.raises(StorageConfigError, match="768"):
        validate_production_storage_config(
            PostgresPgvectorConfig(connection_string_env="PGVECTOR_DATABASE_URL", embedding_dims=1536),
            environment="production",
        )

    # Generated dicts must match exact Mem0 OSS 2.2.1 Pydantic schemas (zero extra fields).
    q_dict = build_mem0_vector_store_config(qdrant_cfg)
    p_dict = build_mem0_vector_store_config(pg_cfg)
    l_dict = build_mem0_vector_store_config(local_cfg)

    mem0_q = pytest.importorskip("mem0.configs.vector_stores.qdrant")
    mem0_p = pytest.importorskip("mem0.configs.vector_stores.pgvector")
    assert mem0_q.QdrantConfig(**l_dict["config"]).embedding_model_dims == 768
    assert mem0_q.QdrantConfig(**q_dict["config"]).api_key == "${QDRANT_API_KEY}"
    assert mem0_p.PGVectorConfig(**p_dict["config"]).sslmode == "verify-full"

    info = describe_local_test_storage(tmp_path)
    assert info.production_safe is False and info.multi_worker_safe is False
    for key in (
        "backup",
        "recovery",
        "concurrent_workers",
        "idempotency",
        "tenant_isolation",
        "deletion_and_history_scrubbing",
    ):
        assert key in PRODUCTION_STORAGE_CHECKLIST


# ---------------------------------------------------------------------------
# 5. Honest optional deps & draft SQL migrations check
# ---------------------------------------------------------------------------


def test_optional_deps_reported_honestly():
    status = get_optional_deps_status()
    assert status == OPTIONAL_DEPS_STATUS
    if not status["fastembed_available"] or not status["rank_bm25_available"]:
        assert status["hybrid_search_available"] is False
    if not status["spacy_available"]:
        assert status["entity_boost_available"] is False


def test_draft_sql_migrations_location_and_invariants():
    draft_dir = REPO_ROOT / "backend" / "supabase" / "migrations_draft"
    active_dir = REPO_ROOT / "backend" / "supabase" / "migrations"
    up_file = draft_dir / "DRAFT_mem0_native_runtime.sql"
    down_file = draft_dir / "DRAFT_mem0_native_runtime_rollback.sql"

    assert up_file.is_file()
    assert down_file.is_file()
    assert not (active_dir / "DRAFT_mem0_native_runtime.sql").exists()

    up_sql = up_file.read_text(encoding="utf-8")
    down_sql = down_file.read_text(encoding="utf-8")
    for table in (
        "mem0_native_memories_meta",
        "mem0_native_history_audit",
        "mem0_native_ingest_queue",
        "mem0_shared_preferences",
        "mem0_spend_ledger_refs",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in up_sql
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in up_sql
        assert f"DROP TABLE IF EXISTS {table};" in down_sql
        assert "CASCADE" not in down_sql.upper()

    assert "conversation_id_key" in up_sql
    assert "uq_mem0_ingest_idempotency" in up_sql
    assert "mem0_native_scrub_history_on_delete" in up_sql
    assert "mem0_native_hard_delete_scope" in up_sql
