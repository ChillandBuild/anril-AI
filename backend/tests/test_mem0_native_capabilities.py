"""Empirical regression tests for installed Mem0 OSS 2.2.1 native behaviour.

Strictly offline (INR 0, MEM0_TELEMETRY=false, network blocked via -p netblock).
Exercises the REAL mem0.Memory class backed by real local Qdrant + SQLiteManager
with only deterministic offline LLMBase / EmbeddingBase subclasses injected.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

# Force telemetry off and isolate MEM0_DIR before importing audit / mem0.
os.environ.setdefault("MEM0_TELEMETRY", "false")

_EVAL_DIR = Path(__file__).resolve().parents[1] / "evals" / "companion_memory"
if str(_EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(_EVAL_DIR))

import mem0_native_audit as audit  # noqa: E402
from mem0.exceptions import LLMError  # noqa: E402


def test_telemetry_is_disabled_before_import():
    assert audit.mem0_telemetry.MEM0_TELEMETRY is False
    assert audit.mem0_telemetry.client_telemetry.posthog is None
    assert audit.mem0_telemetry._oss_telemetry_instance is None


def test_infer_true_add_only_and_drops_linked_memory_ids_and_legacy_events(tmp_path):
    user_id = "contra-user"

    def responder(messages, _kw):
        text = audit._extract_new_messages_section(messages[-1]["content"])
        if "Chennai" in text and "delete event" not in text:
            return json.dumps(
                {"memory": [{"id": "0", "text": "User lives in Chennai", "attributed_to": "user"}]}
            )
        if "Madurai" in text:
            return json.dumps(
                {
                    "memory": [
                        {
                            "id": "0",
                            "text": "User moved to Madurai",
                            "attributed_to": "user",
                            "linked_memory_ids": ["0"],
                        }
                    ]
                }
            )
        if "update event" in text:
            return json.dumps(
                {
                    "memory": [
                        {
                            "id": "0",
                            "text": "User lives in Coimbatore",
                            "event": "UPDATE",
                            "old_memory": "User lives in Chennai",
                        }
                    ]
                }
            )
        if "delete event" in text:
            return json.dumps(
                {
                    "memory": [
                        {
                            "id": "0",
                            "text": "User lives in Chennai",
                            "event": "DELETE",
                        }
                    ]
                }
            )
        return json.dumps({"memory": []})

    mem, llm, _ = audit._build_memory(tmp_path, collection_name="t_contra", responder=responder)
    try:
        assert not hasattr(mem, "_telemetry_vector_store")

        r1 = mem.add([{"role": "user", "content": "I live in Chennai"}], user_id=user_id)
        r2 = mem.add([{"role": "user", "content": "Actually I moved to Madurai"}], user_id=user_id)
        assert "Your sole operation is ADD" in llm.calls[-1]["messages"][0]["content"]
        assert "User lives in Chennai" in llm.calls[-1]["messages"][1]["content"]

        # Both contradicting memories remain active in Mem0 OSS 2.2.1.
        all_mems = [m["memory"] for m in mem.get_all(filters={"user_id": user_id})["results"]]
        assert "User lives in Chennai" in all_mems
        assert "User moved to Madurai" in all_mems
        assert len(all_mems) == 2

        # LLM-emitted linked_memory_ids is dropped (not persisted on payload or metadata).
        m2 = mem.get(r2["results"][0]["id"])
        assert "linked_memory_ids" not in m2
        assert "linked_memory_ids" not in (m2.get("metadata") or {})

        # Legacy UPDATE/DELETE events are ignored (UPDATE adds new row, DELETE dedups/skips).
        r_upd = mem.add([{"role": "user", "content": "update event"}], user_id=user_id)
        assert r_upd["results"][0]["event"] == "ADD"
        r_del = mem.add([{"role": "user", "content": "delete event"}], user_id=user_id)
        assert r_del["results"] == []
        all_after = [m["memory"] for m in mem.get_all(filters={"user_id": user_id})["results"]]
        assert "User lives in Chennai" in all_after
        assert "User lives in Coimbatore" in all_after
        assert r1["results"][0]["event"] == "ADD"
    finally:
        audit._close_memory_fully(mem)


def test_malformed_llm_reply_silent_empty_and_raw_message_saved(tmp_path):
    def responder(messages, _kw):
        text = audit._extract_new_messages_section(messages[-1]["content"])
        if "empty" in text:
            return json.dumps({"memory": []})
        if "malformed" in text:
            return "not valid json at all"
        if "boom" in text:
            raise RuntimeError("429 rate limit")
        return json.dumps({"memory": []})

    mem, _, _ = audit._build_memory(tmp_path, collection_name="t_traps", responder=responder)
    try:
        empty_res = mem.add([{"role": "user", "content": "secret empty note"}], user_id="u_empty")
        mal_res = mem.add([{"role": "user", "content": "secret malformed note"}], user_id="u_mal")

        # Silent empty return is indistinguishable between clean empty and malformed JSON.
        assert empty_res == {"results": []}
        assert mal_res == {"results": []}

        # Raw user messages are persisted to SQLite `messages` table in both cases.
        rows = audit._sqlite_rows(str(tmp_path / "history.db"), "messages")
        contents = {r["session_scope"]: r["content"] for r in rows}
        assert "secret empty note" in contents["user_id=u_empty"]
        assert "secret malformed note" in contents["user_id=u_mal"]

        # Raised LLM exceptions DO propagate wrapped as LLMError.
        with pytest.raises(LLMError):
            mem.add([{"role": "user", "content": "boom"}], user_id="u_err")
    finally:
        audit._close_memory_fully(mem)


def test_delete_leaks_plaintext_in_sqlite_history(tmp_path):
    secret = "User secret token is alpha-9988"

    def responder(_m, _kw):
        return json.dumps({"memory": [{"id": "0", "text": secret, "attributed_to": "user"}]})

    mem, _, _ = audit._build_memory(tmp_path, collection_name="t_del_leak", responder=responder)
    try:
        res = mem.add([{"role": "user", "content": "remember my secret"}], user_id="u_priv")
        mem_id = res["results"][0]["id"]

        mem.delete(mem_id)
        assert mem.get(mem_id) is None

        # Plaintext remains inside SQLite history.db!
        conn = sqlite3.connect(str(tmp_path / "history.db"))
        try:
            row = conn.execute(
                "SELECT old_memory, new_memory, event, is_deleted FROM history WHERE memory_id = ? AND event = 'DELETE'",
                (mem_id,),
            ).fetchone()
        finally:
            conn.close()
        assert row is not None
        assert row[0] == secret
        assert row[1] is None
        assert row[2] == "DELETE"
        assert row[3] == 1
    finally:
        audit._close_memory_fully(mem)


def test_expiration_explain_metadata_filter_and_hosted_only_temporal_errors(tmp_path):
    def responder(messages, _kw):
        text = audit._extract_new_messages_section(messages[-1]["content"])
        if "dentist" in text:
            return json.dumps({"memory": [{"id": "0", "text": "User had dentist appointment", "attributed_to": "user"}]})
        if "fastapi" in text.lower():
            return json.dumps({"memory": [{"id": "0", "text": "User uses Python FastAPI", "attributed_to": "user"}]})
        return json.dumps({"memory": []})

    mem, _, _ = audit._build_memory(tmp_path, collection_name="t_features", responder=responder)
    try:
        yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        next_week = (datetime.now(timezone.utc).date() + timedelta(days=7)).isoformat()
        exp_id = mem.add("dentist visit", user_id="u1", metadata={"cat": "health", "p": 1}, expiration_date=yesterday)["results"][0]["id"]
        fut_id = mem.add("Python FastAPI project", user_id="u1", metadata={"cat": "work", "p": 5}, expiration_date=next_week)["results"][0]["id"]

        # Expiration filtering
        hidden = {r["id"] for r in mem.search("dentist fastapi", filters={"user_id": "u1"}, threshold=0.0, show_expired=False)["results"]}
        shown = {r["id"] for r in mem.search("dentist fastapi", filters={"user_id": "u1"}, threshold=0.0, show_expired=True)["results"]}
        assert exp_id not in hidden
        assert fut_id in hidden
        assert exp_id in shown

        # Explain score_details (without fastembed/spacy, bm25/entity boosts stay 0.0)
        exp_res = mem.search("Python FastAPI", filters={"user_id": "u1"}, threshold=0.0, explain=True)["results"]
        assert exp_res
        details = exp_res[0]["score_details"]
        assert set(details.keys()) == {
            "semantic_score",
            "bm25_score",
            "entity_boost",
            "raw_score",
            "max_possible_score",
            "final_score",
            "threshold",
        }
        assert details["bm25_score"] == 0.0
        assert details["entity_boost"] == 0.0
        assert details["max_possible_score"] == 1.0

        # Metadata filters (eq + gte + NOT)
        work_hits = mem.search("fastapi", filters={"user_id": "u1", "cat": "work", "p": {"gte": 5}}, threshold=0.0)["results"]
        assert [r["id"] for r in work_hits] == [fut_id]
        not_work = mem.search("dentist", filters={"user_id": "u1", "NOT": [{"cat": "work"}]}, threshold=0.0, show_expired=True)["results"]
        assert fut_id not in {r["id"] for r in not_work}

        # Hosted-only temporal/decay APIs raise ValueError in OSS
        with pytest.raises(ValueError, match="not supported"):
            mem.add("x", user_id="u1", timestamp="2025-01-01T00:00:00Z")
        with pytest.raises(ValueError, match="not supported"):
            mem.search("x", filters={"user_id": "u1"}, reference_date="2025-01-01")
        with pytest.raises(ValueError, match="not supported"):
            mem.project.update(decay=True)
    finally:
        audit._close_memory_fully(mem)


def test_persistence_across_close_and_reopen_and_close_only_lock_trap(tmp_path):
    def responder(_m, _kw):
        return json.dumps({"memory": [{"id": "0", "text": "User likes Carnatic music", "attributed_to": "user"}]})

    mem1, _, _ = audit._build_memory(tmp_path, collection_name="t_persist", responder=responder)
    mem_id = mem1.add("I like Carnatic music", user_id="u_persist")["results"][0]["id"]

    # Memory.close() alone leaves Qdrant client lock open.
    mem1.close()
    with pytest.raises(RuntimeError, match="already accessed"):
        mem_conflict, _, _ = audit._build_memory(tmp_path, collection_name="t_persist", responder=responder)
        audit._close_memory_fully(mem_conflict)

    # Closing vector_store.client allows clean reopen with persisted vector + history.
    mem1.vector_store.client.close()
    mem2, _, _ = audit._build_memory(tmp_path, collection_name="t_persist", responder=responder)
    try:
        got = mem2.get(mem_id)
        assert got is not None
        assert got["memory"] == "User likes Carnatic music"
        hits = mem2.search("Carnatic music", filters={"user_id": "u_persist"}, threshold=0.0)["results"]
        assert any(r["id"] == mem_id for r in hits)
        assert len(mem2.history(mem_id)) == 1
    finally:
        audit._close_memory_fully(mem2)


def test_audit_report_schema_uses_only_valid_statuses():
    report = audit.run_audit()
    assert len(report["capabilities"]) == 16
    for name, cap in report["capabilities"].items():
        assert cap["status"] in audit.VALID_STATUSES, f"Invalid status for {name}: {cap['status']}"
    assert report["telemetry_and_isolation"]["network_blocked"] is True
    assert report["telemetry_and_isolation"]["cost_inr"] == 0
    assert report["contradiction_and_add_only_audit"]["both_old_and_new_active"] is True
