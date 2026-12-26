"""Offline tests for the genuine Mem0 OSS Native engine (`mem0_native.py`).

Run from backend/ (mem0ai is installed in this worktree's own .venv):
    sh ../offline-baseline/run-tests.sh "$PWD/.venv/bin/python" tests/test_mem0_native_engine.py -q
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import pathlib
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from app.companion.memory_v3.contracts import ProviderUnavailableError, Scope, ScopeError
from app.companion.memory_v3.mem0_native import (
    MEM0_PRIVACY_TRAPS_FIXED,
    STORAGE_TOPOLOGY_NOTES,
    Mem0NativeEngine,
    NativeEmbedderBridge,
    NativeWriterAdapter,
)
from app.companion.memory_v3.shared.registry import (
    EMBEDDING_DIMS,
    EMBEDDING_MODEL,
    Registry,
)


# ---------------------------------------------------------------------------
# Deterministic offline helpers (768-dim Gemini Embedding 2 contract)
# ---------------------------------------------------------------------------


def _hash_embed_768(text: str, task_type: str = "RETRIEVAL_DOCUMENT") -> list[float]:
    """Deterministic unit-normalized 768-dim bag-of-words embedding for offline tests."""
    vec = [0.0] * EMBEDDING_DIMS
    tokens = [t.strip(".,!?;:\"'()[]{}").lower() for t in (text or "").split()]
    if not tokens:
        tokens = ["__empty__"]
    for tok in tokens:
        if not tok:
            continue
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMS
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _make_embedder(**kwargs) -> NativeEmbedderBridge:
    return NativeEmbedderBridge(_hash_embed_768, **kwargs)


def _sqlite_all_text_hits(db_path: pathlib.Path, needle: str) -> dict[str, int]:
    """Count occurrences of `needle` inside SQLite `history` and `messages` tables."""
    if not db_path.exists():
        return {"history": 0, "messages": 0}
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        hist_hits = 0
        if "history" in tables:
            hist_hits = conn.execute(
                "SELECT COUNT(*) FROM history WHERE COALESCE(old_memory,'') LIKE ? OR COALESCE(new_memory,'') LIKE ?",
                (f"%{needle}%", f"%{needle}%"),
            ).fetchone()[0]
        msg_hits = 0
        if "messages" in tables:
            msg_hits = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE COALESCE(content,'') LIKE ?",
                (f"%{needle}%",),
            ).fetchone()[0]
        return {"history": int(hist_hits), "messages": int(msg_hits)}


def _scope(
    tenant: str = "t1",
    user: str = "u1",
    profile: str = "p1",
    agent: str = "a1",
    namespace: str = "ns1",
) -> Scope:
    return Scope(
        tenant_id=tenant,
        user_id=user,
        profile_id=profile,
        agent_id=agent,
        namespace=namespace,
    )


class _RecordingLedger:
    def __init__(self, *, fail_reserve: bool = False) -> None:
        self.events: list[tuple] = []
        self._seq = 0
        self.fail_reserve = fail_reserve

    def reserve(self, *, kind: str, model: str, scope_prefix: str | None, estimate_key: str) -> str:
        if self.fail_reserve:
            raise RuntimeError("budget_exceeded")
        self._seq += 1
        rid = f"res_{self._seq}"
        self.events.append(("reserve", rid, kind, model, scope_prefix))
        return rid

    def settle(self, reservation_id: str, *, ok: bool, usage: dict | None = None, error: str | None = None) -> None:
        self.events.append(("settle", reservation_id, ok, usage, error))


# ---------------------------------------------------------------------------
# 1. Native infer=True ingestion, update, explain, expiry, history
# ---------------------------------------------------------------------------


def test_native_infer_true_pipeline_and_lifecycle():
    seen_prompts: list[list[dict[str, str]]] = []

    def llm(messages: list[dict[str, str]]) -> str:
        seen_prompts.append(messages)
        return json.dumps(
            {
                "memory": [
                    {"id": "0", "text": "User prefers filter coffee every morning"},
                    {"id": "1", "text": "User lives in Madurai"},
                ]
            }
        )

    engine = Mem0NativeEngine(embedder=_make_embedder(), llm_fn=llm)
    try:
        sc = _scope()
        res = engine.add_messages(
            sc,
            [{"role": "user", "content": "I live in Madurai and love filter coffee every morning."}],
            metadata={"source": "chat"},
        )
        assert res["native_status"] == "ok"
        assert res["error"] is None
        assert res["llm_calls"] == 1
        assert len(res["results"]) == 2
        assert res["trace"]["infer"] is True
        assert res["trace"]["llm_trace"]["system_prompt_has_additive_extractor"] is True
        assert res["trace"]["llm_trace"]["system_prompt_has_unified_writer_2"] is False
        assert len(seen_prompts) == 1
        assert "You are a Memory Extractor" in seen_prompts[0][0]["content"]
        assert "unified-writer-2" not in json.dumps(seen_prompts[0])

        mem_id = res["results"][0]["id"]
        fetched = engine.get(sc, mem_id)
        assert fetched is not None
        assert fetched["memory"] == "User prefers filter coffee every morning"
        assert fetched["metadata"]["source"] == "chat"

        hits = engine.search(sc, "filter coffee morning", top_k=5, threshold=0.0, explain=True)
        assert len(hits) >= 1
        assert hits[0]["id"] == mem_id
        assert "score_details" in hits[0]

        upd = engine.update(sc, mem_id, text="User prefers black filter coffee every morning")
        assert upd["memory"] == "User prefers black filter coffee every morning"
        hist = engine.history(sc, mem_id)
        assert [h["event"] for h in hist] == ["ADD", "UPDATE"]

        # Native expiration_date + show_expired handling
        # Mem0 compares with the UTC date, which is a day behind India until 05:30.
        yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()

        def llm_exp(messages):
            return json.dumps({"memory": [{"id": "0", "text": "User has dentist appointment"}]})

        eng_exp = Mem0NativeEngine(embedder=_make_embedder(), llm_fn=llm_exp)
        try:
            er = eng_exp.add_messages(sc, "Dentist appointment tomorrow", expiration_date=yesterday)
            assert er["native_status"] == "ok"
            assert eng_exp.search(sc, "dentist appointment", show_expired=False) == []
            assert len(eng_exp.search(sc, "dentist appointment", show_expired=True)) == 1
        finally:
            eng_exp.close()
    finally:
        engine.close()


def test_works_without_anril_classification_or_validation():
    code = """
import sys
import app.companion.memory_v3.mem0_native as mn
forbidden = (
    "app.companion.memory_v3.standard.validate",
    "app.companion.memory_v3.standard.batch",
    "app.companion.memory_v3.standard.cues",
    "app.companion.memory_v3.standard.routing",
    "app.companion.memory_v3.mem0_oss_adapter",
)
loaded = [m for m in forbidden if m in sys.modules]
assert not loaded, f"Unexpected Anril modules loaded: {loaded}"
print("OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=dict(os.environ),
        check=True,
    )
    assert proc.stdout.strip() == "OK"


# ---------------------------------------------------------------------------
# 2. Privacy traps & malformed LLM output
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_output",
    [
        "Sorry, I cannot help with that request.",
        "",
        "   ",
        '["not", "an", "object"]',
        '{"foo": "bar"}',
        '{"memory": "should_be_list"}',
        '{"memory": ["plain string"]}',
        '{"memory": [{"text": ""}]}',
    ],
)
def test_malformed_llm_output_is_explicit_and_scrubs_messages(tmp_path: pathlib.Path, bad_output: str):
    secret = f"TOP_SECRET_MALFORMED_{abs(hash(bad_output))}"
    engine = Mem0NativeEngine(
        storage_dir=tmp_path / "store",
        collection_name="malformed_col",
        embedder=_make_embedder(),
        llm_fn=lambda msgs: bad_output,
    )
    try:
        res = engine.add_messages(_scope(), secret)
        assert res["native_status"] == "malformed_llm_output"
        assert res["results"] == []
        assert res["error"] is not None
        assert res["llm_calls"] == 1
        assert _sqlite_all_text_hits(engine.history_db_path, secret) == {"history": 0, "messages": 0}
    finally:
        engine.close()


def test_empty_extraction_leaves_zero_raw_message_leaks_in_sqlite(tmp_path: pathlib.Path):
    secret = "CONFIDENTIAL_PASSPHRASE_849201"
    engine = Mem0NativeEngine(
        storage_dir=tmp_path / "store",
        collection_name="empty_col",
        embedder=_make_embedder(),
        llm_fn=lambda msgs: '{"memory": []}',
    )
    try:
        res = engine.add_messages(_scope(), f"Just chatting: {secret}")
        assert res["native_status"] == "no_memory"
        assert res["results"] == []
        assert res["error"] is None
        assert res["history_scrubbed"] >= 1
        assert _sqlite_all_text_hits(engine.history_db_path, secret) == {"history": 0, "messages": 0}
    finally:
        engine.close()


def test_delete_scrubs_sqlite_history_plaintext(tmp_path: pathlib.Path):
    secret = "PRIVATE_ACCOUNT_PIN_773311"
    updated_secret = "UPDATED_ACCOUNT_PIN_992200"
    engine = Mem0NativeEngine(
        storage_dir=tmp_path / "store",
        collection_name="scrub_col",
        embedder=_make_embedder(),
        llm_fn=lambda msgs: json.dumps({"memory": [{"id": "0", "text": f"User pin note {secret}"}]}),
    )
    try:
        sc = _scope()
        res = engine.add_messages(sc, f"My pin note is {secret}")
        mid = res["results"][0]["id"]
        engine.update(sc, mid, text=f"User pin note {updated_secret}")
        assert _sqlite_all_text_hits(engine.history_db_path, secret)["history"] >= 1

        del_res = engine.delete(sc, mid)
        assert del_res["deleted"] is True
        assert del_res["history_scrubbed"] >= 3  # ADD + UPDATE + DELETE
        assert _sqlite_all_text_hits(engine.history_db_path, secret)["history"] == 0
        assert _sqlite_all_text_hits(engine.history_db_path, updated_secret)["history"] == 0
        assert engine.get(sc, mid) is None
        assert engine.history(sc, mid) == []
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# 3. Subprocess restart persistence + single-process lock guard
# ---------------------------------------------------------------------------


def test_subprocess_restart_preserves_native_ids_without_reextract_or_reembed(tmp_path: pathlib.Path):
    store_dir = str(tmp_path / "persist_store")
    col_name = "persist_col_v1"

    writer_script = f"""
import hashlib, json, math
from app.companion.memory_v3.contracts import Scope
from app.companion.memory_v3.mem0_native import Mem0NativeEngine, NativeEmbedderBridge
from app.companion.memory_v3.shared.registry import EMBEDDING_DIMS

def emb(text, task_type):
    v = [0.0] * EMBEDDING_DIMS
    for tok in (text or "").lower().split():
        d = hashlib.sha256(tok.encode("utf-8")).digest()
        v[int.from_bytes(d[:4], "big") % EMBEDDING_DIMS] += 1.0 if d[4] % 2 == 0 else -1.0
    n = math.sqrt(sum(x*x for x in v)) or 1.0
    return [x/n for x in v]

def llm(msgs):
    return json.dumps({{"memory": [
        {{"id": "0", "text": "User works as a marine biologist in Kochi"}},
        {{"id": "1", "text": "User enjoys classical Carnatic flute"}},
    ]}})

sc = Scope(tenant_id="tenant_a", user_id="user_1", profile_id="prof_1", agent_id="agent_1", namespace="ns_p")
eng = Mem0NativeEngine(storage_dir={store_dir!r}, collection_name={col_name!r}, embedder=NativeEmbedderBridge(emb), llm_fn=llm)
res = eng.add_messages(sc, "I work as a marine biologist in Kochi and love Carnatic flute.")
eng.close()
print(json.dumps({{
    "ids": sorted(r["id"] for r in res["results"]),
    "llm_calls": res["llm_calls"],
    "embed_calls": res["embed_calls"],
    "doc_embeds": eng.document_embed_calls,
    "qry_embeds": eng.query_embed_calls,
}}))
"""
    p1 = subprocess.run(
        [sys.executable, "-c", writer_script],
        capture_output=True,
        text=True,
        env=dict(os.environ),
        check=True,
    )
    out1 = json.loads(p1.stdout.strip().splitlines()[-1])
    assert len(out1["ids"]) == 2
    assert out1["llm_calls"] == 1
    assert out1["doc_embeds"] == 2

    reader_script = f"""
import hashlib, json, math
from app.companion.memory_v3.contracts import Scope
from app.companion.memory_v3.mem0_native import Mem0NativeEngine, NativeEmbedderBridge
from app.companion.memory_v3.shared.registry import EMBEDDING_DIMS

def emb(text, task_type):
    v = [0.0] * EMBEDDING_DIMS
    for tok in (text or "").lower().split():
        d = hashlib.sha256(tok.encode("utf-8")).digest()
        v[int.from_bytes(d[:4], "big") % EMBEDDING_DIMS] += 1.0 if d[4] % 2 == 0 else -1.0
    n = math.sqrt(sum(x*x for x in v)) or 1.0
    return [x/n for x in v]

def llm(msgs):
    raise AssertionError("LLM must NOT be called after restart!")

sc = Scope(tenant_id="tenant_a", user_id="user_1", profile_id="prof_1", agent_id="agent_1", namespace="ns_p")
eng = Mem0NativeEngine(storage_dir={store_dir!r}, collection_name={col_name!r}, embedder=NativeEmbedderBridge(emb), llm_fn=llm)
hits = eng.search(sc, "marine biologist Kochi", top_k=5, threshold=0.0, explain=True)
all_items = eng.get_all(sc)
eng.close()
print(json.dumps({{
    "all_ids": sorted(i["id"] for i in all_items),
    "top_hit_id": hits[0]["id"],
    "top_hit_memory": hits[0]["memory"],
    "llm_calls": eng.llm_calls,
    "embed_calls": eng.embed_calls,
    "doc_embeds": eng.document_embed_calls,
    "qry_embeds": eng.query_embed_calls,
}}))
"""
    p2 = subprocess.run(
        [sys.executable, "-c", reader_script],
        capture_output=True,
        text=True,
        env=dict(os.environ),
        check=True,
    )
    out2 = json.loads(p2.stdout.strip().splitlines()[-1])
    assert out2["all_ids"] == out1["ids"]
    assert "marine biologist" in out2["top_hit_memory"]
    assert out2["llm_calls"] == 0
    assert out2["doc_embeds"] == 0
    assert out2["qry_embeds"] == 1
    assert out2["embed_calls"] == 1


def test_single_process_storage_lock_blocks_double_open(tmp_path: pathlib.Path):
    d = tmp_path / "locked"
    e1 = Mem0NativeEngine(storage_dir=d, collection_name="lock_col", embedder=_make_embedder(), llm_fn=lambda m: '{"memory":[]}')
    try:
        with pytest.raises(RuntimeError, match="already locked"):
            Mem0NativeEngine(storage_dir=d, collection_name="lock_col", embedder=_make_embedder(), llm_fn=lambda m: '{"memory":[]}')
    finally:
        e1.close()
    # Cleanly reopens after close()
    e2 = Mem0NativeEngine(storage_dir=d, collection_name="lock_col", embedder=_make_embedder(), llm_fn=lambda m: '{"memory":[]}')
    e2.close()


# ---------------------------------------------------------------------------
# 4. Full scope isolation + delete_scope(user_level=True)
# ---------------------------------------------------------------------------


def test_cross_tenant_user_profile_agent_isolation_and_user_level_delete(tmp_path: pathlib.Path):
    engine = Mem0NativeEngine(
        storage_dir=tmp_path / "iso_store",
        collection_name="iso_col",
        embedder=_make_embedder(),
        llm_fn=lambda msgs: json.dumps({"memory": [{"id": "0", "text": msgs[1]["content"].split("New Messages:")[-1][:80].strip() or "User fact"}]}),
    )
    try:
        # Use tailored per-call response so each scope has distinct searchable text.
        items_by_call = [
            "User alpha_t1_u1_p1_a1 loves mango",
            "User alpha_t1_u1_p2_a1 loves guava",
            "User alpha_t1_u1_p1_a2 loves papaya",
            "User beta_t1_u2_p1_a1 loves banana",
            "User gamma_t2_u1_p1_a1 loves cherry",
        ]
        idx = {"i": 0}

        def custom_llm(_msgs):
            text = items_by_call[idx["i"]]
            idx["i"] += 1
            return json.dumps({"memory": [{"id": "0", "text": text}]})

        engine._llm_fn = custom_llm

        s_t1_u1_p1_a1 = _scope(tenant="t1", user="u1", profile="p1", agent="a1")
        s_t1_u1_p2_a1 = _scope(tenant="t1", user="u1", profile="p2", agent="a1")
        s_t1_u1_p1_a2 = _scope(tenant="t1", user="u1", profile="p1", agent="a2")
        s_t1_u2_p1_a1 = _scope(tenant="t1", user="u2", profile="p1", agent="a1")
        s_t2_u1_p1_a1 = _scope(tenant="t2", user="u1", profile="p1", agent="a1")

        m1 = engine.add_messages(s_t1_u1_p1_a1, "mango")["results"][0]["id"]
        engine.add_messages(s_t1_u1_p2_a1, "guava")
        engine.add_messages(s_t1_u1_p1_a2, "papaya")
        engine.add_messages(s_t1_u2_p1_a1, "banana")
        engine.add_messages(s_t2_u1_p1_a1, "cherry")

        # Strict isolation across tenant, user, profile, agent
        for other in (s_t1_u1_p2_a1, s_t1_u1_p1_a2, s_t1_u2_p1_a1, s_t2_u1_p1_a1):
            with pytest.raises(ScopeError):
                engine.get(other, m1)
            with pytest.raises(ScopeError):
                engine.update(other, m1, text="hacked")
            with pytest.raises(ScopeError):
                engine.delete(other, m1)
            with pytest.raises(ScopeError):
                engine.history(other, m1)
            assert all(r["id"] != m1 for r in engine.get_all(other))

        # Conflicting filter / metadata rejected
        with pytest.raises(ScopeError):
            engine.search(s_t1_u1_p1_a1, "mango", filters={"anril_tenant_id": "t2"})
        with pytest.raises(ScopeError):
            engine.update(s_t1_u1_p1_a1, m1, metadata={"anril_scope_prefix": "spoofed"})

        # user_level=True deletes ALL profiles & agents for (ns1, t1, u1) ONLY
        del_res = engine.delete_scope(s_t1_u1_p1_a1, user_level=True)
        assert del_res["deleted_count"] == 3
        assert del_res["user_level"] is True
        assert engine.get_all(s_t1_u1_p1_a1) == []
        assert engine.get_all(s_t1_u1_p2_a1) == []
        assert engine.get_all(s_t1_u1_p1_a2) == []
        # Other user and other tenant remain untouched!
        assert len(engine.get_all(s_t1_u2_p1_a1)) == 1
        assert len(engine.get_all(s_t2_u1_p1_a1)) == 1
        # Scrubbed from SQLite history
        assert _sqlite_all_text_hits(engine.history_db_path, "alpha_t1_u1")["history"] == 0
    finally:
        engine.close()


# ---------------------------------------------------------------------------
# 5. Gemini Embedding 2 (768-dim) contract + spend ledger hook
# ---------------------------------------------------------------------------


def test_embedding_bridge_contract_validation_and_cache_separation():
    with pytest.raises(ValueError, match="Fixed embedding contract"):
        NativeEmbedderBridge(_hash_embed_768, model="other-model", dims=768)
    with pytest.raises(ValueError, match="Fixed embedding contract"):
        NativeEmbedderBridge(_hash_embed_768, model=EMBEDDING_MODEL, dims=128)
    with pytest.raises(ProviderUnavailableError):
        NativeEmbedderBridge(None)  # type: ignore[arg-type]

    for bad_vec in ([0.1] * 10, [math.nan] * EMBEDDING_DIMS, [math.inf] * EMBEDDING_DIMS, [True] * EMBEDDING_DIMS):
        b = NativeEmbedderBridge(lambda _t, _task, v=bad_vec: v)
        with pytest.raises(ValueError):
            b.embed_document("hello")

    # Explicit failure propagation (no silent fallback)
    def boom(_t, _task):
        raise RuntimeError("embed_down")

    with pytest.raises(RuntimeError, match="embed_down"):
        NativeEmbedderBridge(boom).embed_query("hi")

    tasks_seen: list[str] = []

    def tracking_embed(text: str, task_type: str) -> list[float]:
        tasks_seen.append(task_type)
        return _hash_embed_768(text, task_type)

    ledger = _RecordingLedger()
    bridge = NativeEmbedderBridge(tracking_embed, spend_ledger=ledger)
    s1 = _scope(tenant="t1")
    s2 = _scope(tenant="t2")

    assert bridge.cache_key(s1, "same text", "document") != bridge.cache_key(s2, "same text", "document")
    assert bridge.cache_key(s1, "same text", "document") != bridge.cache_key(s1, "same text", "query")

    bridge.embed_document("same text", scope=s1)
    bridge.embed_document("same text", scope=s1)  # cache hit
    bridge.embed_query("same text", scope=s1)
    bridge.embed_document("same text", scope=s2)
    assert tasks_seen == ["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY", "RETRIEVAL_DOCUMENT"]
    assert bridge.snapshot_counters() == {
        "total_calls": 3,
        "document_calls": 2,
        "query_calls": 1,
        "cache_hits": 1,
    }
    assert len([e for e in ledger.events if e[0] == "reserve"]) == 3
    assert len([e for e in ledger.events if e[0] == "settle" and e[2] is True]) == 3

    # Spend ledger abort prevents dispatch
    blocked_ledger = _RecordingLedger(fail_reserve=True)
    called = {"n": 0}
    b_blocked = NativeEmbedderBridge(
        lambda t, task: (called.__setitem__("n", called["n"] + 1) or _hash_embed_768(t, task)),
        spend_ledger=blocked_ledger,
    )
    with pytest.raises(RuntimeError, match="budget_exceeded"):
        b_blocked.embed_document("blocked")
    assert called["n"] == 0


# ---------------------------------------------------------------------------
# 6. All 8 writer candidates via NativeWriterAdapter (Mem0 contract)
# ---------------------------------------------------------------------------


def test_all_eight_writer_candidates_work_through_native_writer_adapter():
    reg = Registry()
    model_ids = reg.ids()
    assert len(model_ids) == 8

    for model_id in model_ids:
        seen: list[tuple[str, dict]] = []

        def fake_transport(provider: str, payload: dict, _timeout: float):
            seen.append((provider, payload))
            mem0_json = json.dumps({"memory": [{"id": "0", "text": f"Fact from {model_id}"}]})
            if provider == "google":
                return (
                    200,
                    {
                        "candidates": [{"content": {"parts": [{"text": mem0_json}]}, "finishReason": "STOP"}],
                        "modelVersion": model_id,
                        "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 12},
                    },
                )
            return (
                200,
                {
                    "model": model_id,
                    "choices": [{"message": {"content": mem0_json}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 12},
                },
            )

        ledger = _RecordingLedger()
        writer = NativeWriterAdapter(model_id, transport=fake_transport, registry=reg, spend_ledger=ledger)
        assert writer.live_compatibility == "unverified_offline_only"

        eng = Mem0NativeEngine(embedder=_make_embedder(), writer=writer)
        try:
            res = eng.add_messages(_scope(), "Test fact for writer candidate")
            assert res["native_status"] == "ok"
            assert res["results"][0]["memory"] == f"Fact from {model_id}"
            assert res["trace"]["llm_trace"]["system_prompt_has_additive_extractor"] is True
            assert res["trace"]["llm_trace"]["system_prompt_has_unified_writer_2"] is False
            assert len(seen) == 1
            assert writer.call_count == 1
            assert any(e[0] == "reserve" and e[3] == model_id for e in ledger.events)
            assert any(e[0] == "settle" and e[2] is True for e in ledger.events)
        finally:
            eng.close()


# ---------------------------------------------------------------------------
# 7. Telemetry disabled, live_mode refused, no silent defaults, capabilities
# ---------------------------------------------------------------------------


def test_telemetry_disabled_live_mode_refused_and_capabilities():
    assert os.environ.get("MEM0_TELEMETRY") == "false"

    with pytest.raises(ProviderUnavailableError):
        Mem0NativeEngine(embedder=_make_embedder(), llm_fn=lambda m: '{"memory":[]}', live_mode=True)
    with pytest.raises(ProviderUnavailableError):
        NativeWriterAdapter("openai/gpt-6-luna", transport=lambda p, b, t: (200, {}), live_mode=True)
    with pytest.raises(ProviderUnavailableError):
        Mem0NativeEngine(embedder=None, llm_fn=lambda m: '{"memory":[]}')  # type: ignore[arg-type]
    with pytest.raises(ProviderUnavailableError):
        Mem0NativeEngine(embedder=_make_embedder())

    eng = Mem0NativeEngine(embedder=_make_embedder(), llm_fn=lambda m: '{"memory":[]}')
    try:
        import mem0.memory.main as mm
        import mem0.memory.telemetry as tel

        assert tel.MEM0_TELEMETRY is False
        assert mm.MEM0_TELEMETRY is False
        caps = eng.get_capabilities()
        assert caps["engine"] == "mem0_native"
        assert caps["telemetry_enabled"] is False
        assert caps["live_mode_allowed"] is False
        assert caps["embedding_model"] == EMBEDDING_MODEL
        assert caps["embedding_dims"] == EMBEDDING_DIMS
        assert caps["infer_default"] is True
        assert caps["native_extraction_prompt"] is True
        assert caps["privacy_traps_fixed"] == sorted(MEM0_PRIVACY_TRAPS_FIXED.keys())
        assert caps["storage_topology_notes"] == STORAGE_TOPOLOGY_NOTES
        for key in (
            "single_process_limit",
            "multi_worker_concurrency",
            "ephemeral_disk_risk",
            "recommended_production_storage",
        ):
            assert key in STORAGE_TOPOLOGY_NOTES
    finally:
        eng.close()
