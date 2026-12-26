"""Phase 4 — Better finding tests & baseline-vs-Phase-4 offline benchmark:
- 4A: custom categories, deterministic EN/Tanglish/Tamil classification, multi-category filtering & analytics.
- 4B: hybrid semantic+keyword search, optional reranking, relevance threshold, max results, latest-valid-only,
  date-range filtering, cross-language retrieval, score visibility, ranking diagnostics, honest PG capability flag.
- 4C: configurable memory decay, recency & frequency boosts, permanent-category protection, decay != expiration.
- Reversibility: disabling Phase 4 flags restores exact baseline ordering & output with ZERO extra paid calls.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.companion.agent_config import (
    Actor,
    AgentConfigStore,
    ConfigError,
    MemoryCategoriesConfig,
    MemoryDecayConfig,
    RetrievalConfig,
)
from app.companion.lifecycle.forgetting import ForgettingStore
from app.companion.lifecycle.runtime_router import MemoryPauseTracker
from app.companion.release_b_engines import retrieval_plus as rplus
from app.companion.release_b_engines.contract import Owner, RecordView, Retrieved, RetrievedItem
from app.companion.release_b_engines.jobs import JobQueue
from app.companion.release_b_engines.service import MemoryService
from tests.test_release_b_config import ADMIN, OWNER_A, _base_policy, _register_anril_creds

T, A, U = "tenant-p4", "agent-p4", "user-p4"
OWNER = Owner(T, A, U, "conv-p4")
NOW = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)


# --- 4A. Categories -----------------------------------------------------------------------------------------

def test_multilingual_auto_classification_and_custom_categories():
    cats_en = rplus.classify_memory("Ravi's sister Priya has a Class 12 exam in May.")
    assert "family" in cats_en and "education" in cats_en

    cats_ta = rplus.classify_memory("சென்னையில் புதிய வேலை கிடைத்தது; சம்பளம் உயர்ந்தது.")
    assert "location" in cats_ta and "work" in cats_ta and "finance" in cats_ta

    cats_custom = rplus.classify_memory(
        "Booked a dental root canal follow up.",
        custom_categories=("dental_care",),
        custom_cues={"dental_care": ("dental", "root canal", "tooth")},
    )
    assert "dental_care" in cats_custom and "follow_up" in cats_custom


def test_category_filtering_and_analytics():
    recs = [
        RecordView("1", "Lives in Salem.", created_at=NOW.isoformat(), categories=("location",)),
        RecordView("2", "Sister Priya has an exam in May.", created_at=NOW.isoformat(), categories=("family", "education")),
        RecordView("3", "Prefers short replies in Tamil.", created_at=NOW.isoformat(), categories=("preferences",)),
        RecordView("4", "Random unlabelled note.", created_at=NOW.isoformat(), categories=()),
    ]
    fam = rplus.filter_by_categories(recs, ("family",))
    assert [r.record_id for r in fam] == ["2"]

    stats = rplus.category_analytics(recs)
    assert stats["total_memories"] == 4
    assert stats["multi_category_memories"] == 1
    assert stats["uncategorized_memories"] == 1
    assert stats["categorized_memories"] == 3


# --- 4B. Hybrid, Cross-Language, Threshold, Date & Latest-Valid Retrieval -----------------------------------

def test_cross_language_hybrid_retrieval_beats_dense_baseline():
    # Simulated dense-only baseline where semantic embeddings under-score Tamil/Tanglish cross-language hits
    # and slightly over-score a generic noisy note or partially outdated record.
    items = [
        RetrievedItem("stale", "Worried that son may have lost his job in Delhi.", score=0.78, created_at=(NOW - timedelta(days=40)).isoformat()),
        RetrievedItem("noise", "Enjoys watching cricket highlights on Sunday evenings.", score=0.72, created_at=(NOW - timedelta(days=10)).isoformat()),
        RetrievedItem("salem", "Lives in Salem and works at a bank.", score=0.52, created_at=(NOW - timedelta(days=5)).isoformat()),
        RetrievedItem("velai_ta", "மகன் புதிய வேலைக்கு சேர்ந்தார்.", score=0.45, created_at=(NOW - timedelta(days=2)).isoformat()),
        RetrievedItem("exam", "Daughter has a maths exam in May.", score=0.50, created_at=(NOW - timedelta(days=3)).isoformat()),
    ]

    # Benchmark query set mixing English, Tanglish, and Tamil queries.
    queries = [
        ("magan velai", "velai_ta"),           # Tanglish query -> Tamil memory!
        ("son job", "velai_ta"),               # English query -> Tamil memory (with stale excluded)!
        ("சேலம் வேலை bank", "salem"),           # Tamil+EN query -> EN memory!
        ("மகள் தேர்வு exam", "exam"),           # Tamil+EN query -> EN memory!
    ]

    baseline_hits = 0
    phase4_hits = 0
    max_latency_ms = 0.0
    for q, expected in queries:
        base_top1 = sorted(items, key=lambda i: i.score or 0.0, reverse=True)[0].record_id
        if base_top1 == expected:
            baseline_hits += 1
        ranked, diag = rplus.rerank_items(
            q,
            items,
            now=NOW,
            hybrid_enabled=True,
            hybrid_semantic_weight=0.45,
            rerank_enabled=True,
            cross_language_enabled=True,
            latest_valid_only=True,
            partially_outdated_ids={"stale"},
            max_results=3,
        )
        max_latency_ms = max(max_latency_ms, diag["latency_ms"])
        assert "stale" not in [r.item.record_id for r in ranked]
        if ranked and ranked[0].item.record_id == expected:
            phase4_hits += 1
        # Verify score visibility & ranking diagnostics on every result
        assert "semantic_score" in diag["items"][0]
        assert "lexical_score" in diag["items"][0]
        assert "final_score" in diag["items"][0]

    assert phase4_hits > baseline_hits
    assert phase4_hits == len(queries)
    assert max_latency_ms < 25.0


def test_date_range_min_relevance_and_max_results_controls():
    items = [
        RetrievedItem("old", "Met doctor in January.", score=0.9, created_at=(NOW - timedelta(days=120)).isoformat()),
        RetrievedItem("mid", "Moved to Madurai.", score=0.8, created_at=(NOW - timedelta(days=15)).isoformat()),
        RetrievedItem("new", "Moved to Salem.", score=0.75, created_at=(NOW - timedelta(days=2)).isoformat()),
        RetrievedItem("low", "Random coffee note.", score=0.1, created_at=(NOW - timedelta(days=1)).isoformat()),
    ]
    ranked, diag = rplus.rerank_items(
        "city",
        items,
        now=NOW,
        date_from=(NOW - timedelta(days=30)).date().isoformat(),
        date_to=NOW.date().isoformat(),
        min_relevance=0.3,
        max_results=1,
    )
    assert [r.item.record_id for r in ranked] == ["mid"]
    assert diag["filtered_out"]["before_date_from"] == 1
    assert diag["filtered_out"]["below_min_relevance"] == 1


# --- 4C. Memory Decay & Permanent Protection ----------------------------------------------------------------

def test_decay_fades_transient_protects_permanent_and_boosts_accessed():
    old_ts = (NOW - timedelta(days=270)).isoformat()
    recent_ts = (NOW - timedelta(days=2)).isoformat()

    mul_trans, _, perm_trans = rplus.compute_decay_multiplier(
        created_at=old_ts, categories=("preferences",), now=NOW, half_life_days=90.0, min_decay_floor=0.25
    )
    mul_perm, _, perm_flag = rplus.compute_decay_multiplier(
        created_at=old_ts, categories=("family",), now=NOW, half_life_days=90.0, min_decay_floor=0.25
    )
    mul_fresh, _, _ = rplus.compute_decay_multiplier(
        created_at=recent_ts, categories=("preferences",), now=NOW, half_life_days=90.0, min_decay_floor=0.25
    )
    assert perm_trans is False and mul_trans == pytest.approx(0.25, abs=0.01)
    assert perm_flag is True and mul_perm == 1.0
    assert mul_fresh > mul_trans

    tracker = rplus.AccessTracker()
    for _ in range(5):
        tracker.record_access(T, A, U, ["r-freq"], at=NOW.timestamp() - 3600)
    stats = tracker.get_map(T, A, U)
    _, boost_freq, _ = rplus.compute_decay_multiplier(
        created_at=old_ts, categories=("preferences",), now=NOW, access_stat=stats["r-freq"]
    )
    assert boost_freq > 0.15

    # Eviction clears stats cleanly on forget
    tracker.forget(T, A, U, "r-freq")
    assert tracker.get_map(T, A, U) == {}


# --- Config persistence, validation, reversibility & MemoryService wiring -----------------------------------

def test_phase4_config_defaults_validation_and_reversibility(tmp_path):
    store = AgentConfigStore(":memory:")
    store.put_policy(_base_policy(tenant_id=T), ADMIN)
    _register_anril_creds(store, tenant_id=T)
    actor = Actor(OWNER_A.user_id, "tenant_owner", T)
    cfg = store.create_agent_config(
        T, A, actor,
        overrides={
            "engine": "mem0_oss",
            "writer_model_id": "openai/gpt-6-luna",
            "reply_model_id": "deepseek/deepseek-v4.1-flash-1214",
        },
    )
    # Default: all Phase 4 flags off (baseline unchanged)
    assert cfg.memory_categories.enabled is False
    assert cfg.retrieval_config.hybrid_enabled is False
    assert cfg.memory_decay.enabled is False

    # Validation rejects out-of-range bounds
    with pytest.raises(ConfigError):
        RetrievalConfig(min_relevance=1.5).validate()
    with pytest.raises(ConfigError):
        RetrievalConfig(max_results=0).validate()
    with pytest.raises(ConfigError):
        MemoryDecayConfig(half_life_days=0.5).validate()
    with pytest.raises(ConfigError):
        MemoryCategoriesConfig(custom_categories=tuple(f"cat_{i}" for i in range(31))).validate()

    items = [
        RetrievedItem("r1", "Generic weekend movie preference.", score=0.80, created_at=(NOW - timedelta(days=200)).isoformat()),
        RetrievedItem("r2", "மகன் புதிய வேலைக்கு சேர்ந்தார்.", score=0.55, created_at=(NOW - timedelta(days=2)).isoformat()),
    ]
    embed_calls = []

    class _FakeEngine:
        engine_id = "mem0_oss"

        def retrieve(self, owner, query, *, calls, now, limit=8):
            embed_calls.append(1)
            return Retrieved(context_text="", items=list(items), embed_calls=1)

        def list_records(self, owner):
            return []

    q = JobQueue(tmp_path / "q.sqlite3")
    fg = ForgettingStore(tmp_path / "fg.sqlite3")
    pause = MemoryPauseTracker(tmp_path / "p.sqlite3")
    try:
        svc = MemoryService(
            engines={"mem0_oss": _FakeEngine()}, jobs=q, config_store=store,
            gateway=object(), ledger=None, forgetting=fg, pause=pause,
        )
        svc.calls_for = lambda owner, engine_id, worker_id=None: object()

        # Baseline (Phase 4 off): r1 stays first, no diagnostics
        eff_off = store.resolve_effective(T, A, budget_ok=True)
        got_off = svc.retrieve(eff_off, OWNER, "son job", now=NOW, turn_key="t1")
        assert [i.record_id for i in got_off.items] == ["r1", "r2"]
        assert got_off.diagnostics is None

        # Enable Phase 4: r2 wins cross-language hybrid + decay with 0 extra embed calls!
        store.update_agent_config(
            T, A,
            {
                "memory_categories": {"enabled": True, "auto_classify": True, "custom_categories": ["career_move"]},
                "retrieval_config": {"hybrid_enabled": True, "hybrid_semantic_weight": 0.4, "cross_language_enabled": True, "rerank_enabled": True, "max_results": 8},
                "memory_decay": {"enabled": True, "half_life_days": 60.0},
            },
            actor, expected_version=cfg.config_version,
        )
        eff_on = store.resolve_effective(T, A, budget_ok=True)
        got_on = svc.retrieve(eff_on, OWNER, "son job", now=NOW, turn_key="t2")
        assert [i.record_id for i in got_on.items] == ["r2", "r1"]
        assert got_on.diagnostics is not None
        assert got_on.items[0].categories
        assert len(embed_calls) == 2   # exactly 1 per retrieve, ZERO extra paid calls!
    finally:
        q.close()
        fg.close()
        pause.close()


def test_mem0_native_capabilities_reports_hybrid_honestly():
    from app.companion.memory_v3.mem0_native import Mem0NativeEngine

    eng_local = object.__new__(Mem0NativeEngine)
    eng_local._pg = None
    eng_local._endpoint_digest = None
    eng_local.mem0_version = "2.2.1"
    eng_local.embedding_model = "gemini-embedding-2"
    eng_local.embedding_dims = 768
    eng_local.writer = None
    eng_local.storage_dir = "/tmp/s"
    eng_local.qdrant_dir = "/tmp/q"
    eng_local.history_db_path = "/tmp/h"
    eng_local.collection_name = "c"
    assert eng_local.get_capabilities()["supports_hybrid_search"] is False

    eng_pg = object.__new__(Mem0NativeEngine)
    eng_pg._pg = object()
    eng_pg._endpoint_digest = None
    eng_pg.mem0_version = "2.2.1"
    eng_pg.embedding_model = "gemini-embedding-2"
    eng_pg.embedding_dims = 768
    eng_pg.writer = None
    eng_pg.storage_dir = None
    eng_pg.qdrant_dir = None
    eng_pg.history_db_path = None
    eng_pg.collection_name = "c"
    assert eng_pg.get_capabilities()["supports_hybrid_search"] is True
