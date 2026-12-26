"""Comprehensive offline tests for Card V1 -> Mem0 Native live migration importer.

Uses genuine `Mem0NativeEngine` (embedded Qdrant in `tmp_path` + SQLite `history.db`),
deterministic 768-dim hash embeddings, and a strict zero-LLM guard.
Zero network calls, zero live DB access, zero hardcoded tenant names.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from app.companion.agent_config import Actor, AgentConfig, AgentConfigStore, ClientPolicy
from app.companion.memory_v3.contracts import Scope, ScopeError
from app.companion.memory_v3.shared.registry import EMBEDDING_DIMS
from app.companion.migration import (
    CutoverBlockedError,
    CutoverController,
    InMemorySourceBackend,
    MigrationPlanRequest,
    MigrationService,
    RetrievalProbe,
    SourceSnapshot,
)
from app.companion.migration.live_importer import (
    LiveDeltaEvent,
    LiveMem0Importer,
    RecoverySnapshotError,
    build_dry_run_preview,
    export_recovery_snapshot,
    generate_snapshot_key,
    load_recovery_snapshot,
)
from app.companion.migration.source_reader import card_v1_rows_to_records
from app.companion.release_b_engines.contract import Owner, ProviderCalls, WriterReply
from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine

TENANT_A = "tenant-alpha"
TENANT_B = "tenant-beta"
AGENT_1 = "agent-primary"
AGENT_2 = "agent-secondary"
NOW_ISO = "2026-12-20T12:00:00+00:00"
NOW_DT = datetime.fromisoformat(NOW_ISO)
FUTURE_DATE = "2027-06-15T00:00:00+00:00"
PAST_DATE = "2025-01-10T00:00:00+00:00"

ADMIN = Actor(user_id="admin-1", role="system_admin", tenant_id=None)
OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id=TENANT_A)


# ---------------------------------------------------------------------------
# Deterministic offline 768-dim hash embedder & zero-LLM ProviderCalls
# ---------------------------------------------------------------------------


def _hash_embed(text: str, dims: int = EMBEDDING_DIMS) -> list[float]:
    """Deterministic bag-of-tokens L2-normalized embedding (768 dims).

    Similar phrases share token hashes so real Qdrant cosine search retrieves
    the expected facts offline without any network or paid API call.
    """
    vec = [0.0] * dims
    tokens = [t.strip(".,!?;:\"'()[]{}").lower() for t in (text or "").split()]
    tokens = [t for t in tokens if t] or ["__empty__"]
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        for k in range(4):
            idx = int.from_bytes(digest[k * 4 : k * 4 + 2], "big") % dims
            sign = 1.0 if digest[k * 4 + 2] % 2 == 0 else -1.0
            vec[idx] += sign
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


class _OfflineCalls(ProviderCalls):
    """Records every embed call and strictly FORBIDS any LLM writer call."""

    def __init__(self, log: list[dict[str, Any]]) -> None:
        self._log = log

    def embed(self, text: str, *, kind: str, idempotency_key: str) -> list[float]:
        self._log.append({"text": text, "kind": kind, "idempotency_key": idempotency_key})
        return _hash_embed(text)

    def write(self, *args: Any, **kwargs: Any) -> WriterReply:
        raise AssertionError("Non-inference migration must NEVER call the LLM writer!")


def _calls_factory(log: list[dict[str, Any]]):
    def _factory(_owner: Owner) -> _OfflineCalls:
        return _OfflineCalls(log)
    return _factory


def _policy(tenant_id: str) -> ClientPolicy:
    return ClientPolicy(
        tenant_id=tenant_id,
        policy_version=1,
        allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214",),
        allowed_writer_models=("openai/gpt-6-luna",),
        allowed_engines=("mem0_oss",),
        allowed_presets=("balanced",),
        provider_routes={
            "google": "google_byok",
            "anthropic": "anthropic_byok",
            "embedding": "google_byok",
        },
        daily_limit_usd_pico=10_000_000_000_000,
        monthly_limit_usd_pico=100_000_000_000_000,
        release_b_rollout_enabled=True,
    )


# ---------------------------------------------------------------------------
# Generic synthetic dataset builder (230 active + 3 closed + all edge cases)
# ---------------------------------------------------------------------------


def _build_synthetic_dataset() -> dict[str, Any]:
    """Generic multi-user dataset exercising every migration safety edge case."""
    rows: list[dict[str, Any]] = []
    # 230 unique active records distributed across 5 users (u1 gets 46 > Mem0's old 20-item bug!).
    users = ["user-01", "user-02", "user-03", "user-04", "user-05"]
    for i in range(1, 231):
        uid = users[(i - 1) % len(users)]
        created = f"2026-10-{(i % 28) + 1:02d}T08:00:00+00:00"
        row: dict[str, Any] = {
            "id": f"act-{i:03d}",
            "tenant_id": TENANT_A,
            "companion_id": AGENT_1,
            "end_user_id": uid,
            "section": "profile",
            "slot": f"slot_{i:03d}",
            "text": f"Record {i:03d} for {uid}: prefers workflow topic_{i:03d} in region_{i % 7}",
            "status": "active",
            "created_at": created,
            "updated_at": created,
            "source_message_id": f"msg-{i:03d}",
            "metadata": {"external_user_id": f"ext:{uid}"},
        }
        # Inject realistic edge-case flavors INSIDE the 230 active records:
        if i == 10:
            row["certainty"] = "unsure"
            row["confidence"] = 0.45
            row["text"] = "Record 010 for user-05: might relocate to north campus next quarter"
        elif i == 11:
            row["expires_at"] = FUTURE_DATE
            row["text"] = "Record 011 for user-01: temporary access badge badge_994 valid until summer"
        elif i == 12:
            row["supersedes"] = "closed-001"
            row["history"] = [{"at": "2026-09-01T00:00:00+00:00", "event": "corrected", "prev": "Old phone 1111"}]
            row["text"] = "Record 012 for user-02: updated primary email is user02@example.org"
        elif i == 13:
            # Conflict pair with i == 14 on same user + canonical_key.
            row["end_user_id"] = "user-03"
            row["slot"] = "preferred_timezone"
            row["text"] = "Record 013 for user-03: preferred timezone is UTC+05:30"
        elif i == 14:
            row["end_user_id"] = "user-03"
            row["slot"] = "preferred_timezone"
            row["text"] = "Record 014 for user-03: preferred timezone is UTC+00:00"
        elif i == 15:
            row["text"] = "Record 015 for user-05: favorite project codename is aurora_phoenix_42"
        rows.append(row)

    # 3 closed records (must NOT become active current facts; MUST stay in recovery snapshot).
    closed_ids = ["closed-001", "closed-002", "closed-003"]
    for idx, cid in enumerate(closed_ids, 1):
        rows.append({
            "id": cid,
            "tenant_id": TENANT_A,
            "companion_id": AGENT_1,
            "end_user_id": users[idx - 1],
            "section": "profile",
            "slot": f"closed_slot_{idx}",
            "text": f"Closed historical record {cid}: obsolete secret_closed_token_{idx}",
            "status": "closed",
            "created_at": "2026-08-01T00:00:00+00:00",
            "updated_at": "2026-09-01T00:00:00+00:00",
            "source_message_id": f"msg-{cid}",
        })

    # Duplicate copy of act-001 (exact same normalized text, older timestamp).
    rows.append({
        "id": "dup-001",
        "tenant_id": TENANT_A,
        "companion_id": AGENT_1,
        "end_user_id": "user-01",
        "section": "profile",
        "slot": "slot_001_dup",
        "text": "Record 001 for user-01: prefers workflow topic_001 in region_1!",
        "status": "active",
        "created_at": "2026-09-01T00:00:00+00:00",
        "updated_at": "2026-09-01T00:00:00+00:00",
        "source_message_id": "msg-dup-001",
    })

    # Deleted / forgotten / tombstoned / suppressed / excluded-person / expired records.
    rows.extend([
        {
            "id": "del-001",
            "tenant_id": TENANT_A,
            "companion_id": AGENT_1,
            "end_user_id": "user-01",
            "section": "profile",
            "text": "Deleted fact secret_deleted_alpha",
            "status": "deleted",
            "created_at": "2026-09-05T00:00:00+00:00",
            "updated_at": "2026-09-06T00:00:00+00:00",
        },
        {
            "id": "tomb-001",
            "tenant_id": TENANT_A,
            "companion_id": AGENT_1,
            "end_user_id": "user-02",
            "section": "profile",
            "text": "Tombstoned fact secret_tomb_beta",
            "status": "active",
            "created_at": "2026-09-05T00:00:00+00:00",
            "updated_at": "2026-09-06T00:00:00+00:00",
        },
        {
            "id": "sup-001",
            "tenant_id": TENANT_A,
            "companion_id": AGENT_1,
            "end_user_id": "user-03",
            "section": "profile",
            "text": "Suppressed fact secret_suppressed_gamma",
            "status": "suppressed",
            "created_at": "2026-09-05T00:00:00+00:00",
            "updated_at": "2026-09-06T00:00:00+00:00",
        },
        {
            "id": "rev-user-01",
            "tenant_id": TENANT_A,
            "companion_id": AGENT_1,
            "end_user_id": "user-revoked",
            "section": "profile",
            "text": "Excluded person fact secret_revoked_delta",
            "status": "active",
            "created_at": "2026-09-05T00:00:00+00:00",
            "updated_at": "2026-09-06T00:00:00+00:00",
        },
        {
            "id": "exp-001",
            "tenant_id": TENANT_A,
            "companion_id": AGENT_1,
            "end_user_id": "user-04",
            "section": "profile",
            "text": "Already expired temporary code temp_old_123",
            "status": "active",
            "expires_at": PAST_DATE,
            "created_at": "2025-01-01T00:00:00+00:00",
            "updated_at": "2025-01-01T00:00:00+00:00",
        },
        # Cross-tenant and cross-agent negative control rows (must be filtered out).
        {
            "id": "other-tenant-001",
            "tenant_id": TENANT_B,
            "companion_id": AGENT_1,
            "end_user_id": "user-01",
            "section": "profile",
            "text": "Other tenant secret_tenant_b",
            "status": "active",
            "created_at": "2026-10-01T00:00:00+00:00",
            "updated_at": "2026-10-01T00:00:00+00:00",
        },
        {
            "id": "other-agent-001",
            "tenant_id": TENANT_A,
            "companion_id": AGENT_2,
            "end_user_id": "user-01",
            "section": "profile",
            "text": "Other agent secret_agent_2",
            "status": "active",
            "created_at": "2026-10-01T00:00:00+00:00",
            "updated_at": "2026-10-01T00:00:00+00:00",
        },
    ])

    records, _filtered = card_v1_rows_to_records(
        TENANT_A,
        AGENT_1,
        rows,
        tombstone_ids={"tomb-001"},
        at_iso=NOW_ISO,
    )
    snap = SourceSnapshot(
        tenant_id=TENANT_A,
        agent_id=AGENT_1,
        source_engine="card",
        records=records,
        tombstone_ids=frozenset({"tomb-001", "del-001"}),
        suppressed_ids=frozenset({"sup-001"}),
        excluded_clients=frozenset({"user-revoked"}),
    )
    return {
        "rows": rows,
        "snapshot": snap,
        "closed_ids": closed_ids,
        "deleted_ids": ["del-001", "tomb-001", "rev-user-01"],
    }


def _open_engine(tmp_path: Path, name: str = "mem0") -> Mem0ReleaseBEngine:
    return Mem0ReleaseBEngine.open_local(tmp_path / name)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_dry_run_preview_accounts_for_100_percent_of_records():
    data = _build_synthetic_dataset()
    snap = data["snapshot"]
    preview = build_dry_run_preview(snap, at_iso=NOW_ISO)
    counts = preview.counts

    assert counts["total"] == len(snap.records) == 239  # 230 + 3 closed + 1 dup + 1 del + 1 tomb + 1 sup + 1 rev + 1 exp
    assert counts["eligible"] == 230
    assert counts["closed"] == 3
    assert counts["duplicates"] == 1
    assert counts["deleted"] == 2
    assert counts["suppressed"] == 1
    assert counts["person_excluded"] == 1
    assert counts["expired"] == 1
    assert counts["conflicting_facts"] == 2
    assert set(preview.closed_ids) == {"closed-001", "closed-002", "closed-003"}
    assert set(preview.duplicate_ids) == {"dup-001"}
    assert set(preview.conflicting_fact_ids) == {"act-013", "act-014"}
    assert "act-010" in preview.manual_review_ids  # uncertain fact flagged for review
    assert "act-013" in preview.manual_review_ids
    assert "act-014" in preview.manual_review_ids

    # Exact partition invariant: every source record is either eligible OR excluded, never both.
    all_ids = {r.record_id for r in snap.records}
    assert set(preview.eligible_ids) | set(preview.excluded_ids) == all_ids
    assert set(preview.eligible_ids) & set(preview.excluded_ids) == set()
    assert counts["eligible"] + counts["excluded"] == counts["total"]


def test_protected_recovery_snapshot_round_trip_and_tamper_detection(tmp_path: Path):
    data = _build_synthetic_dataset()
    snap = data["snapshot"]
    enc_path = tmp_path / "recovery.enc.json"
    key = generate_snapshot_key()

    # Missing key fails closed.
    with pytest.raises(RecoverySnapshotError, match="Missing snapshot encryption key"):
        export_recovery_snapshot(snap, enc_path, migration_id="mig-snap", key=None)

    meta = export_recovery_snapshot(snap, enc_path, migration_id="mig-snap", key=key)
    assert meta["encrypted"] is True
    assert meta["record_count"] == len(snap.records)

    # Raw file must NOT contain plaintext record text.
    raw = enc_path.read_text(encoding="utf-8")
    assert "secret_closed_token_1" not in raw
    assert "aurora_phoenix_42" not in raw

    # Round-trip decrypts and preserves closed + deleted + active records.
    loaded = load_recovery_snapshot(enc_path, key=key)
    loaded_ids = {r["record_id"] for r in loaded["records"]}
    assert {"closed-001", "closed-002", "closed-003", "del-001", "tomb-001", "act-015"} <= loaded_ids
    assert "tomb-001" in loaded["tombstone_ids"]
    assert "user-revoked" in loaded["excluded_clients"]

    # Wrong key rejected.
    with pytest.raises(RecoverySnapshotError):
        load_recovery_snapshot(enc_path, key=generate_snapshot_key())

    # Tampered checksum rejected on unencrypted snapshot.
    plain_path = tmp_path / "recovery.plain.json"
    export_recovery_snapshot(snap, plain_path, migration_id="mig-snap", allow_plaintext=True)
    env = json.loads(plain_path.read_text(encoding="utf-8"))
    env["payload"]["records"][0]["text"] = "TAMPERED TEXT"
    plain_path.write_text(json.dumps(env), encoding="utf-8")
    with pytest.raises(RecoverySnapshotError, match="checksum mismatch"):
        load_recovery_snapshot(plain_path)


def test_live_import_230_active_3_closed_idempotency_and_retrieval_verification(tmp_path: Path):
    data = _build_synthetic_dataset()
    snap = data["snapshot"]
    engine = _open_engine(tmp_path)
    controller = CutoverController(tmp_path / "cutover.sqlite")
    controller.register_agent(tenant_id=TENANT_A, agent_id=AGENT_1, engine="card", namespace="card_live")
    importer = LiveMem0Importer(engine, tmp_path / "cp.sqlite", cutover_controller=controller)
    embed_log: list[dict[str, Any]] = []
    key = generate_snapshot_key()
    snap_path = tmp_path / "snap.enc.json"

    try:
        res = importer.run_import(
            snap,
            migration_id="mig-230",
            calls_factory=_calls_factory(embed_log),
            snapshot_path=snap_path,
            snapshot_key=key,
            at_iso=NOW_ISO,
        )
        assert res.status == "completed"
        assert len(res.imported_now) == 230
        assert res.llm_calls == 0
        assert res.embed_calls == 230
        assert len(embed_log) == 230
        assert all(c["kind"] == "document" for c in embed_log)
        assert all(c["idempotency_key"].startswith("mig:mig-230:") for c in embed_log)

        # Confirm zero truncation bug: user-01 has 46 active records (> old 20-item limit).
        u1_views = engine.list_records(Owner(TENANT_A, AGENT_1, "user-01"))
        assert len(u1_views) == 46

        # Verify metadata preservation on uncertain, expiring, corrected, and conflicting facts.
        u5_imported = {
            r["metadata"]["source_record_id"]: r
            for r in engine.list_imported_records(Owner(TENANT_A, AGENT_1, "user-05"), migration_id="mig-230")
        }
        assert u5_imported["act-010"]["metadata"]["uncertainty"] == {"certainty": "unsure", "confidence": 0.45}
        assert u5_imported["act-010"]["created_at"] == "2026-10-11T08:00:00+00:00"
        assert u5_imported["act-010"]["metadata"]["external_user_id"] == "ext:user-05"

        u1_imported = {
            r["metadata"]["source_record_id"]: r
            for r in engine.list_imported_records(Owner(TENANT_A, AGENT_1, "user-01"), migration_id="mig-230")
        }
        assert u1_imported["act-011"]["expiration_date"] == "2027-06-15"

        u2_imported = {
            r["metadata"]["source_record_id"]: r
            for r in engine.list_imported_records(Owner(TENANT_A, AGENT_1, "user-02"), migration_id="mig-230")
        }
        assert u2_imported["act-012"]["metadata"]["correction_of"] == "closed-001"
        assert u2_imported["act-012"]["metadata"]["history_count"] == 1

        u3_imported = {
            r["metadata"]["source_record_id"]: r
            for r in engine.list_imported_records(Owner(TENANT_A, AGENT_1, "user-03"), migration_id="mig-230")
        }
        assert u3_imported["act-013"]["metadata"]["has_conflict"] is True
        assert u3_imported["act-014"]["metadata"]["has_conflict"] is True

        # Verify closed records are NOT present anywhere in active target storage.
        for uid in ("user-01", "user-02", "user-03"):
            views = engine.list_records(Owner(TENANT_A, AGENT_1, uid))
            assert not any("secret_closed_token" in v.text for v in views)

        # Idempotency: second run imports 0, duplicates 0, embeds 0, LLM 0.
        embed_log.clear()
        res2 = importer.run_import(
            snap,
            migration_id="mig-230",
            calls_factory=_calls_factory(embed_log),
            at_iso=NOW_ISO,
        )
        assert res2.status == "completed"
        assert len(res2.imported_now) == 0
        assert len(res2.skipped_already_imported) == 230
        assert res2.embed_calls == 0
        assert res2.llm_calls == 0
        assert len(embed_log) == 0

        # Also test engine-level idempotency directly (even without checkpoint DB!).
        res_direct = engine.import_records(
            Owner(TENANT_A, AGENT_1, "user-05"),
            [{"source_record_id": "act-015", "text": "Record 015 for user-05: favorite project codename is aurora_phoenix_42"}],
            migration_id="mig-230",
            calls=_OfflineCalls(embed_log),
        )
        assert len(res_direct["already_imported"]) == 1
        assert res_direct["embed_calls"] == 0
        assert res_direct["llm_calls"] == 0
        assert len(embed_log) == 0

        # Real retrieval verification: positive + negative + cross-tenant + cross-agent controls.
        probes = [
            RetrievalProbe(
                probe_id="p-aurora",
                client_id="user-05",
                query="aurora_phoenix_42 project codename",
                expected_record_ids=("act-015",),
                forbidden_record_ids=("closed-001", "closed-002", "closed-003", "del-001", "tomb-001", "rev-user-01"),
                top_k=10,
            ),
            RetrievalProbe(
                probe_id="p-badge",
                client_id="user-01",
                query="temporary access badge badge_994",
                expected_record_ids=("act-011",),
                forbidden_record_ids=("closed-001", "del-001"),
                top_k=10,
            ),
        ]
        ver = importer.verify_live_target(
            snap,
            migration_id="mig-230",
            probes=probes,
            calls_factory=_calls_factory(embed_log),
            other_scope_owners=[
                Owner(TENANT_B, AGENT_1, "user-05"),
                Owner(TENANT_A, AGENT_2, "user-05"),
            ],
            at_iso=NOW_ISO,
        )
        assert ver.passed is True, f"Verification failed: {ver.failure_reasons}"
        assert ver.expected_active_count == 230
        assert ver.found_active_count == 230
        assert ver.active_closed_ids == ()
        assert ver.resurrected_deleted_ids == ()
        assert ver.cross_tenant_leaks == ()
        assert ver.cross_agent_leaks == ()
        assert ver.cross_client_leaks == ()
    finally:
        importer.close()
        controller.close()
        engine.close()


def test_interrupted_migration_resumption_from_record_120(tmp_path: Path):
    data = _build_synthetic_dataset()
    snap = data["snapshot"]
    engine = _open_engine(tmp_path)
    cp_path = tmp_path / "cp_resume.sqlite"
    embed_log: list[dict[str, Any]] = []

    try:
        imp1 = LiveMem0Importer(engine, cp_path)
        part1 = imp1.run_import(
            snap,
            migration_id="mig-resume",
            calls_factory=_calls_factory(embed_log),
            interrupt_after=120,
            at_iso=NOW_ISO,
        )
        assert part1.status == "interrupted"
        assert len(part1.imported_now) == 120
        assert part1.embed_calls == 120
        assert part1.llm_calls == 0
        imp1.close()

        # Re-open fresh importer against same persisted checkpoint and resume.
        imp2 = LiveMem0Importer(engine, cp_path)
        part2 = imp2.run_import(
            snap,
            migration_id="mig-resume",
            calls_factory=_calls_factory(embed_log),
            at_iso=NOW_ISO,
        )
        assert part2.status == "completed"
        assert len(part2.skipped_already_imported) == 120
        assert len(part2.imported_now) == 110
        assert part2.embed_calls == 110
        assert part2.llm_calls == 0
        assert len(embed_log) == 230  # exact total: zero duplicate embeds!
        assert len(imp2.checkpoint.id_map("mig-resume")) == 230
        imp2.close()
    finally:
        engine.close()


def test_concurrent_deltas_deletion_wins_and_new_fact_preserved(tmp_path: Path):
    data = _build_synthetic_dataset()
    snap = data["snapshot"]
    engine = _open_engine(tmp_path)
    importer = LiveMem0Importer(engine, tmp_path / "cp_delta.sqlite")
    embed_log: list[dict[str, Any]] = []

    try:
        # First import baseline 230 records.
        base = importer.run_import(
            snap, migration_id="mig-delta", calls_factory=_calls_factory(embed_log), at_iso=NOW_ISO
        )
        assert base.status == "completed"

        # Now concurrent events arrive:
        # 1. Deletion of act-015 (MUST win over already-imported fact!)
        # 2. New concurrent chat fact new-900 for user-05 (MUST be preserved!)
        # 3. Correction of act-012 for user-02 (old text replaced!)
        new_recs, _ = card_v1_rows_to_records(
            TENANT_A,
            AGENT_1,
            [
                {
                    "id": "new-900",
                    "tenant_id": TENANT_A,
                    "companion_id": AGENT_1,
                    "end_user_id": "user-05",
                    "section": "profile",
                    "text": "Concurrent chat fact new-900: prefers evening checkins cobalt_harbor_88",
                    "status": "active",
                    "created_at": "2026-12-20T12:05:00+00:00",
                    "updated_at": "2026-12-20T12:05:00+00:00",
                },
                {
                    "id": "act-012",
                    "tenant_id": TENANT_A,
                    "companion_id": AGENT_1,
                    "end_user_id": "user-02",
                    "section": "profile",
                    "text": "Record 012 corrected: updated primary email is revised_u2@example.org",
                    "status": "active",
                    "created_at": "2026-10-13T08:00:00+00:00",
                    "updated_at": "2026-12-20T12:06:00+00:00",
                },
            ],
            at_iso=NOW_ISO,
        )
        rec_map = {r.record_id: r for r in new_recs}
        deltas = [
            LiveDeltaEvent("ev-del-15", "delete", "user-05", "act-015", reason="user_requested_delete"),
            LiveDeltaEvent("ev-new-900", "new_fact", "user-05", "new-900", record=rec_map["new-900"]),
            LiveDeltaEvent("ev-corr-12", "correction", "user-02", "act-012", record=rec_map["act-012"]),
        ]
        # Re-run import with concurrent deltas (including an out-of-order re-upsert of act-015).
        deltas.append(
            LiveDeltaEvent(
                "ev-stale-15",
                "upsert",
                "user-05",
                "act-015",
                record=next(r for r in snap.records if r.record_id == "act-015"),
            )
        )
        applied, enforced, _emb, llms, failed = importer.reconcile_deltas(
            tenant_id=TENANT_A,
            agent_id=AGENT_1,
            source_engine="card",
            migration_id="mig-delta",
            delta_events=deltas,
            calls_factory=_calls_factory(embed_log),
        )
        assert not failed
        assert llms == 0
        assert "act-015" in enforced
        assert "ev-new-900" in applied

        # act-015 MUST be absent (deletion wins even with stale upsert in same batch!).
        u5_views = engine.list_records(Owner(TENANT_A, AGENT_1, "user-05"))
        assert not any("aurora_phoenix_42" in v.text for v in u5_views)
        # new-900 MUST be present.
        assert any("cobalt_harbor_88" in v.text for v in u5_views)

        # act-012 correction replaced old email text.
        u2_views = engine.list_records(Owner(TENANT_A, AGENT_1, "user-02"))
        assert any("revised_u2@example.org" in v.text for v in u2_views)
        assert not any("user02@example.org" in v.text for v in u2_views)

    finally:
        importer.close()
        engine.close()


def test_cutover_blocked_on_verification_failure_and_rollback_preserves_post_cutover_writes(tmp_path: Path):
    rows = [
        {
            "id": "r1",
            "tenant_id": TENANT_A,
            "companion_id": AGENT_1,
            "end_user_id": "user-01",
            "section": "profile",
            "text": "Likes morning tea masala_chai_77",
            "status": "active",
            "created_at": "2026-10-01T00:00:00+00:00",
            "updated_at": "2026-10-01T00:00:00+00:00",
        }
    ]
    recs, _ = card_v1_rows_to_records(TENANT_A, AGENT_1, rows, at_iso=NOW_ISO)
    snap = SourceSnapshot(tenant_id=TENANT_A, agent_id=AGENT_1, source_engine="card", records=recs)

    engine = _open_engine(tmp_path)
    controller = CutoverController(tmp_path / "cut.sqlite")
    controller.register_agent(tenant_id=TENANT_A, agent_id=AGENT_1, engine="card", namespace="card_live")
    cfg_store = AgentConfigStore(tmp_path / "cfg.sqlite")
    cfg_store.put_policy(_policy(TENANT_A), ADMIN)
    # Destination settings staged while chat still serves Card V1; the cutover flips them to mem0_oss.
    staged = cfg_store.stage_migration_destination(
        TENANT_A, AGENT_1, ADMIN, writer_model_id="openai/gpt-6-luna",
        reply_model_id="deepseek/deepseek-v4.1-flash-1214",
        memory_enabled=True, target_engine="mem0_oss", language=None)
    assert staged.engine == "card"
    importer = LiveMem0Importer(engine, tmp_path / "cp_rb.sqlite", cutover_controller=controller)
    embed_log: list[dict[str, Any]] = []

    try:
        # 1. Failing verification MUST block cutover and leave routing on `card`.
        bad_ver = importer.verify_live_target(
            snap,
            migration_id="mig-rb",
            probes=[RetrievalProbe("p1", "user-01", "masala_chai_77", ("r1",))],
            calls_factory=_calls_factory(embed_log),
            at_iso=NOW_ISO,
        )
        assert bad_ver.passed is False
        with pytest.raises(CutoverBlockedError):
            importer.cutover_after_verify(verification=bad_ver, actor=ADMIN, target_engine_id="mem0_oss")
        assert controller.get_state(TENANT_A, AGENT_1).active_engine == "card"

        # 2. Import, verify, cut over atomically.
        imp = importer.run_import(
            snap, migration_id="mig-rb", calls_factory=_calls_factory(embed_log), at_iso=NOW_ISO
        )
        assert imp.status == "completed"
        good_ver = importer.verify_live_target(
            snap,
            migration_id="mig-rb",
            probes=[RetrievalProbe("p1", "user-01", "masala_chai_77", ("r1",))],
            calls_factory=_calls_factory(embed_log),
            at_iso=NOW_ISO,
        )
        assert good_ver.passed is True
        # Without a real re-read from durable storage (the live runner does it) there is no cutover.
        with pytest.raises(CutoverBlockedError, match="re-read"):
            importer.cutover_after_verify(verification=good_ver, actor=ADMIN, target_engine_id="mem0_oss",
                                          cutover_at=NOW_ISO, config_store=cfg_store)
        assert controller.get_state(TENANT_A, AGENT_1).active_engine == "card"
        reread = importer.checkpoint.id_map("mig-rb")
        assert reread and set(reread) == {"r1"}
        assert {v.record_id for v in engine.list_records(Owner(TENANT_A, AGENT_1, "user-01"))} >= set(reread.values())
        cut = importer.cutover_after_verify(
            verification=good_ver,
            actor=ADMIN,
            target_engine_id="mem0_oss",
            cutover_at=NOW_ISO,
            config_store=cfg_store,
            restart_verified=True,
        )
        assert cut.active_engine == "mem0_oss"
        assert controller.get_state(TENANT_A, AGENT_1).active_engine == "mem0_oss"
        assert cfg_store.get_agent_config_internal(TENANT_A, AGENT_1).engine == "mem0_oss"   # chat switched

        # 3. Simulate a post-cutover write landing directly in Mem0 Native.
        post_res = engine.import_records(
            Owner(TENANT_A, AGENT_1, "user-01"),
            [{"source_record_id": "post-cutover-1", "text": "Post cutover memory cedar_lantern_99"}],
            migration_id="post-cutover-live",
            calls=_OfflineCalls(embed_log),
        )
        assert len(post_res["imported"]) == 1

        # 4. Rollback restores `card` routing AND preserves the post-cutover write!
        captured: list[dict[str, Any]] = []
        rb = importer.rollback_preserving_post_cutover_writes(
            migration_id="mig-rb",
            tenant_id=TENANT_A,
            agent_id=AGENT_1,
            client_ids=["user-01"],
            actor=ADMIN,
            approved=True,
            legacy_writer=lambda writes: captured.extend(writes),
            config_store=cfg_store,
            now=(NOW_DT + timedelta(minutes=10)).isoformat(),
        )
        assert rb.rolled_back is True
        assert rb.active_engine == "card"
        assert rb.fencing_epoch > cut.fencing_epoch
        assert controller.get_state(TENANT_A, AGENT_1).active_engine == "card"
        assert len(rb.preserved_post_cutover_writes) == 1
        assert "cedar_lantern_99" in rb.preserved_post_cutover_writes[0]["text"]
        assert len(captured) == 1
        # Verify AgentConfigStore rolled back cleanly with allow_legacy_rollback=True.
        assert cfg_store.get_agent_config_internal(TENANT_A, AGENT_1).engine == "card"
    finally:
        importer.close()
        controller.close()
        engine.close()


def test_mem0_native_import_fact_zero_llm_no_messages_leak_and_scope_isolation(tmp_path: Path):
    engine = _open_engine(tmp_path, "mem0_direct")
    embed_log: list[dict[str, Any]] = []
    try:
        native = engine._runtime.engine
        scope_a = Scope(tenant_id=TENANT_A, user_id="u1", profile_id="u1", agent_id=AGENT_1, namespace="ns1")
        scope_b = Scope(tenant_id=TENANT_B, user_id="u1", profile_id="u1", agent_id=AGENT_1, namespace="ns1")

        # Direct call must bind _OPERATION through Mem0ReleaseBEngine.import_records.
        res = engine.import_records(
            Owner(TENANT_A, AGENT_1, "u1"),
            [{"source_record_id": "s1", "text": "Direct fact silver_river_31", "created_at": "2026-05-01T10:00:00+00:00"}],
            migration_id="mig-direct",
            calls=_OfflineCalls(embed_log),
        )
        assert res["llm_calls"] == 0
        assert res["embed_calls"] == 1
        mid = res["imported"][0]["id"]

        # Verify SQLite `messages` table holds zero rows for imported fact.
        conn = sqlite3.connect(str(native.history_db_path))
        try:
            tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'").fetchone()
            msg_count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] if tbl else 0
            assert msg_count == 0
        finally:
            conn.close()

        # Cross-tenant read must fail closed with ScopeError!
        with pytest.raises(ScopeError):
            native.get(scope_b, mid)
        assert native.get_all(scope_b) == []
        assert engine.list_records(Owner(TENANT_B, AGENT_1, "u1")) == []
        with pytest.raises(ScopeError):
            native.get(scope_a, mid)  # different namespace than engine's release_b_mem0
    finally:
        engine.close()


def test_release_b_config_capability_check_and_execute_route(tmp_path: Path, monkeypatch):
    from app.companion import release_b_bootstrap
    from app.routes import release_b_config
    from tests.test_release_b_routes import _make_app

    # Capability check returns False for non-capable / missing services.
    assert release_b_config.live_engine_import_available(None) is False
    assert release_b_config.live_engine_import_available(object()) is False

    # Build a real Mem0ReleaseBEngine and seed a MigrationService.
    engine = _open_engine(tmp_path, "mem0_route")
    backend = InMemorySourceBackend()
    backend.seed_card_v1([{
        "id": "r-route-1",
        "tenant_id": TENANT_A,
        "companion_id": AGENT_1,
        "end_user_id": "c1",
        "section": "profile",
        "text": "Route test memory pine_forest_55",
        "status": "active",
        "created_at": "2026-11-01T00:00:00+00:00",
        "updated_at": "2026-11-01T00:00:00+00:00",
        "source_message_id": "m1",
    }])
    mig_svc = MigrationService(tmp_path / "mig_route.sqlite", source_backend=backend)
    mig_svc.preview(
        MigrationPlanRequest(
            migration_id="mig-route-1",
            tenant_id=TENANT_A,
            agent_id=AGENT_1,
            source_engine="card",
            target_engine="mem0_oss",
            policy=_policy(TENANT_A),
            embedding_route="google_byok",
            now_iso=NOW_ISO,
        ),
        actor=OWNER_A,
    )

    embed_log: list[dict[str, Any]] = []

    class _FakeSvc:
        engines = {"mem0_oss": engine}
        gateway = None
        config_store = None
        ledger = None

    assert release_b_config.live_engine_import_available(_FakeSvc(), "mem0_oss") is True
    assert release_b_config.live_engine_import_available(_FakeSvc(), "other_engine") is False

    monkeypatch.setattr(release_b_bootstrap, "services", lambda: _FakeSvc())

    # Regression for the independent review's reproduction: with no gateway, no settings store and the
    # payment code patched out, this route used to answer "cut_over" (config missing, charges miscounted).
    # Now a run needs the real running services; this half-wired setup is refused, nothing is copied and
    # nothing is paid. The real end-to-end run is test_release_b_jothidar_migration_e2e.
    admin, _ = _make_app(is_admin=True)
    release_b_config.set_migration_service_for_tests(mig_svc)
    try:
        base = f"/api/v1/operator/clients/{TENANT_A}/agents/{AGENT_1}/migrations/mig-route-1"
        fp = admin.get(f"{base}/fingerprint").json()["fingerprint"]
        probes = [{"probe_id": "p1", "client_id": "c1", "query": "pine_forest_55",
                   "expected_record_ids": ["r-route-1"]}]
        ap = admin.post(f"{base}/approval", json={"fingerprint": fp, "probes": probes})
        assert ap.status_code == 503 and ap.json()["detail"]["code"] == "release_b_not_fully_running", ap.text
        run = admin.post(f"{base}/execute", json={"approval_id": "mapr_12345678"})
        assert run.status_code == 503, run.text
        assert "cut_over" not in run.text
        assert engine.list_records(Owner(TENANT_A, AGENT_1, "c1")) == []      # nothing copied (or paid for)
        assert mig_svc.get_report(TENANT_A, AGENT_1, actor=ADMIN)["status"] != "cut_over"
    finally:
        release_b_config.set_migration_service_for_tests(None)
        mig_svc.close()
        engine.close()
