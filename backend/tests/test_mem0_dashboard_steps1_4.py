"""Comprehensive offline regression tests for Mem0 dashboard Steps 1–4."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.companion import config_catalog as catalog
from app.companion import config_changes, memory_assist, playground, playground_setups, store
from app.companion.agent_config import AgentConfig, ConfigError
from app.companion.models import CompanionSettings
from app.companion.release_b_engines.contract import Exchange, Owner, RecordView, SaveOutcome, WriterReply, WriterSelection
from app.services import token_meter


# --- B1: fact_card backward compatibility ------------------------------------

def test_store_fact_card_missing_column_fallback_and_refusal(monkeypatch):
    class MissingColError(Exception):
        code = "PGRST204"

    calls = []

    class FakeTable:
        def __init__(self):
            self._payload = None

        def insert(self, row):
            self._payload = row
            return self

        def update(self, row):
            self._payload = row
            return self

        def eq(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def select(self, *a, **k):
            return self

        def execute(self):
            calls.append(dict(self._payload or {}))
            if self._payload and "fact_card" in self._payload:
                raise MissingColError("Could not find the 'fact_card' column of 'companions'")
            return SimpleNamespace(data=[{"id": "c1", "fact_card": False}])

    monkeypatch.setattr(store, "get_supabase", lambda: SimpleNamespace(table=lambda name: FakeTable()))

    # fact_card=False retries cleanly without fact_card
    res = asyncio.run(store.update_companion("t1", "c1", {"fact_card": False, "name": "Maya"}))
    assert res["id"] == "c1"
    assert "fact_card" in calls[0] and "fact_card" not in calls[1]

    # fact_card=True explicitly refuses instead of silently dropping
    with pytest.raises(ValueError, match="DRAFT_companion_fact_card.sql"):
        asyncio.run(store.update_companion("t1", "c1", {"fact_card": True}))
    with pytest.raises(ValueError, match="DRAFT_companion_fact_card.sql"):
        asyncio.run(store.create_companion("t1", CompanionSettings(name="Guru", fact_card=True)))


# --- Phase 1: expiration date, AI assist, model comparison, config history ---

def test_agent_config_memory_expiration_date_validation():
    base = dict(
        tenant_id="t1",
        agent_id="a1",
        engine="mem0_oss",
        reply_model_id="openai/gpt-6-luna",
        writer_model_id="openai/gpt-6-luna",
    )
    cfg = AgentConfig(**base, memory_expiration_date="2027-06-30")
    cfg.validate()
    assert cfg.to_dict()["memory_expiration_date"] == "2027-06-30"

    AgentConfig(**base, memory_expiration_date=None).validate()

    with pytest.raises(ConfigError, match="YYYY-MM-DD"):
        AgentConfig(**base, memory_expiration_date="30/06/2027").validate()
    with pytest.raises(ConfigError, match="valid calendar date"):
        AgentConfig(**base, memory_expiration_date="2027-02-30").validate()


def test_memory_assist_instructions_and_categories():
    # Refuses cleanly with no writer model (no default model, no silent substitution)
    with pytest.raises(memory_assist.AssistUnavailableError, match="Choose a memory writer"):
        memory_assist.suggest_extraction_instructions(
            writer_model_id=None,
            business_brief="Dental clinic assistant",
            writer_call=lambda msgs, mid: memory_assist.AssistReply(text="{}", model_id=mid),
        )

    def fake_writer(msgs, mid):
        if "categories" in msgs[0]["content"]:
            return memory_assist.AssistReply(
                text=json.dumps({
                    "categories": [
                        {"name": "Dental History", "reason": "Tracks treatments and sensitivity."},
                        {"name": "personal", "reason": "Duplicate default should be filtered out."},
                        {"name": "insurance_plan", "reason": "Tracks policy details."},
                    ]
                }),
                model_id=mid,
                input_tokens=120,
                output_tokens=60,
                cost_usd=0.0002,
            )
        return memory_assist.AssistReply(
            text=json.dumps({
                "customer_instructions": "Remember allergies and preferred dentist.",
                "assistant_instructions": "Record promised appointment callbacks.",
                "remember_rules": ["Preferred clinic branch", "Preferred clinic branch"],
                "ignore_rules": ["OTP codes"],
            }),
            model_id=mid,
            input_tokens=150,
            output_tokens=80,
            cost_usd=0.0003,
        )

    ins = memory_assist.suggest_extraction_instructions(
        writer_model_id="openai/gpt-6-luna",
        business_brief="Dental clinic assistant",
        languages=["en", "ta"],
        detail_level="concise",
        writer_call=fake_writer,
    )
    assert ins["applied"] is False
    assert ins["model_used"] == "openai/gpt-6-luna"
    assert ins["suggestion"]["remember_rules"] == ["Preferred clinic branch"]
    assert ins["usage"]["input_tokens"] == 150

    cats = memory_assist.suggest_memory_categories(
        writer_model_id="openai/gpt-6-luna",
        business_brief="Dental clinic assistant",
        writer_call=fake_writer,
    )
    assert cats["applied"] is False
    names = [c["name"] for c in cats["categories"]]
    assert "dental_history" in names
    assert "insurance_plan" in names
    assert "personal" not in names  # default duplicate excluded

    # Secret rejection
    with pytest.raises(ConfigError, match="Plaintext credential"):
        memory_assist.suggest_extraction_instructions(
            writer_model_id="openai/gpt-6-luna",
            business_brief="Use sk-1234567890abcdef in replies",
            writer_call=fake_writer,
        )


def test_model_comparison_is_honest_and_respects_pricing_visibility():
    entries = catalog.MODEL_CATALOG[:3]
    rows = memory_assist.build_model_comparison(entries, measurements={}, include_pricing=True)
    assert len(rows) == len(entries)
    for row in rows:
        assert row["measured_median_latency_ms"] is None
        assert row["measured_accuracy"] is None
        assert row["sample_count"] == 0
        assert "verification_status" not in row

    hidden = memory_assist.build_model_comparison(entries, include_pricing=False)
    assert all(r["pricing"] is None for r in hidden)


def test_config_changes_includes_expanded_fields_and_restore_note():
    for field in (
        "memory_categories",
        "retrieval_config",
        "memory_decay",
        "retention_memory_days",
        "retention_chat_days",
        "memory_expiration_date",
    ):
        assert field in config_changes.FIELDS
    assert "extraction rules" in config_changes.RESTORE_NOTE


# --- Phase 2: lexical usage hint & isolated Search Memories ----------------

def test_match_used_memories_distinguishes_hint_from_included_only():
    supplied = [
        {"id": "m1", "text": "Customer lives in Madurai and loves filter coffee."},
        {"id": "m2", "text": "Customer sister Divya is getting married in May."},
    ]
    annotated = playground_setups.match_used_memories(
        supplied,
        "Since you are in Madurai, I can suggest a nearby filter coffee spot!",
    )
    by_id = {m["id"]: m for m in annotated}
    assert by_id["m1"]["referenced"] is True
    assert by_id["m1"]["usage_evidence"] == "lexical_hint"
    assert "madurai" in by_id["m1"]["matched_terms"]
    assert by_id["m2"]["referenced"] is False
    assert by_id["m2"]["usage_evidence"] == "included_only"


def test_notice_held_reflects_playground_isolation():
    assert "separate from production" in playground_setups.NOTICE_HELD
    assert "business's AI calls can pause" not in playground_setups.NOTICE_HELD


# --- Phase 3: feedback fallback, pagination, diagnostics summary, expiry ---

def test_request_feedback_handles_missing_table_gracefully(monkeypatch):
    class MissingTableError(Exception):
        code = "PGRST205"

    class FakeTable:
        def select(self, *a, **k):
            return self

        def upsert(self, *a, **k):
            return self

        def eq(self, *a, **k):
            return self

        def in_(self, *a, **k):
            return self

        def execute(self):
            raise MissingTableError("Could not find the table 'public.companion_request_feedback'")

    monkeypatch.setattr(store, "get_supabase", lambda: SimpleNamespace(table=lambda name: FakeTable()))
    got = asyncio.run(store.get_request_feedback("t1", [1, 2]))
    assert got == {"feedback": {}, "storage_pending": True}

    saved = asyncio.run(store.save_request_feedback("t1", 1, "Missing memory", "u1"))
    assert saved["persisted"] is False
    assert saved["storage_pending"] is True


def test_summarize_diagnostics_aggregates_stage_latency_failures_and_agents():
    stats = [
        {
            "companion_id": "a1",
            "status": 200,
            "ms": 500,
            "diagnostics": {
                "version": 1,
                "outcome": "done",
                "stages_ms": {"embedding": 80, "memory_retrieval": 120, "reply_generation": 300},
                "usage": {"calls": 2, "calls_with_usage": 2, "input_tokens": 100, "output_tokens": 40, "embedding_tokens": 20},
            },
        },
        {
            "companion_id": "a1",
            "status": 500,
            "ms": 1200,
            "diagnostics": {
                "version": 1,
                "outcome": "error",
                "failure_code": "reply_unavailable",
                "failed_stages": ["reply_generation"],
                "stages_ms": {"memory_retrieval": 200, "reply_generation": 900},
                "usage": {"calls": 1, "calls_with_usage": 0},
            },
        },
    ]
    summary = store._summarize_diagnostics(stats)
    assert summary["measured_requests"] == 2
    assert summary["stage_latency"]["embedding"]["median_ms"] == 80
    assert summary["stage_latency"]["reply_generation"]["count"] == 2
    assert summary["failure_codes"] == {"reply_unavailable": 1}
    assert summary["failed_stages"] == {"reply_generation": 1}
    assert summary["tokens"]["input_tokens"] == 100
    assert summary["tokens"]["calls"] == 3
    assert summary["tokens"]["calls_with_usage"] == 2
    assert summary["by_companion"]["a1"]["success_rate"] == 0.5


# --- Phase 4: Playground vs production token metering separation -----------

def test_token_meter_separates_playground_from_production_agents():
    assert token_meter.product_of("companion_reply") == "agents"
    assert token_meter.is_embedding("embed_companion") is True
    with playground.use(playground.Overrides()):
        assert token_meter._metered_purpose("companion_reply") == "sim_playground_companion_reply"
        assert token_meter.product_of(token_meter._metered_purpose("companion_reply")) == "testing"
        emb_purpose = token_meter._metered_purpose("embed_companion")
        assert emb_purpose == "sim_playground_embed_companion"
        assert token_meter.is_embedding(emb_purpose) is True
        assert token_meter.product_of(emb_purpose) == "testing"
    # Outside playground scope, production metering is untouched
    assert token_meter._metered_purpose("companion_reply") == "companion_reply"
    assert token_meter.product_of(token_meter._metered_purpose("companion_reply")) == "agents"


def test_config_changes_patch_clears_nullable_expiration_date():
    cfg = AgentConfig(
        tenant_id="t1",
        agent_id="a1",
        engine="mem0_oss",
        reply_model_id="openai/gpt-6-luna",
        writer_model_id="openai/gpt-6-luna",
        memory_expiration_date="2027-06-30",
    )
    patch = config_changes._patch(cfg, {"memory_expiration_date": None})
    assert patch == {"memory_expiration_date": None}
    # Omitted key must NOT clear the existing date
    assert config_changes._patch(cfg, {}) == {}
