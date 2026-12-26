"""Tests for reviewed historical import, incremental chat catch-up, and Card V1 prohibition.

All fixtures and text are 100% synthetic. Runs across both SQLite and Postgres backends where
applicable via the repository's `release_b_backend` harness.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet

os.environ["MEM0_TELEMETRY"] = "false"
os.environ.setdefault("MEM0_DIR", tempfile.mkdtemp(prefix="anril-mem0-reviewed-test-"))
pytest.importorskip("mem0")

from app.companion import release_b_bootstrap as boot
from app.companion import release_b_runtime, store as companion_store
from app.companion.agent_config import Actor, AgentConfigStore, UNITS_PER_USD
from app.companion.lifecycle.forgetting import ForgettingService, ForgettingStore
from app.companion.migration.copier import EngineNamespaceStore
from app.companion.migration.cutover import CutoverApproval, CutoverController
from app.companion.migration.live_flow import (
    CardV1Store,
    LiveMigrationContext,
    LiveMigrationRunner,
    MigrationPreflightError,
)
from app.companion.migration.live_importer import ImportCheckpointStore
from app.companion.migration.planner import MemoryRecord
from app.companion.migration.reviewed_import import (
    CardV1SourceForbiddenError,
    CatchUpPlanner,
    CrossTenantDatasetError,
    DatasetIntegrityError,
    import_reviewed_memories,
    load_reviewed_dataset,
    reviewed_import_key,
    run_incremental_catchup,
    stable_exchange_id,
    verify_dataset_integrity,
)
from app.companion.migration.rollback import execute_rollback, rehearse_rollback
from app.companion.migration.service import MigrationService
from app.companion.migration.source_reader import (
    CrossTenantSourceAccessError,
    DefaultCompanionSourceBackend,
    ReviewedSourceBackend,
)
from app.companion.migration.verifier import RetrievalProbe, VerificationReport
from app.companion.release_b_engines.contract import Owner, ProviderCallBlocked, WriterReply, WriterSelection
from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine
from tests.fake_supabase import FakeSupabase
from tests.test_release_b_gateway import ADMIN, _policy
from tests.test_release_b_jothidar_migration_e2e import JothidarNetwork, _bow, _test_price_for_gemini
from tests.test_release_b_runtime_e2e import FakeCompanionStore, _make_companion
from tests.test_release_b_startup import Network, _register_keys, env  # noqa: F401 (fixture)

TENANT = "tenant-synth"
AGENT = "agent-synth"
CUTOFF = "2026-12-25T16:28:08+00:00"
REPLY_MODEL = "google/gemini-3.8-flash"
WRITER_MODEL = "openai/gpt-6-luna"


class _NoopForgetAdapter:
    def delete_target(self, tenant_id, end_user_id, action_kind, *, target_id, content_hash, cutoff_at, replacement_text) -> bool:
        return True

    def verify_absent(self, tenant_id, end_user_id, action_kind, *, target_id, content_hash, cutoff_at) -> bool:
        return True


class _SpyCalls:
    """Deterministic offline ProviderCalls that fails if LLM writer is ever invoked during import."""

    def __init__(self, *, fail_on_write: bool = True, fail_after_embeds: int | None = None) -> None:
        self.embed_calls: list[tuple[str, str, str]] = []
        self.write_calls: list[tuple[str, str]] = []
        self.fail_on_write = fail_on_write
        self.fail_after_embeds = fail_after_embeds

    def embed(self, text: str, *, kind: str, idempotency_key: str) -> list[float]:
        if self.fail_after_embeds is not None and len(self.embed_calls) >= self.fail_after_embeds:
            raise ProviderCallBlocked("simulated_outage", "Simulated embedding failure")
        self.embed_calls.append((text, kind, idempotency_key))
        return _bow(text)

    def write(self, messages: list[dict], *, model_id: str, idempotency_key: str,
              max_output_tokens: int, json_mode: bool = True, writer_role: str = "single") -> WriterReply:
        if self.fail_on_write:
            raise AssertionError("LLM writer must never be called during reviewed historical import")
        prompt_text = json.dumps(messages)
        self.write_calls.append((model_id, prompt_text))
        facts = re.findall(r"FACT\[([^\]]+)\]", prompt_text)
        return WriterReply(
            text=json.dumps({"memory": [{"text": f} for f in facts]}),
            model_id=model_id,
            input_tokens=50,
            output_tokens=10,
        )


def _sample_rows(tenant: str = TENANT, agent: str = AGENT) -> list[dict]:
    return [
        {
            "tenant_id": tenant,
            "agent_id": agent,
            "end_user_id": "user-1",
            "memory_id": "mem-1",
            "text": "Lives in Pune",
            "said_at": "2026-12-20T10:00:00+00:00",
            "source_exchange_id": "ex-101",
            "slot": "home_city",
            "source_quote_hash": "qhash-1",
            "reviewed_by": "reviewer-a",
            "status": "accepted",
        },
        {
            "tenant_id": tenant,
            "agent_id": agent,
            "end_user_id": "user-1",
            "memory_id": "mem-2",
            "text": "Allergic to cashews",
            "said_at": "2026-12-21T11:30:00+00:00",
            "source_exchange_id": "ex-102",
            "slot": None,
            "source_quote_hash": "qhash-2",
            "reviewed_by": "reviewer-a",
            "status": "accepted",
        },
        {
            "tenant_id": tenant,
            "agent_id": agent,
            "end_user_id": "user-2",
            "memory_id": "mem-3",
            "text": "Works as a baker in Nashik",
            "said_at": "2026-12-22T09:15:00+00:00",
            "source_exchange_id": "ex-201",
            "slot": "job",
            "source_quote_hash": "qhash-3",
            "reviewed_by": "reviewer-b",
            "status": "accepted",
        },
        {
            "tenant_id": tenant,
            "agent_id": agent,
            "end_user_id": "user-2",
            "memory_id": "mem-4-ambig",
            "text": "Maybe planning a trip next month",
            "said_at": "2026-12-23T08:00:00+00:00",
            "source_exchange_id": "ex-202",
            "slot": None,
            "source_quote_hash": "qhash-4",
            "reviewed_by": "reviewer-b",
            "status": "excluded_ambiguous",
        },
    ]


def _write_jsonl_and_manifest(tmp_path: Path, rows: list[dict], *, cutoff_at: str = CUTOFF) -> tuple[Path, Path, str]:
    ds_path = tmp_path / "reviewed.jsonl"
    raw = "\n".join(json.dumps(r) for r in rows) + "\n"
    ds_path.write_text(raw, encoding="utf-8")
    digest = hashlib.sha256(ds_path.read_bytes()).hexdigest()
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps({
            "tenant_id": TENANT,
            "agent_id": AGENT,
            "cutoff_at": cutoff_at,
            "sha256": digest,
            "row_count": len(rows),
        }),
        encoding="utf-8",
    )
    return ds_path, manifest_path, digest


class _CardV1TrapSupabase(FakeSupabase):
    """Test double that fails immediately if any code touches Card V1 `companion_memory_facts`."""

    def table(self, name: str):
        if name == "companion_memory_facts":
            raise AssertionError("Card V1 table 'companion_memory_facts' must NEVER be touched")
        return super().table(name)


def _open_mem0(tmp_path: Path, release_b_backend: str, pg_target=None):
    if release_b_backend == "postgres":
        assert pg_target is not None
        return Mem0ReleaseBEngine.open_production(pg_target, environment="reviewed_test")
    return Mem0ReleaseBEngine.open_local(tmp_path / "mem0_local")


# --- 1. Card V1 refusal & dataset validation --------------------------------------------------------


@pytest.mark.parametrize("bad_fields", [
    {"engine": "card"},
    {"source": "card_v1"},
    {"source_engine": "card"},
    {"source_table": "companion_memory_facts"},
])
def test_card_v1_source_row_is_hard_refused(tmp_path: Path, bad_fields: dict):
    rows = _sample_rows()
    rows[1] = {**rows[1], **bad_fields}
    ds_path, manifest_path, _ = _write_jsonl_and_manifest(tmp_path, rows)

    with pytest.raises(CardV1SourceForbiddenError):
        load_reviewed_dataset(
            ds_path,
            tenant_id=TENANT,
            agent_id=AGENT,
            cutoff_at=CUTOFF,
            manifest_path=manifest_path,
        )


def test_reviewed_source_backend_refuses_card_engine_read(tmp_path: Path):
    ds_path, manifest_path, _ = _write_jsonl_and_manifest(tmp_path, _sample_rows())
    ds = load_reviewed_dataset(
        ds_path, tenant_id=TENANT, agent_id=AGENT, cutoff_at=CUTOFF, manifest_path=manifest_path
    )
    backend = ReviewedSourceBackend(ds)
    with pytest.raises(CardV1SourceForbiddenError):
        backend.read_snapshot(TENANT, AGENT, "card")
    with pytest.raises(CardV1SourceForbiddenError):
        backend.read_snapshot(TENANT, AGENT, "card_v1")


def test_manifest_checksum_mismatch_fails_closed_before_import(tmp_path: Path):
    ds_path, manifest_path, _ = _write_jsonl_and_manifest(tmp_path, _sample_rows())
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(DatasetIntegrityError, match="mismatch"):
        verify_dataset_integrity(ds_path, manifest_path=manifest_path)

    with pytest.raises(DatasetIntegrityError, match="mismatch"):
        load_reviewed_dataset(
            ds_path,
            tenant_id=TENANT,
            agent_id=AGENT,
            cutoff_at=CUTOFF,
            manifest_path=manifest_path,
        )


def test_cross_tenant_and_duplicate_memory_id_fail_closed(tmp_path: Path):
    cross_rows = _sample_rows()
    cross_rows[2]["tenant_id"] = "other-tenant"
    ds_path, manifest_path, _ = _write_jsonl_and_manifest(tmp_path, cross_rows)

    with pytest.raises((CrossTenantDatasetError, CrossTenantSourceAccessError, PermissionError)):
        load_reviewed_dataset(
            ds_path, tenant_id=TENANT, agent_id=AGENT, cutoff_at=CUTOFF, manifest_path=manifest_path
        )

    dup_rows = _sample_rows()
    dup_rows[2]["memory_id"] = dup_rows[0]["memory_id"]
    dup_path = tmp_path / "dup.json"
    dup_path.write_text(json.dumps({"cutoff_at": CUTOFF, "rows": dup_rows}), encoding="utf-8")
    with pytest.raises(DatasetIntegrityError, match="Duplicate memory_id"):
        load_reviewed_dataset(dup_path, tenant_id=TENANT, agent_id=AGENT, cutoff_at=CUTOFF)


def test_said_at_after_cutoff_is_rejected(tmp_path: Path):
    rows = _sample_rows()
    rows[0]["said_at"] = "2026-12-25T16:28:09+00:00"
    ds_path, manifest_path, _ = _write_jsonl_and_manifest(tmp_path, rows)
    with pytest.raises(DatasetIntegrityError, match="after cutoff"):
        load_reviewed_dataset(
            ds_path, tenant_id=TENANT, agent_id=AGENT, cutoff_at=CUTOFF, manifest_path=manifest_path
        )


# --- 2. Idempotent import, metadata fidelity, restart & forgetting ----------------------------------


def test_reviewed_import_skips_ambiguous_preserves_metadata_and_is_idempotent_on_restart(
    tmp_path: Path, release_b_backend: str, request: pytest.FixtureRequest
):
    pg = request.getfixturevalue("pg_target") if release_b_backend == "postgres" else None
    ds_path, manifest_path, _ = _write_jsonl_and_manifest(tmp_path, _sample_rows())
    ds = load_reviewed_dataset(
        ds_path, tenant_id=TENANT, agent_id=AGENT, cutoff_at=CUTOFF, manifest_path=manifest_path
    )
    assert len(ds.accepted) == 3
    assert len(ds.excluded_ambiguous) == 1

    engine = _open_mem0(tmp_path, release_b_backend, pg)
    cp_target = pg if pg is not None else tmp_path / "cp.sqlite"
    try:
        calls1 = _SpyCalls(fail_on_write=True)
        cp1 = ImportCheckpointStore(cp_target)
        try:
            # Simulate a mid-run crash after importing 1 row.
            res1 = import_reviewed_memories(
                ds,
                engine=engine,
                migration_id="mig-rev-1",
                calls_factory=lambda _owner: calls1,
                checkpoint=cp1,
                interrupt_after=1,
            )
        finally:
            cp1.close()

        assert res1.status == "interrupted"
        assert res1.imported_now == ("mem-1",)
        assert res1.llm_calls == 0
        assert len(calls1.embed_calls) == 1
        assert calls1.embed_calls[0][2] == f"mig:{reviewed_import_key('mig-rev-1', 'user-1', 'mem-1')}"

        # Simulate restart with fresh checkpoint store & engine calls.
        calls2 = _SpyCalls(fail_on_write=True)
        cp2 = ImportCheckpointStore(cp_target)
        try:
            res2 = import_reviewed_memories(
                ds,
                engine=engine,
                migration_id="mig-rev-1",
                calls_factory=lambda _owner: calls2,
                checkpoint=cp2,
            )
            # Rerun after completion must import 0 and pay 0 embeddings.
            res3 = import_reviewed_memories(
                ds,
                engine=engine,
                migration_id="mig-rev-1",
                calls_factory=lambda _owner: calls2,
                checkpoint=cp2,
            )
        finally:
            cp2.close()

        assert res2.status == "completed"
        assert res2.imported_now == ("mem-2", "mem-3")
        assert res2.skipped_already_imported == ("mem-1",)
        assert res2.skipped_excluded_ambiguous == ("mem-4-ambig",)
        assert res2.llm_calls == 0
        assert len(calls2.embed_calls) == 2

        assert res3.status == "completed"
        assert res3.imported_now == ()
        assert res3.skipped_already_imported == ("mem-1", "mem-2", "mem-3")
        assert len(calls2.embed_calls) == 2

        # Verify exact metadata, said_at, slot, source_exchange_id, and absence of excluded_ambiguous.
        u1_records = engine.list_records(Owner(TENANT, AGENT, "user-1"))
        u2_records = engine.list_records(Owner(TENANT, AGENT, "user-2"))
        assert {r.text for r in u1_records} == {"Lives in Pune", "Allergic to cashews"}
        assert {r.text for r in u2_records} == {"Works as a baker in Nashik"}
        assert not any("Maybe planning" in r.text for r in u2_records)

        by_text = {r.text: r for r in (*u1_records, *u2_records)}
        assert by_text["Lives in Pune"].said_at == "2026-12-20T10:00:00+00:00"
        assert by_text["Lives in Pune"].created_at == "2026-12-20T10:00:00+00:00"
        assert by_text["Lives in Pune"].slot == "home_city"
        assert by_text["Works as a baker in Nashik"].slot == "job"

        raw_u1 = engine.list_imported_records(Owner(TENANT, AGENT, "user-1"), migration_id="mig-rev-1")
        by_src = {r["metadata"]["source_record_id"]: r["metadata"] for r in raw_u1}
        assert by_src["mem-1"]["source_exchange_id"] == "ex-101"
        assert by_src["mem-1"]["import_key"] == "reviewed:mig-rev-1:user-1:mem-1"
        assert by_src["mem-1"]["migration_origin"] == "reviewed_chat"
        assert by_src["mem-2"]["source_exchange_id"] == "ex-102"
    finally:
        engine.close()


def test_reviewed_import_respects_forgetting_and_erasure_markers(
    tmp_path: Path, release_b_backend: str, request: pytest.FixtureRequest
):
    pg = request.getfixturevalue("pg_target") if release_b_backend == "postgres" else None
    ds_path, manifest_path, _ = _write_jsonl_and_manifest(tmp_path, _sample_rows())
    ds = load_reviewed_dataset(
        ds_path, tenant_id=TENANT, agent_id=AGENT, cutoff_at=CUTOFF, manifest_path=manifest_path
    )
    engine = _open_mem0(tmp_path, release_b_backend, pg)
    fg_store = ForgettingStore(pg if pg is not None else tmp_path / "forgetting.sqlite")
    try:
        fg_svc = ForgettingService(fg_store)
        adapter = _NoopForgetAdapter()
        # Erase user-2 completely and forget mem-2 for user-1.
        tok = fg_store.issue_confirmation_token(
            tenant_id=TENANT,
            end_user_id="user-2",
            action_kind="erase_all",
            actor_id="admin-1",
            now=datetime(2026, 12, 24, 11, 59, tzinfo=timezone.utc),
        )
        fg_svc.execute(
            tenant_id=TENANT,
            end_user_id="user-2",
            actor_id="admin-1",
            action_kind="erase_all",
            adapter=adapter,
            confirmation_token=tok.token,
            now=datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc),
        )
        fg_svc.execute(
            tenant_id=TENANT,
            end_user_id="user-1",
            actor_id="admin-1",
            action_kind="forget_fact",
            adapter=adapter,
            target_text="Allergic to cashews",
            target_id="mem-2",
            now=datetime(2026, 12, 24, 12, 5, tzinfo=timezone.utc),
        )

        calls = _SpyCalls(fail_on_write=True)
        res = import_reviewed_memories(
            ds,
            engine=engine,
            migration_id="mig-fg-1",
            calls_factory=lambda _owner: calls,
            forgetting_store=fg_store,
            checkpoint_path=pg if pg is not None else tmp_path / "cp_fg.sqlite",
        )
        assert res.imported_now == ("mem-1",)
        assert set(res.skipped_forgotten) == {"mem-2", "mem-3"}
        assert len(calls.embed_calls) == 1
        assert [r.text for r in engine.list_records(Owner(TENANT, AGENT, "user-1"))] == ["Lives in Pune"]
        assert engine.list_records(Owner(TENANT, AGENT, "user-2")) == []
    finally:
        fg_store.close()
        engine.close()


# --- 3. Incremental chat catch-up -------------------------------------------------------------------


def test_incremental_catchup_cutoff_ordering_scrubbing_dedup_forgetting_and_crash_resume(
    tmp_path: Path, release_b_backend: str, request: pytest.FixtureRequest
):
    pg = request.getfixturevalue("pg_target") if release_b_backend == "postgres" else None
    fg_store = ForgettingStore(pg if pg is not None else tmp_path / "fg_cu.sqlite")
    cp_target = pg if pg is not None else tmp_path / "cp_cu.sqlite"
    cp = ImportCheckpointStore(cp_target)
    db = _CardV1TrapSupabase()
    try:
        # Seed a forget_fact marker and a correction marker for user-1, plus erase_all for user-erased.
        fg_svc = ForgettingService(fg_store)
        adapter = _NoopForgetAdapter()
        fg_svc.execute(
            tenant_id=TENANT,
            end_user_id="user-1",
            actor_id="admin-1",
            action_kind="forget_fact",
            adapter=adapter,
            target_text="FACT[Secret old hobby is stamp collecting]",
            target_id="msg-deleted",
            now=datetime(2026, 12, 25, 17, 0, tzinfo=timezone.utc),
        )
        tok = fg_store.issue_confirmation_token(
            tenant_id=TENANT,
            end_user_id="user-erased",
            action_kind="erase_all",
            actor_id="admin-1",
            now=datetime(2026, 12, 25, 17, 59, tzinfo=timezone.utc),
        )
        fg_svc.execute(
            tenant_id=TENANT,
            end_user_id="user-erased",
            actor_id="admin-1",
            action_kind="erase_all",
            adapter=adapter,
            confirmation_token=tok.token,
            now=datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc),
        )

        # Put messages into companion_messages in mixed order (including <= cutoff, PII, forgotten).
        db.add(
            "companion_messages",
            id="msg-at-cutoff",
            tenant_id=TENANT,
            companion_id=AGENT,
            end_user_id="user-1",
            role="user",
            content="At cutoff should be skipped",
            created_at=CUTOFF,
            conversation_id="conv-1",
        )
        db.add(
            "companion_messages",
            id="msg-before-cutoff",
            tenant_id=TENANT,
            companion_id=AGENT,
            end_user_id="user-1",
            role="user",
            content="Before cutoff should be skipped",
            created_at="2026-12-25T15:00:00+00:00",
            conversation_id="conv-1",
        )
        db.add(
            "companion_messages",
            id="msg-deleted",
            tenant_id=TENANT,
            companion_id=AGENT,
            end_user_id="user-1",
            role="user",
            content="FACT[Secret old hobby is stamp collecting]",
            created_at="2026-12-25T16:35:00+00:00",
            conversation_id="conv-1",
        )
        db.add(
            "companion_messages",
            id="msg-erased-user",
            tenant_id=TENANT,
            companion_id=AGENT,
            end_user_id="user-erased",
            role="user",
            content="I moved to Kochi",
            created_at="2026-12-25T16:36:00+00:00",
            conversation_id="conv-erased",
        )
        # Out-of-order insertion: msg-2 (newer) added before msg-1 (older), both with PII.
        db.add(
            "companion_messages",
            id="msg-2",
            tenant_id=TENANT,
            companion_id=AGENT,
            end_user_id="user-1",
            role="user",
            content="My OTP is 482910 and I moved to Bengaluru",
            created_at="2026-12-25T16:45:00+00:00",
            conversation_id="conv-1",
        )
        db.add(
            "companion_messages",
            id="msg-1",
            tenant_id=TENANT,
            companion_id=AGENT,
            end_user_id="user-1",
            role="user",
            content="Call me at +91 9876543210; I was born on 14 May 1995 in Madurai; I work in textiles",
            created_at="2026-12-25T16:40:00+00:00",
            conversation_id="conv-1",
        )

        for message_id, user, minute, conversation in (
            ("msg-deleted", "user-1", 35, "conv-1"),
            ("msg-erased-user", "user-erased", 36, "conv-erased"),
            ("msg-1", "user-1", 40, "conv-1"),
            ("msg-2", "user-1", 45, "conv-1"),
        ):
            db.add(
                "companion_messages", id=f"{message_id}-reply", tenant_id=TENANT, companion_id=AGENT,
                end_user_id=user, role="assistant", content="Noted.",
                created_at=f"2026-12-25T16:{minute:02}:01+00:00", conversation_id=conversation,
            )

        delivered: list[tuple[str, str, str]] = []
        fail_on_second = {"armed": True}

        def processor(owner: Owner, exchange) -> str:
            if fail_on_second["armed"] and len(delivered) == 1:
                fail_on_second["armed"] = False
                raise RuntimeError("simulated mid-catchup crash")
            delivered.append((owner.user_id, exchange.exchange_id, exchange.user_text))
            return "processed"

        # 1. Run via companion_messages db: crashes on 2nd valid exchange after checkpointing 1st.
        res1 = run_incremental_catchup(
            tenant_id=TENANT,
            agent_id=AGENT,
            cutoff_at=CUTOFF,
            migration_id="mig-cu-1",
            db=db,
            forgetting_store=fg_store,
            checkpoint=cp,
            processor=processor,
        )
        assert res1.queued_or_processed == 1
        assert res1.skipped_deleted == 2
        assert len(res1.errors) == 1
        assert delivered[0][1] == stable_exchange_id(
            TENANT, AGENT, "user-1", "msg-1", "2026-12-25T16:40:00+00:00"
        )
        # Verify Phase 2C privacy scrubbing occurred before reaching writer!
        first_text = delivered[0][2]
        assert "9876543210" not in first_text
        assert "14 May 1995" not in first_text
        assert "Madurai" not in first_text
        assert "textiles" in first_text

        # 2. Restart / resume: msg-1 is deduplicated, msg-2 succeeds!
        res2 = run_incremental_catchup(
            tenant_id=TENANT,
            agent_id=AGENT,
            cutoff_at=CUTOFF,
            migration_id="mig-cu-1",
            db=db,
            forgetting_store=fg_store,
            checkpoint=cp,
            processor=processor,
        )
        assert res2.deduplicated == 1
        assert res2.queued_or_processed == 1
        assert res2.skipped_deleted == 2
        assert res2.errors == ()
        assert len(delivered) == 2
        assert delivered[1][1] == stable_exchange_id(
            TENANT, AGENT, "user-1", "msg-2", "2026-12-25T16:45:00+00:00"
        )
        assert "482910" not in delivered[1][2]
        assert "Bengaluru" in delivered[1][2]

        # 3. Rerun with explicit messages (including pre-cutoff rows and older slot message):
        #    - pre-cutoff rows are counted in skipped_before_cutoff
        #    - already-processed rows are deduplicated
        #    - older message targeting a slot with newer cursor is never processed.
        res3 = run_incremental_catchup(
            tenant_id=TENANT,
            agent_id=AGENT,
            cutoff_at=CUTOFF,
            migration_id="mig-cu-1",
            messages=[
                {
                    "id": "msg-before-cutoff",
                    "tenant_id": TENANT,
                    "agent_id": AGENT,
                    "end_user_id": "user-1",
                    "user_text": "Old pre-cutoff text",
                    "observed_at": "2026-12-25T15:00:00+00:00",
                },
                {
                    "id": "msg-1",
                    "tenant_id": TENANT,
                    "agent_id": AGENT,
                    "end_user_id": "user-1",
                    "user_text": "Call me at +91 9876543210; I was born on 14 May 1995 in Madurai; I work in textiles",
                    "observed_at": "2026-12-25T16:40:00+00:00",
                },
                {
                    "id": "msg-2",
                    "tenant_id": TENANT,
                    "agent_id": AGENT,
                    "end_user_id": "user-1",
                    "user_text": "My OTP is 482910 and I moved to Bengaluru",
                    "observed_at": "2026-12-25T16:45:00+00:00",
                },
            ],
            cursor=res2.last_cursor,
            forgetting_store=fg_store,
            checkpoint=cp,
            processor=processor,
        )
        assert res3.messages_scanned == 3
        assert res3.skipped_before_cutoff == 1
        assert res3.deduplicated == 2
        assert res3.queued_or_processed == 0
        assert len(delivered) == 2
    finally:
        cp.close()
        fg_store.close()


def test_incremental_catchup_never_overwrites_newer_correction_with_older_message(
    tmp_path: Path, release_b_backend: str, request: pytest.FixtureRequest
):
    pg = request.getfixturevalue("pg_target") if release_b_backend == "postgres" else None
    engine = _open_mem0(tmp_path, release_b_backend, pg)
    try:
        # Import a newer reviewed correction for home_city at T2.
        calls = _SpyCalls(fail_on_write=True)
        newer_ds = load_reviewed_dataset(
            [
                {
                    "tenant_id": TENANT,
                    "agent_id": AGENT,
                    "end_user_id": "user-1",
                    "memory_id": "mem-city-new",
                    "text": "Lives in Bengaluru",
                    "said_at": "2026-12-25T17:00:00+00:00",
                    "source_exchange_id": "ex-new-city",
                    "slot": "home_city",
                    "status": "accepted",
                }
            ],
            tenant_id=TENANT,
            agent_id=AGENT,
            cutoff_at="2026-12-25T17:00:00+00:00",
        )
        import_reviewed_memories(
            newer_ds,
            engine=engine,
            migration_id="mig-corr-1",
            calls_factory=lambda _owner: calls,
            checkpoint_path=pg if pg is not None else tmp_path / "cp_corr.sqlite",
        )

        # Now an older message targeting slot="home_city" at T1 (after cutoff 16:28:08, before 17:00:00) arrives.
        planner = CatchUpPlanner(
            tenant_id=TENANT,
            agent_id=AGENT,
            cutoff_at=CUTOFF,
            migration_id="mig-corr-1",
            engine=engine,
        )
        plan = planner.plan(
            messages=[
                {
                    "id": "msg-stale-city",
                    "tenant_id": TENANT,
                    "agent_id": AGENT,
                    "end_user_id": "user-1",
                    "user_text": "I live in Chennai",
                    "observed_at": "2026-12-25T16:40:00+00:00",
                    "slot": "home_city",
                }
            ]
        )
        assert plan.skipped_deleted == 1
        assert plan.planned == ()
    finally:
        engine.close()


# --- 4. Rollback safety & LiveMigrationRunner E2E ---------------------------------------------------


def test_rollback_of_reviewed_migration_never_overwrites_with_card_v1(
    tmp_path: Path, release_b_backend: str, request: pytest.FixtureRequest
):
    pg = request.getfixturevalue("pg_target") if release_b_backend == "postgres" else None
    store = EngineNamespaceStore(pg if pg is not None else tmp_path / "ns.sqlite")
    cfg_store = AgentConfigStore(pg if pg is not None else tmp_path / "cfg.sqlite")
    controller = CutoverController(pg if pg is not None else tmp_path / "cutover.sqlite")
    try:
        cfg_store.put_policy(_policy(tenant_id=TENANT, daily_limit_usd_pico=2 * UNITS_PER_USD), ADMIN)
        cfg_store.stage_migration_destination(
            TENANT,
            AGENT,
            ADMIN,
            writer_model_id=WRITER_MODEL,
            reply_model_id=REPLY_MODEL,
            memory_enabled=True,
        )
        card_ns = f"source_card_{TENANT}_{AGENT}"
        reviewed_ns = f"migration_mig-rev-rb_{AGENT}"
        controller.register_agent(tenant_id=TENANT, agent_id=AGENT, engine="card", namespace=card_ns)

        # Put a Card V1 fact in old namespace and a reviewed memory in destination namespace.
        store.put_record(
            card_ns,
            MemoryRecord(
                record_id="card-1",
                tenant_id=TENANT,
                agent_id=AGENT,
                client_id="user-1",
                text="Stale Card V1 fact that must never overwrite reviewed memory",
            ),
        )
        store.put_record(
            reviewed_ns,
            MemoryRecord(
                record_id="mem-1",
                tenant_id=TENANT,
                agent_id=AGENT,
                client_id="user-1",
                text="Reviewed memory: Lives in Pune",
                metadata={"migration_origin": "reviewed_chat"},
            ),
        )
        report = VerificationReport(
            migration_id="mig-rev-rb",
            tenant_id=TENANT,
            agent_id=AGENT,
            source_namespace=card_ns,
            target_namespace=reviewed_ns,
            passed=True,
            source_count=1,
            target_count=1,
            counts_match=True,
            meaning_checks_passed=True,
            missing_record_ids=(),
            extra_record_ids=(),
            meaning_mismatches=(),
            metadata_mismatches=(),
            resurrected_deleted_ids=(),
            duplicate_keys=(),
            retrieval_probe_failures=(),
            cross_client_leaks=(),
            restart_verified=True,
            failure_reasons=(),
            checked_at="2026-12-25T16:30:00+00:00",
        )
        controller.execute_cutover(
            tenant_id=TENANT,
            agent_id=AGENT,
            target_engine="mem0_oss",
            report=report,
            approval=CutoverApproval("mig-rev-rb", TENANT, AGENT, True, "admin-1", "system_admin"),
            actor=ADMIN,
            config_store=cfg_store,
            cutover_at="2026-12-25T16:30:00+00:00",
            require_config_switch=True,
        )

        # Rehearsal sees reviewed origin and zero Card V1 write-backs.
        rb_plan = rehearse_rollback(
            tenant_id=TENANT,
            agent_id=AGENT,
            store=store,
            controller=controller,
            migration_origin="reviewed_chat",
            now="2026-12-25T17:00:00+00:00",
        )
        assert rb_plan.can_rollback is True
        assert rb_plan.migration_origin == "reviewed_chat"
        assert rb_plan.preserve_reviewed_memories is True
        assert rb_plan.new_fact_ids == ()
        assert rb_plan.corrected_ids == ()

        # Without switch_serving_config=True, serving stays on mem0_oss and reviewed memories stay intact.
        res_keep = execute_rollback(
            tenant_id=TENANT,
            agent_id=AGENT,
            store=store,
            controller=controller,
            actor=ADMIN,
            approved=True,
            config_store=cfg_store,
            migration_origin="reviewed_chat",
            now="2026-12-25T17:05:00+00:00",
        )
        assert res_keep.rolled_back is False
        assert res_keep.switched_serving_config is False
        assert cfg_store.get_agent_config_internal(TENANT, AGENT).engine == "mem0_oss"
        assert store.get_record(reviewed_ns, TENANT, AGENT, "mem-1").text == "Reviewed memory: Lives in Pune"
        assert store.get_record(card_ns, TENANT, AGENT, "mem-1") is None

        # With explicit switch_serving_config=True, serving switches back to 'card' while reviewed
        # destination memories remain intact/isolated and Card V1 facts never overwrite them.
        res_switch = execute_rollback(
            tenant_id=TENANT,
            agent_id=AGENT,
            store=store,
            controller=controller,
            actor=ADMIN,
            approved=True,
            config_store=cfg_store,
            migration_origin="reviewed_chat",
            switch_serving_config=True,
            now="2026-12-25T17:10:00+00:00",
        )
        assert res_switch.rolled_back is True
        assert res_switch.switched_serving_config is True
        assert res_switch.active_engine == "card"
        assert cfg_store.get_agent_config_internal(TENANT, AGENT).engine == "card"
        assert store.get_record(reviewed_ns, TENANT, AGENT, "mem-1").text == "Reviewed memory: Lives in Pune"
        assert store.get_record(reviewed_ns, TENANT, AGENT, "card-1") is None
        assert store.get_record(card_ns, TENANT, AGENT, "mem-1") is None
    finally:
        controller.close()
        cfg_store.close()
        store.close()


@pytest.mark.parametrize("fault", ["none", "missing_cutoff", "invalid_cutoff", "missing_source",
                                  "read_failed", "read_failed_after_switch", "dispatch_failed", "rollback_interrupted", "live_race", "missing_reply"])
def test_live_flow_reviewed_migration_forbids_card_v1_and_completes_end_to_end(
    env, monkeypatch, tmp_path: Path, fault: str
):
    _test_price_for_gemini(monkeypatch)
    monkeypatch.setenv(boot.PILOT_ENV, json.dumps([TENANT]))
    monkeypatch.setenv("ANRIL_MIGRATION_SNAPSHOT_KEY", Fernet.generate_key().decode())

    db = _CardV1TrapSupabase()
    monkeypatch.setattr(companion_store, "get_supabase", lambda: db)
    fake_store = FakeCompanionStore([
        _make_companion(TENANT, AGENT, "Synth Agent", memory_engine="card", memory_level=2, model=REPLY_MODEL)
    ])
    fake_store.install(monkeypatch)
    net = JothidarNetwork()
    svc = boot.start(False, http_transports={p: httpx.MockTransport(net.handler) for p in ("openrouter", "google")})
    svc.config_store.put_policy(
        _policy(
            tenant_id=TENANT,
            daily_limit_usd_pico=2 * UNITS_PER_USD,
            allow_specialised_writers=True,
            provider_routes={"google": "direct_google"},
            allow_unverified_models=True,
        ),
        ADMIN,
    )
    for route in ("openrouter", "openrouter_standard"):
        svc.vault.store_credential(
            tenant_id=TENANT,
            owner_type="anril_managed",
            provider="openrouter",
            route_id=route,
            plaintext_key="sk-or-test-only-1234",
            actor=ADMIN,
        )
    svc.vault.store_credential(
        tenant_id=TENANT,
        owner_type="anril_managed",
        provider="google",
        route_id="direct_google",
        plaintext_key="google-direct-test-only-5678",
        actor=ADMIN,
    )

    # Seed post-cutoff chat message into companion_messages (after CUTOFF) and one before CUTOFF.
    db.add(
        "companion_messages",
        id="m-old",
        tenant_id=TENANT,
        companion_id=AGENT,
        end_user_id="user-1",
        role="user",
        content="Before cutoff message",
        created_at="2026-12-25T16:00:00+00:00",
        conversation_id="c-1",
    )
    db.add(
        "companion_messages",
        id="m-new",
        tenant_id=TENANT,
        companion_id=AGENT,
        end_user_id="user-1",
        role="user",
        content="FACT[Joined a chess club in Pune]",
        created_at="2026-12-25T16:35:00+00:00",
        conversation_id="c-1",
    )

    if fault != "missing_reply":
        db.add(
            "companion_messages", id="m-new-reply", tenant_id=TENANT, companion_id=AGENT,
            end_user_id="user-1", role="assistant", content="Noted.",
            created_at="2026-12-25T16:35:01+00:00", conversation_id="c-1",
        )

    ds_path, manifest_path, _ = _write_jsonl_and_manifest(tmp_path, _sample_rows())
    ds = load_reviewed_dataset(
        ds_path, tenant_id=TENANT, agent_id=AGENT, cutoff_at=CUTOFF, manifest_path=manifest_path
    )

    mig_path = Path(svc.data_dir) / "migration_reviewed.sqlite"
    mig_svc = MigrationService(mig_path, source_backend=DefaultCompanionSourceBackend(supabase_factory=lambda: db))
    config_db = str(Path(svc.data_dir) / "config.sqlite3")

    def _runtime_check(tid: str, comp: dict) -> dict:
        eff = release_b_runtime.get_active_effective(tid, comp)
        if eff is None:
            return {"engine": "card", "mode": "legacy"}
        return {"engine": eff.engine, "mode": eff.mode}

    try:
        # 1. Fail-closed: reviewed mode with NO reviewed_dataset/ReviewedSourceBackend must refuse Card V1 immediately!
        bad_runner = LiveMigrationRunner(
            LiveMigrationContext(
                migration=mig_svc,
                config_store=svc.config_store,
                gateway=svc.gateway,
                ledger=svc.ledger,
                engine=svc.engines["mem0_oss"],
                data_dir=Path(svc.data_dir),
                card_v1=CardV1Store(lambda: db),
                pilot=svc.pilot,
                runtime_check=_runtime_check,
                config_db_path=config_db,
                jobs=svc.jobs,
                service=svc.service,
                forgetting=svc.forgetting,
                source_kind="reviewed_chat",
                forbid_card_v1_import=True,
            )
        )
        with pytest.raises(CardV1SourceForbiddenError):
            bad_runner.prepare_reviewed(
                TENANT,
                AGENT,
                fake_store.companions[AGENT],
                legacy_reply_model=REPLY_MODEL,
                writer_model_id=WRITER_MODEL,
                actor=ADMIN,
            )

        # 2. Full reviewed-chat live migration flow (never touches companion_memory_facts!).
        runner = LiveMigrationRunner(
            LiveMigrationContext(
                migration=mig_svc,
                config_store=svc.config_store,
                gateway=svc.gateway,
                ledger=svc.ledger,
                engine=svc.engines["mem0_oss"],
                data_dir=Path(svc.data_dir),
                card_v1=CardV1Store(lambda: db),
                pilot=svc.pilot,
                runtime_check=_runtime_check,
                config_db_path=config_db,
                jobs=svc.jobs,
                service=svc.service,
                forgetting=svc.forgetting,
                source_kind="reviewed_chat",
                forbid_card_v1_import=True,
                reviewed_dataset=ds,
                reviewed_backend=ReviewedSourceBackend(ds, forgetting_store=svc.forgetting),
                cutoff_at=CUTOFF,
                chat_db=db,
            )
        )
        plan = runner.prepare_reviewed(
            TENANT,
            AGENT,
            fake_store.companions[AGENT],
            legacy_reply_model=REPLY_MODEL,
            writer_model_id=WRITER_MODEL,
            actor=ADMIN,
            reviewed_dataset=ds,
            cutoff_at=CUTOFF,
        )
        assert plan["migration_origin"] == "reviewed_chat"
        assert plan["import_embedding_calls"] == 3
        assert plan["excluded_ambiguous_count"] == 1

        probes = [
            RetrievalProbe(
                probe_id="p1",
                client_id="user-1",
                query="Where do I live?",
                expected_record_ids=("mem-1",),
                forbidden_record_ids=("mem-3",),
            ),
            RetrievalProbe(
                probe_id="p2",
                client_id="user-2",
                query="Where do I work as a baker?",
                expected_record_ids=("mem-3",),
                forbidden_record_ids=("mem-1",),
            ),
        ]
        approval = runner.approve(
            plan["migration_id"],
            TENANT,
            AGENT,
            actor=ADMIN,
            fingerprint=plan["fingerprint"],
            probes=probes,
            companion=fake_store.companions[AGENT],
            legacy_reply_model=REPLY_MODEL,
        )
        def run(approval_id):
            return runner.execute(
                plan["migration_id"],
                TENANT,
                AGENT,
                fake_store.companions[AGENT],
                legacy_reply_model=REPLY_MODEL,
                approval_id=approval_id,
                actor=ADMIN,
            )

        if fault in {"missing_cutoff", "invalid_cutoff", "missing_source", "read_failed", "missing_reply"}:
            with monkeypatch.context() as patch:
                if fault in {"missing_cutoff", "invalid_cutoff"}:
                    row = mig_svc._load_migration_row(plan["migration_id"])
                    original_plan = json.loads(row["plan_json"])
                    cutoff = "" if fault == "missing_cutoff" else "2026-12-25T16:28:08"
                    changed_plan = {**original_plan, "cutoff_at": cutoff}
                    with mig_svc._tx() as conn:
                        conn.execute("UPDATE migrations SET plan_json=? WHERE migration_id=?",
                                     (json.dumps(changed_plan), plan["migration_id"]))
                    approval_id = mig_svc.issue_approval(
                        plan["migration_id"], actor=ADMIN,
                        expected_fingerprint=mig_svc.plan_fingerprint(plan["migration_id"]),
                        probes_json=json.dumps([p.__dict__ for p in probes]),
                        import_calls=3, verification_calls=8,
                    )["approval_id"]
                else:
                    approval_id = approval["approval_id"]
                    if fault == "missing_source":
                        patch.setattr(runner.ctx, "chat_db", None)
                    elif fault == "read_failed":
                        read_table = db.table
                        patch.setattr(db, "table", lambda name: _raise_chat_read_error()
                                      if name == "companion_messages" else read_table(name))
                with pytest.raises((MigrationPreflightError, DatasetIntegrityError)):
                    run(approval_id)
                assert runner._approval_row(approval_id)["used_at"] is None
                assert svc.config_store.get_agent_config_internal(TENANT, AGENT).engine == "card"
                assert net.embeds_seen == 0
            return

        if fault in {"read_failed_after_switch", "dispatch_failed", "rollback_interrupted"}:
            db.add(
                "companion_messages", id="m-newer", tenant_id=TENANT, companion_id=AGENT,
                end_user_id="user-1", role="user", content="FACT[Collects board games]",
                created_at="2026-12-25T16:36:00+00:00", conversation_id="c-1",
            )
            db.add(
                "companion_messages", id="m-newer-reply", tenant_id=TENANT, companion_id=AGENT,
                end_user_id="user-1", role="assistant", content="Noted.",
                created_at="2026-12-25T16:36:01+00:00", conversation_id="c-1",
            )
            with monkeypatch.context() as patch:
                if fault == "read_failed_after_switch":
                    read_table = db.table

                    def fail_after_switch(name):
                        cfg = svc.config_store.get_agent_config_internal(TENANT, AGENT)
                        if name == "companion_messages" and cfg.engine == "mem0_oss":
                            _raise_chat_read_error()
                        return read_table(name)

                    patch.setattr(db, "table", fail_after_switch)
                else:
                    record = svc.service.record

                    def fail_second_dispatch(config, owner, exchange):
                        if "board games" in exchange.user_text:
                            return "injected_dispatch_failure"
                        return record(config, owner, exchange)

                    patch.setattr(svc.service, "record", fail_second_dispatch)
                if fault == "rollback_interrupted":
                    flip_back = runner._flip_back

                    def interrupt_after_restoring_config(*args, **kwargs):
                        cfg = svc.config_store.get_agent_config_internal(TENANT, AGENT)
                        if cfg.engine == "mem0_oss":
                            svc.config_store.update_agent_config(
                                TENANT, AGENT, {"engine": "card"}, ADMIN,
                                expected_version=cfg.config_version, allow_engine_switch=True,
                                allow_legacy_rollback=True,
                            )
                            raise RuntimeError("synthetic routing write interruption")
                        return flip_back(*args, **kwargs)

                    patch.setattr(runner, "_flip_back", interrupt_after_restoring_config)
                failed = run(approval["approval_id"])
                assert failed["status"] == "switch_not_proven_rolled_back"
                assert svc.config_store.get_agent_config_internal(TENANT, AGENT).engine == "card"
                assert mig_svc.cutover_controller.get_state(TENANT, AGENT).active_engine == "card"
                assert svc.jobs.pending_count(Owner(TENANT, AGENT, "user-1")) == 0
            approval = runner.approve(
                plan["migration_id"], TENANT, AGENT, actor=ADMIN, fingerprint=plan["fingerprint"],
                probes=probes, companion=fake_store.companions[AGENT], legacy_reply_model=REPLY_MODEL,
            )

        if fault == "live_race":
            record = svc.service.record

            def record_with_live_race(config, owner, exchange):
                assert record(config, owner, dataclasses.replace(exchange, exchange_id="m-new")) == "queued"
                return record(config, owner, exchange)

            monkeypatch.setattr(svc.service, "record", record_with_live_race)

        result = run(approval["approval_id"])
        assert result["status"] == "cut_over"
        assert result["migration_origin"] == "reviewed_chat"
        retry = fault in {"read_failed_after_switch", "dispatch_failed", "rollback_interrupted"}
        assert result["copied"] == (0 if retry else 3)
        assert result["llm_calls"] == 0
        expected_queued = {"none": 1, "live_race": 0}.get(fault, 2)
        assert result["catch_up_after"]["queued_or_processed"] == expected_queued
        assert svc.jobs.pending_count(Owner(TENANT, AGENT, "user-1")) == (2 if retry else 1)
        assert result["catch_up_after"]["skipped_before_cutoff"] == 0  # db query only fetched > cutoff

        # Drain queued post-cutoff exchange on worker.
        for _ in range(10):
            if svc.service.run_once("worker").status == "idle":
                break

        u1_texts = {r.text for r in svc.engines["mem0_oss"].list_records(Owner(TENANT, AGENT, "user-1"))}
        assert {"Lives in Pune", "Allergic to cashews", "Joined a chess club in Pune"} <= u1_texts
        if retry:
            assert "Collects board games" in u1_texts

        # Rollback without switch_serving_config keeps mem0_oss serving and preserves reviewed memories.
        rb_keep = runner.rollback(plan["migration_id"], TENANT, AGENT, actor=ADMIN, approved=True)
        assert rb_keep["rolled_back"] is False
        assert svc.config_store.get_agent_config_internal(TENANT, AGENT).engine == "mem0_oss"
        assert len(svc.engines["mem0_oss"].list_records(Owner(TENANT, AGENT, "user-1"))) >= 3

        # Explicit switch_serving_config=True flips serving back to card while preserving reviewed memories.
        rb_switch = runner.rollback(
            plan["migration_id"],
            TENANT,
            AGENT,
            actor=ADMIN,
            approved=True,
            switch_serving_config=True,
        )
        assert rb_switch["rolled_back"] is True
        assert rb_switch["active_engine"] == "card"
        assert svc.config_store.get_agent_config_internal(TENANT, AGENT).engine == "card"
        assert len(svc.engines["mem0_oss"].list_records(Owner(TENANT, AGENT, "user-1"))) >= 3
    finally:
        mig_svc.close()


def _raise_chat_read_error():
    raise RuntimeError("synthetic chat source read failure")
