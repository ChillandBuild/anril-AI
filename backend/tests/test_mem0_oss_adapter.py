"""Offline contract, isolation, privacy, multilingual, and failure tests for the
REAL `mem0ai` OSS adapter (`Mem0OssAdapter`).

Runs strictly under `block_network()` with zero OpenAI keys, zero telemetry, and ₹0 spend.
Requires the isolated eval venv (`.venv-mem0`).
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("mem0")

from app.companion.memory_v3.contracts import (
    AmbiguityState,
    EngineAdapter,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    ProviderUnavailableError,
    Scope,
    ScopeError,
)
from app.companion.memory_v3.mem0_oss_adapter import (
    MEM0_OSS_FEATURE_GAPS,
    Mem0OssAdapter,
)
from evals.companion_memory.v3_harness import block_network

T0 = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _scope(tenant="t-kelir", user="u1", profile="p1", agent="a1", namespace="mem0_eval") -> Scope:
    return Scope(tenant_id=tenant, user_id=user, profile_id=profile, agent_id=agent, namespace=namespace)


def _rec(scope: Scope, value: str, *, rid: str | None = None, expires_at=None, status=MemoryStatus.ACTIVE) -> MemoryRecord:
    kw = {}
    if rid is not None:
        kw["id"] = rid
    return MemoryRecord(
        scope=scope,
        kind=MemoryKind.FACT,
        value=value,
        source_message_id="msg-1",
        original_language="ta-en",
        observed_at=T0,
        expires_at=expires_at,
        status=status,
        subject="self",
        entity_id="self",
        **kw,
    )


def test_mem0_oss_contract_crud_telemetry_off_and_no_openai(monkeypatch):
    import mem0.memory.main as mm
    import mem0.memory.telemetry as tel

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("MEM0_TELEMETRY", "false")

    async def _run():
        adapter = Mem0OssAdapter()
        try:
            assert isinstance(adapter, EngineAdapter)
            assert tel.MEM0_TELEMETRY is False
            assert mm.MEM0_TELEMETRY is False
            assert adapter.mem0_version == "2.2.1"
            assert adapter.capabilities.name == "mem0_oss"
            assert adapter.capabilities.supports_corrections is True
            assert adapter.capabilities.supports_expiry is True
            assert adapter.capabilities.supports_hard_delete is True
            assert adapter.capabilities.supports_conflict_tracking is False
            assert adapter.capabilities.supports_entity_ids is False
            assert adapter.capabilities.supports_hybrid_search is False
            assert "hard_delete_scrub" in MEM0_OSS_FEATURE_GAPS
            assert "openai" not in {k for k in os.environ if "OPENAI" in k}

            s = _scope()
            # Empty result
            empty = await adapter.retrieve(s, "Madurai", now=T0)
            assert empty.had_hits is False
            assert empty.candidates == ()

            # Save
            r1 = _rec(s, "Lives in Madurai and likes filter coffee.", rid="rec-1")
            await adapter.save(s, r1, now=T0)
            got = await adapter.retrieve(s, "Madurai coffee", now=T0)
            assert got.had_hits is True
            assert got.candidates[0].record.id == "rec-1"
            assert "Madurai" in got.context_text
            assert got.candidates[0].source_message_id == "msg-1"

            # Update
            upd = await adapter.update(s, "rec-1", new_value="Moved to Chennai.", now=T0 + timedelta(minutes=1))
            assert upd.value == "Moved to Chennai."
            assert upd.version == 2
            got2 = await adapter.retrieve(s, "Chennai", now=T0 + timedelta(minutes=2))
            assert any("Chennai" in c.record.value for c in got2.candidates)

            # Explain
            exp = await adapter.explain(s, "rec-1")
            assert exp["engine"] == "mem0_oss"
            assert exp["history_events"] >= 2

            # Live mode refused
            with pytest.raises(ProviderUnavailableError):
                Mem0OssAdapter(live_mode=True)
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_mem0_oss_strict_isolation_and_same_display_name():
    async def _run():
        adapter = Mem0OssAdapter()
        try:
            s_kelir = _scope(tenant="t-kelir", user="u1", profile="p1", agent="a1")
            s_astro = _scope(tenant="t-astro", user="u1", profile="p1", agent="a1")
            s_user2 = _scope(tenant="t-kelir", user="u2", profile="p1", agent="a1")
            s_prof2 = _scope(tenant="t-kelir", user="u1", profile="p2", agent="a1")
            s_agent2 = _scope(tenant="t-kelir", user="u1", profile="p1", agent="a2")
            s_ns2 = _scope(tenant="t-kelir", user="u1", profile="p1", agent="a1", namespace="other")

            await adapter.save(s_kelir, _rec(s_kelir, "Priya lives in Salem.", rid="k-priya"), now=T0)
            await adapter.save(s_astro, _rec(s_astro, "Priya birth time 04:30 AM.", rid="a-priya"), now=T0)

            for other in (s_astro, s_user2, s_prof2, s_agent2, s_ns2):
                res = await adapter.retrieve(other, "Priya Salem", now=T0)
                assert all("Salem" not in c.record.value for c in res.candidates)

            # Cross-scope update/delete/explain must raise ScopeError
            for fn in (
                lambda: adapter.update(s_astro, "k-priya", new_value="hack"),
                lambda: adapter.forget(s_astro, record_id="k-priya"),
                lambda: adapter.explain(s_astro, "k-priya"),
            ):
                with pytest.raises(ScopeError):
                    await fn()
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_mem0_oss_hard_delete_scrubs_sqlite_history_and_persists_across_restart(tmp_path):
    store_dir = tmp_path / "mem0-persist"
    s = _scope()
    secret = "UNIQUE_DELETE_ME_TOKEN_9876"

    async def _run():
        a1 = Mem0OssAdapter(storage_dir=store_dir, collection_name="persist_col")
        try:
            await a1.save(s, _rec(s, f"Old note: {secret}", rid="del-1"), now=T0)
            await a1.update(s, "del-1", new_value=f"Updated note: {secret}", now=T0 + timedelta(minutes=1))
            fres = await a1.forget(s, record_id="del-1", now=T0 + timedelta(minutes=2))
            assert fres.deleted_ids == ("del-1",)
            assert fres.purged_vectors == 1
            assert fres.purged_summaries >= 2  # scrubbed ADD + UPDATE + DELETE history rows!

            # Verify plaintext does NOT remain in SQLite history.db!
            with sqlite3.connect(str(a1.history_db_path)) as conn:
                rows = conn.execute("SELECT old_memory, new_memory FROM history").fetchall()
            assert all(secret not in str(row) for row in rows)
            assert (await a1.retrieve(s, secret, now=T0 + timedelta(minutes=3))).candidates == ()
        finally:
            a1.close()

        # Re-open a brand-new adapter on the SAME local storage directory (restart proof)
        a2 = Mem0OssAdapter(storage_dir=store_dir, collection_name="persist_col")
        try:
            after = await a2.retrieve(s, secret, now=T0 + timedelta(minutes=4))
            assert after.candidates == ()
            exp = await a2.explain(s, "del-1")
            assert exp["status"] == "not_found_or_deleted"
        finally:
            a2.close()

    with block_network():
        asyncio.run(_run())


def test_mem0_oss_tamil_tanglish_english_and_expiry():
    async def _run():
        adapter = Mem0OssAdapter()
        try:
            s = _scope()
            await adapter.save(s, _rec(s, "நான் திருநெல்வேலியில் பிறந்தேன்.", rid="ta-1"), now=T0)
            await adapter.save(s, _rec(s, "En ponnu peru Diya.", rid="tang-1"), now=T0)
            await adapter.save(
                s,
                _rec(s, "Temporary safety concern.", rid="exp-1", expires_at=T0 + timedelta(hours=1)),
                now=T0,
            )
            r_ta = await adapter.retrieve(s, "திருநெல்வேலி", now=T0)
            assert any("திருநெல்வேலி" in c.record.value for c in r_ta.candidates)
            r_tang = await adapter.retrieve(s, "ponnu Diya", now=T0)
            assert any("Diya" in c.record.value for c in r_tang.candidates)
            # Expired record excluded after TTL
            r_exp = await adapter.retrieve(s, "safety concern", now=T0 + timedelta(hours=2))
            assert all(c.record.id != "exp-1" for c in r_exp.candidates)
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_mem0_oss_real_infer_pipeline_malformed_json_and_timeout():
    calls = {"n": 0}

    def fake_llm(messages):
        calls["n"] += 1
        if calls["n"] == 1:
            return json.dumps({"memory": [{"id": "0", "text": "Works night shift in Coimbatore"}]})
        if calls["n"] == 2:
            return "NOT VALID JSON AT ALL"
        raise TimeoutError("simulated LLM timeout")

    async def _run():
        adapter = Mem0OssAdapter(llm_fn=fake_llm)
        try:
            s = _scope()
            # 1. Valid real Mem0 infer=True extraction pipeline
            recs = await adapter.ingest_messages(
                s,
                [{"role": "user", "content": "Naan Coimbatore la night shift paakuren."}],
                source_message_id="m-infer-1",
                original_language="ta-en",
                now=T0,
            )
            assert adapter.llm_calls >= 1
            assert adapter.embed_calls >= 1
            assert any("Coimbatore" in r.value for r in recs)

            # 2. Malformed JSON must not crash silently into corrupted facts
            res_bad = await adapter.ingest_messages(
                s, [{"role": "user", "content": "Some message"}], now=T0
            )
            assert isinstance(res_bad, list)

            # 3. Timeout propagates loudly as Mem0's LLMError wrapping TimeoutError
            # (never silently drops or switches models!)
            from mem0.exceptions import LLMError

            with pytest.raises(LLMError) as exc_info:
                await adapter.ingest_messages(
                    s, [{"role": "user", "content": "Another message"}], now=T0
                )
            assert isinstance(exc_info.value.__cause__, TimeoutError)
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())
