"""Live Card V1 -> Mem0 OSS Native direct importer, verifier, cutover, and rollback helper.

Key safety guarantees:
- **Zero LLM calls**: imports go through `Mem0ReleaseBEngine.import_records(...)` (`infer=False`).
- **Protected recovery snapshot**: SHA-256 checksummed JSON encrypted at rest with Fernet
  (`cryptography.fernet`). Fails closed if no key is configured unless plaintext is explicitly
  opted into (never the default).
- **Exact dry-run inventory**: accounts for 100% of source records with exact counts and ID lists
  for total, eligible, excluded, closed, deleted/forgotten/tombstoned, suppressed,
  person_excluded, expired, duplicates, conflicting_facts, and manual_review.
- **Closed & excluded safety**:
  - `status == "closed"` records are preserved in the recovery snapshot and NEVER imported as
    active current facts.
  - Deleted, forgotten, tombstoned, suppressed records, and excluded people, are NEVER imported
    and NEVER resurrected.
- **Resumable checkpoints**: SQLite-backed mapping `source_record_id -> target_mem0_id`, status,
  and error. Interrupted imports resume without duplicating or re-embedding committed records.
- **Concurrent delta catch-up**: reconciles new facts, corrections, deletions, suppressions,
  arriving during migration. Deletions ALWAYS win.
- **Real target verification**: checks `list_records` and `retrieve` directly on the live
  `Mem0ReleaseBEngine` (positive controls, closed/deleted/other-tenant/other-agent negative
  controls, cross-client isolation, and metadata preservation).
- **Atomic cutover & rollback**: cutover runs ONLY after verification passes; rollback restores
  legacy routing and preserves post-cutover writes from the target engine.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .. import release_b_pg
from ..agent_config import Actor, AgentConfigStore, PermissionDeniedError
from ..release_b_pg import PgTarget
from ._pgstore import PgConnection
from ..release_b_engines.contract import Owner, ProviderCalls
from .cutover import (
    AgentRoutingState,
    CutoverApproval,
    CutoverBlockedError,
    CutoverController,
    CutoverResult,
)
from .planner import MemoryRecord, normalize_text, now_iso, parse_iso
from .rollback import RollbackBlockedError, RollbackWindowExpiredError
from .source_reader import SourceSnapshot
from .verifier import RetrievalProbe

SNAPSHOT_SCHEMA_VERSION = 1
SNAPSHOT_KEY_ENV = "ANRIL_MIGRATION_SNAPSHOT_KEY"


class RecoverySnapshotError(RuntimeError):
    """Raised when recovery snapshot encryption, decryption, or checksum verification fails."""


class LiveImportError(RuntimeError):
    """Raised when live migration import encounters a fatal error."""


@dataclass(frozen=True)
class LiveDeltaEvent:
    """Concurrent event arriving during snapshot copy or catch-up.

    Supported `event_type` values:
    - `"upsert"` / `"add"` / `"new_fact"`
    - `"correction"` / `"update"`
    - `"delete"` / `"forget"`
    - `"suppress"`
    """

    event_id: str
    event_type: str
    client_id: str
    source_record_id: str
    record: MemoryRecord | None = None
    reason: str = ""
    occurred_at: str = field(default_factory=now_iso)


@dataclass(frozen=True)
class DryRunPreview:
    """Exact inventory accounting for 100% of records in a `SourceSnapshot`."""

    tenant_id: str
    agent_id: str
    source_engine: str
    checked_at: str
    total_count: int
    eligible_ids: tuple[str, ...]
    excluded_ids: tuple[str, ...]
    closed_ids: tuple[str, ...]
    deleted_ids: tuple[str, ...]
    suppressed_ids: tuple[str, ...]
    excluded_person_ids: tuple[str, ...]
    expired_ids: tuple[str, ...]
    duplicate_ids: tuple[str, ...]
    conflicting_fact_ids: tuple[str, ...]
    manual_review_ids: tuple[str, ...]
    empty_text_ids: tuple[str, ...]
    wrong_scope_ids: tuple[str, ...]
    excluded_reasons: dict[str, str]
    duplicate_groups: tuple[tuple[str, ...], ...]
    conflict_groups: tuple[dict[str, Any], ...]

    @property
    def counts(self) -> dict[str, int]:
        return {
            "total": self.total_count,
            "eligible": len(self.eligible_ids),
            "excluded": len(self.excluded_ids),
            "closed": len(self.closed_ids),
            "deleted": len(self.deleted_ids),
            "suppressed": len(self.suppressed_ids),
            "person_excluded": len(self.excluded_person_ids),
            "expired": len(self.expired_ids),
            "duplicates": len(self.duplicate_ids),
            "conflicting_facts": len(self.conflicting_fact_ids),
            "manual_review": len(self.manual_review_ids),
            "empty_text": len(self.empty_text_ids),
            "wrong_scope": len(self.wrong_scope_ids),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "source_engine": self.source_engine,
            "checked_at": self.checked_at,
            "counts": self.counts,
            "eligible_ids": list(self.eligible_ids),
            "excluded_ids": list(self.excluded_ids),
            "closed_ids": list(self.closed_ids),
            "deleted_ids": list(self.deleted_ids),
            "suppressed_ids": list(self.suppressed_ids),
            "excluded_person_ids": list(self.excluded_person_ids),
            "expired_ids": list(self.expired_ids),
            "duplicate_ids": list(self.duplicate_ids),
            "conflicting_fact_ids": list(self.conflicting_fact_ids),
            "manual_review_ids": list(self.manual_review_ids),
            "empty_text_ids": list(self.empty_text_ids),
            "wrong_scope_ids": list(self.wrong_scope_ids),
            "excluded_reasons": dict(self.excluded_reasons),
            "duplicate_groups": [list(g) for g in self.duplicate_groups],
            "conflict_groups": [dict(g) for g in self.conflict_groups],
        }


@dataclass(frozen=True)
class LiveImportResult:
    migration_id: str
    status: str  # "completed" | "interrupted" | "partial_failure"
    preview: DryRunPreview
    imported_now: tuple[str, ...]
    skipped_already_imported: tuple[str, ...]
    skipped_deleted_or_excluded: tuple[str, ...]
    failed: dict[str, str]
    deltas_applied: tuple[str, ...]
    deletions_enforced: tuple[str, ...]
    embed_calls: int
    llm_calls: int
    snapshot_sha256: str | None = None
    id_map: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "migration_id": self.migration_id,
            "status": self.status,
            "preview_counts": self.preview.counts,
            "imported_now": list(self.imported_now),
            "skipped_already_imported": list(self.skipped_already_imported),
            "skipped_deleted_or_excluded": list(self.skipped_deleted_or_excluded),
            "failed": dict(self.failed),
            "deltas_applied": list(self.deltas_applied),
            "deletions_enforced": list(self.deletions_enforced),
            "embed_calls": self.embed_calls,
            "llm_calls": self.llm_calls,
            "snapshot_sha256": self.snapshot_sha256,
            "id_map_count": len(self.id_map),
        }


@dataclass(frozen=True)
class LiveVerificationReport:
    migration_id: str
    tenant_id: str
    agent_id: str
    passed: bool
    expected_active_count: int
    found_active_count: int
    missing_source_ids: tuple[str, ...]
    meaning_mismatches: tuple[dict[str, Any], ...]
    metadata_mismatches: tuple[dict[str, Any], ...]
    duplicate_source_ids: tuple[str, ...]
    resurrected_deleted_ids: tuple[str, ...]
    active_closed_ids: tuple[str, ...]
    probe_failures: tuple[dict[str, Any], ...]
    cross_tenant_leaks: tuple[dict[str, Any], ...]
    cross_agent_leaks: tuple[dict[str, Any], ...]
    cross_client_leaks: tuple[dict[str, Any], ...]
    failure_reasons: tuple[str, ...]
    checked_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "migration_id": self.migration_id,
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "passed": self.passed,
            "expected_active_count": self.expected_active_count,
            "found_active_count": self.found_active_count,
            "missing_source_ids": list(self.missing_source_ids),
            "meaning_mismatches": [dict(m) for m in self.meaning_mismatches],
            "metadata_mismatches": [dict(m) for m in self.metadata_mismatches],
            "duplicate_source_ids": list(self.duplicate_source_ids),
            "resurrected_deleted_ids": list(self.resurrected_deleted_ids),
            "active_closed_ids": list(self.active_closed_ids),
            "probe_failures": [dict(f) for f in self.probe_failures],
            "cross_tenant_leaks": [dict(x) for x in self.cross_tenant_leaks],
            "cross_agent_leaks": [dict(x) for x in self.cross_agent_leaks],
            "cross_client_leaks": [dict(x) for x in self.cross_client_leaks],
            "failure_reasons": list(self.failure_reasons),
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True)
class LiveRollbackResult:
    migration_id: str
    tenant_id: str
    agent_id: str
    rolled_back: bool
    from_engine: str
    active_engine: str
    fencing_epoch: int
    preserved_post_cutover_writes: tuple[dict[str, Any], ...]
    preserved_post_cutover_deletions: tuple[str, ...]
    routing_state: AgentRoutingState
    rolled_back_at: str


# ---------------------------------------------------------------------------
# Protected recovery snapshot export & load (Fernet + SHA-256)
# ---------------------------------------------------------------------------


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


_HASHED = "sha256:"


def _hashed_text(migration_id: str, source_record_id: str, text_norm: str) -> str:
    raw = f"{migration_id}:{source_record_id}:{text_norm}"
    return _HASHED + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def same_text(row: Mapping[str, Any], text: str) -> bool:
    """Is this the text the journal row was copied with? The journal keeps a hash, never the words."""
    stored = row.get("text_norm")
    if not stored:
        return False
    norm = normalize_text(text)
    if str(stored).startswith(_HASHED):
        return stored == _hashed_text(str(row["migration_id"]), str(row["source_record_id"]), norm)
    return stored == norm           # written by an older release (scrub_plain_text converts these at start-up)


def _error_code(error: str | None) -> str | None:
    """The code before the colon: a provider's own message can quote the fact it refused."""
    return error.split(":", 1)[0].strip()[:80] if error else None


def _resolve_fernet(key: str | bytes | None, env_var: str):
    from cryptography.fernet import Fernet

    raw = key if key is not None else os.getenv(env_var)
    if not raw or (isinstance(raw, str) and not raw.strip()):
        raise RecoverySnapshotError(
            f"Missing snapshot encryption key (pass key=... or set {env_var})."
        )
    key_bytes = raw.strip().encode("utf-8") if isinstance(raw, str) else bytes(raw)
    try:
        return Fernet(key_bytes)
    except Exception as exc:
        # Reject malformed keys instead of silently hashing weak passphrases in production.
        raise RecoverySnapshotError(
            f"Invalid Fernet snapshot key (expected 32-byte urlsafe base64 key): {type(exc).__name__}"
        ) from exc


def generate_snapshot_key() -> bytes:
    """Generate a fresh Fernet encryption key suitable for `ANRIL_MIGRATION_SNAPSHOT_KEY`."""
    from cryptography.fernet import Fernet

    return Fernet.generate_key()


def _atomic_write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def build_recovery_snapshot(
    snapshot: SourceSnapshot,
    *,
    migration_id: str,
    key: str | bytes | None = None,
    env_var: str = SNAPSHOT_KEY_ENV,
    allow_plaintext: bool = False,
    exported_at: str | None = None,
) -> dict[str, Any]:
    """The FULL source snapshot (active, closed, deleted, tombstones) as an envelope with SHA-256 + Fernet:
    (envelope bytes, payload sha256). Nothing is written anywhere."""
    payload = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "migration_id": migration_id,
        "tenant_id": snapshot.tenant_id,
        "agent_id": snapshot.agent_id,
        "source_engine": snapshot.source_engine,
        "exported_at": exported_at or now_iso(),
        "record_count": len(snapshot.records),
        "tombstone_ids": sorted(snapshot.tombstone_ids),
        "suppressed_ids": sorted(snapshot.suppressed_ids),
        "excluded_clients": sorted(snapshot.excluded_clients),
        "source_metadata": dict(snapshot.source_metadata),
        "records": [r.to_dict() for r in snapshot.records],
    }
    return _seal_snapshot(payload, key=key, env_var=env_var, allow_plaintext=allow_plaintext)


def _seal_snapshot(payload: dict[str, Any], *, key: str | bytes | None = None, env_var: str = SNAPSHOT_KEY_ENV,
                   allow_plaintext: bool = False) -> tuple[bytes, str]:
    payload_bytes = _canonical_json_bytes(payload)
    digest = hashlib.sha256(payload_bytes).hexdigest()

    if not allow_plaintext:
        fernet = _resolve_fernet(key, env_var)
        ciphertext = fernet.encrypt(payload_bytes)
        envelope = {
            "format": "anril_recovery_snapshot_v1",
            "encrypted": True,
            "cipher": "fernet",
            "ciphertext_sha256": hashlib.sha256(ciphertext).hexdigest(),
            "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
        }
    else:
        envelope = {
            "format": "anril_recovery_snapshot_v1",
            "encrypted": False,
            "cipher": "none",
            "payload_sha256": digest,
            "payload": payload,
        }

    return _canonical_json_bytes(envelope), digest


def export_recovery_snapshot(
    snapshot: SourceSnapshot,
    path: str | Path,
    *,
    migration_id: str,
    key: str | bytes | None = None,
    env_var: str = SNAPSHOT_KEY_ENV,
    allow_plaintext: bool = False,
    exported_at: str | None = None,
) -> dict[str, Any]:
    """Export the FULL source snapshot to a private file (see build_recovery_snapshot)."""
    out_path = Path(path)
    data, digest = build_recovery_snapshot(snapshot, migration_id=migration_id, key=key, env_var=env_var,
                                           allow_plaintext=allow_plaintext, exported_at=exported_at)
    _atomic_write_private(out_path, data)
    return {
        "path": str(out_path),
        "migration_id": migration_id,
        "record_count": len(snapshot.records),
        "encrypted": not allow_plaintext,
        "payload_sha256": digest,
    }


def load_recovery_snapshot(
    path: str | Path,
    *,
    key: str | bytes | None = None,
    env_var: str = SNAPSHOT_KEY_ENV,
) -> dict[str, Any]:
    """Load, decrypt (when encrypted), and SHA-256 verify a recovery snapshot."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except Exception as exc:
        raise RecoverySnapshotError(f"Failed to read snapshot envelope: {type(exc).__name__}") from exc
    return open_recovery_snapshot(raw, key=key, env_var=env_var)


def open_recovery_snapshot(
    raw: str | bytes,
    *,
    key: str | bytes | None = None,
    env_var: str = SNAPSHOT_KEY_ENV,
) -> dict[str, Any]:
    """Same as load_recovery_snapshot, for an envelope already in memory (the Postgres copy)."""
    from cryptography.fernet import InvalidToken

    try:
        envelope = json.loads(raw if isinstance(raw, str) else bytes(raw).decode("utf-8"))
    except Exception as exc:
        raise RecoverySnapshotError(f"Failed to read snapshot envelope: {type(exc).__name__}") from exc

    if not isinstance(envelope, dict) or envelope.get("format") != "anril_recovery_snapshot_v1":
        raise RecoverySnapshotError("Unrecognized recovery snapshot format.")

    if envelope.get("encrypted"):
        fernet = _resolve_fernet(key, env_var)
        ct_b64 = envelope.get("ciphertext_b64")
        if not isinstance(ct_b64, str) or not ct_b64:
            raise RecoverySnapshotError("Missing ciphertext_b64 in encrypted snapshot.")
        try:
            ct_bytes = base64.b64decode(ct_b64.encode("ascii"))
        except ValueError as exc:
            raise RecoverySnapshotError("Invalid base64 in encrypted snapshot.") from exc
        expected_ct_sha = envelope.get("ciphertext_sha256")
        if isinstance(expected_ct_sha, str) and len(expected_ct_sha) == 64:
            if hashlib.sha256(ct_bytes).hexdigest() != expected_ct_sha:
                raise RecoverySnapshotError("Encrypted snapshot checksum mismatch (tampered ciphertext).")
        try:
            payload_bytes = fernet.decrypt(ct_bytes)
        except (InvalidToken, ValueError) as exc:
            raise RecoverySnapshotError("Snapshot decryption failed (wrong key or tampered file).") from exc
        expected_sha = envelope.get("payload_sha256")
        if isinstance(expected_sha, str) and len(expected_sha) == 64:
            if hashlib.sha256(payload_bytes).hexdigest() != expected_sha:
                raise RecoverySnapshotError("Snapshot checksum mismatch after decryption.")
        payload = json.loads(payload_bytes.decode("utf-8"))
    else:
        expected_sha = envelope.get("payload_sha256")
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            raise RecoverySnapshotError("Missing or invalid payload_sha256 in snapshot envelope.")
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            raise RecoverySnapshotError("Missing payload in unencrypted snapshot.")
        actual_sha = hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()
        if actual_sha != expected_sha:
            raise RecoverySnapshotError("Snapshot checksum mismatch (tampered payload).")

    return payload


# ---------------------------------------------------------------------------
# Dry-run inventory & metadata preservation helpers
# ---------------------------------------------------------------------------


def _is_closed_record(rec: MemoryRecord) -> bool:
    return str((rec.metadata or {}).get("status") or "").strip().lower() == "closed"


def _is_deleted_record(rec: MemoryRecord, tombstone_ids: frozenset[str]) -> bool:
    status = str((rec.metadata or {}).get("status") or "").strip().lower()
    return bool(rec.deleted or status in ("deleted", "forgotten") or rec.record_id in tombstone_ids)


def _is_suppressed_record(rec: MemoryRecord, suppressed_ids: frozenset[str]) -> bool:
    status = str((rec.metadata or {}).get("status") or "").strip().lower()
    return bool(rec.suppressed or status == "suppressed" or rec.record_id in suppressed_ids)


def _sort_key_newest(rec: MemoryRecord) -> tuple[str, str]:
    return (rec.updated_at or rec.observation_at or rec.effective_at or "", rec.record_id)


def build_dry_run_preview(
    snapshot: SourceSnapshot,
    *,
    at_iso: str | None = None,
) -> DryRunPreview:
    """Produce an exact, non-mutating inventory covering 100% of records in `snapshot`."""
    check_iso = at_iso or now_iso()
    tombstones = frozenset(snapshot.tombstone_ids)
    suppressed_set = frozenset(snapshot.suppressed_ids)
    excluded_clients = frozenset(snapshot.excluded_clients)

    closed_ids: list[str] = []
    deleted_ids: list[str] = []
    suppressed_ids: list[str] = []
    excluded_person_ids: list[str] = []
    expired_ids: list[str] = []
    empty_text_ids: list[str] = []
    wrong_scope_ids: list[str] = []
    excluded_reasons: dict[str, str] = {}
    manual_review_set: set[str] = set()

    candidates: list[MemoryRecord] = []

    for rec in sorted(snapshot.records, key=lambda r: r.record_id):
        if rec.tenant_id != snapshot.tenant_id or rec.agent_id != snapshot.agent_id:
            wrong_scope_ids.append(rec.record_id)
            excluded_reasons[rec.record_id] = "wrong_scope"
            continue
        if _is_deleted_record(rec, tombstones):
            deleted_ids.append(rec.record_id)
            excluded_reasons[rec.record_id] = "deleted"
            continue
        if rec.client_id in excluded_clients:
            excluded_person_ids.append(rec.record_id)
            excluded_reasons[rec.record_id] = "person_excluded"
            continue
        if _is_suppressed_record(rec, suppressed_set):
            suppressed_ids.append(rec.record_id)
            excluded_reasons[rec.record_id] = "suppressed"
            continue
        if _is_closed_record(rec):
            closed_ids.append(rec.record_id)
            excluded_reasons[rec.record_id] = "closed"
            continue
        if rec.is_expired(check_iso):
            expired_ids.append(rec.record_id)
            excluded_reasons[rec.record_id] = "expired"
            continue
        if not (rec.text or "").strip():
            empty_text_ids.append(rec.record_id)
            excluded_reasons[rec.record_id] = "empty_text"
            manual_review_set.add(rec.record_id)
            continue
        candidates.append(rec)

    # Deduplicate exact normalized text within the same client_id; keep the newest canonical record.
    by_dup_key: dict[tuple[str, str], list[MemoryRecord]] = {}
    for rec in candidates:
        norm = normalize_text(rec.text)
        by_dup_key.setdefault((rec.client_id, norm), []).append(rec)

    duplicate_ids: list[str] = []
    duplicate_groups: list[tuple[str, ...]] = []
    active_after_dedup: list[MemoryRecord] = []

    for (_cid, _norm), grp in sorted(by_dup_key.items()):
        if len(grp) == 1:
            active_after_dedup.append(grp[0])
            continue
        ordered = sorted(grp, key=_sort_key_newest, reverse=True)
        canonical = ordered[0]
        active_after_dedup.append(canonical)
        duplicate_groups.append(tuple(r.record_id for r in ordered))
        for dup in ordered[1:]:
            duplicate_ids.append(dup.record_id)
            excluded_reasons[dup.record_id] = "duplicate"

    # Detect conflicts among active eligible records (same client + canonical_key or conflict_group).
    conflict_groups: list[dict[str, Any]] = []
    conflicting_set: set[str] = set()
    by_canonical: dict[tuple[str, str], list[MemoryRecord]] = {}
    by_conflict_grp: dict[tuple[str, str], list[MemoryRecord]] = {}
    for rec in active_after_dedup:
        if rec.canonical_key:
            by_canonical.setdefault((rec.client_id, rec.canonical_key), []).append(rec)
        if rec.conflict_group:
            by_conflict_grp.setdefault((rec.client_id, rec.conflict_group), []).append(rec)

    for (cid, key), grp in sorted(by_canonical.items()):
        if len(grp) > 1 and len({normalize_text(r.text) for r in grp}) > 1:
            ids = tuple(sorted(r.record_id for r in grp))
            conflict_groups.append({
                "conflict_key": f"{cid}:{key}",
                "record_ids": list(ids),
                "reason": "conflicting_values_for_canonical_key",
            })
            conflicting_set.update(ids)
            manual_review_set.update(ids)

    for (cid, grp_name), grp in sorted(by_conflict_grp.items()):
        if len(grp) > 1 and len({normalize_text(r.text) for r in grp}) > 1:
            ids = tuple(sorted(r.record_id for r in grp))
            conflict_groups.append({
                "conflict_key": f"{cid}:group:{grp_name}",
                "record_ids": list(ids),
                "reason": "unresolved_conflict_group",
            })
            conflicting_set.update(ids)
            manual_review_set.update(ids)

    # Flag uncertain or explicitly review-marked records (kept eligible so zero silent loss).
    for rec in active_after_dedup:
        if (
            rec.certainty == "unsure"
            or rec.confidence < 0.7
            or bool((rec.metadata or {}).get("manual_review"))
        ):
            manual_review_set.add(rec.record_id)

    eligible_ids = tuple(sorted(r.record_id for r in active_after_dedup))
    excluded_ids = tuple(sorted(excluded_reasons.keys()))

    return DryRunPreview(
        tenant_id=snapshot.tenant_id,
        agent_id=snapshot.agent_id,
        source_engine=snapshot.source_engine,
        checked_at=check_iso,
        total_count=len(snapshot.records),
        eligible_ids=eligible_ids,
        excluded_ids=excluded_ids,
        closed_ids=tuple(sorted(closed_ids)),
        deleted_ids=tuple(sorted(deleted_ids)),
        suppressed_ids=tuple(sorted(suppressed_ids)),
        excluded_person_ids=tuple(sorted(excluded_person_ids)),
        expired_ids=tuple(sorted(expired_ids)),
        duplicate_ids=tuple(sorted(duplicate_ids)),
        conflicting_fact_ids=tuple(sorted(conflicting_set)),
        manual_review_ids=tuple(sorted(manual_review_set)),
        empty_text_ids=tuple(sorted(empty_text_ids)),
        wrong_scope_ids=tuple(sorted(wrong_scope_ids)),
        excluded_reasons=excluded_reasons,
        duplicate_groups=tuple(duplicate_groups),
        conflict_groups=tuple(conflict_groups),
    )


def _format_expiration_date(expires_at: str | None) -> str | None:
    if not expires_at:
        return None
    dt = parse_iso(expires_at)
    return dt.date().isoformat() if dt is not None else None


def build_import_metadata(
    rec: MemoryRecord,
    *,
    source_engine: str,
    is_conflicting: bool = False,
) -> dict[str, Any]:
    """Preserve complete provenance, dates, validity, uncertainty, corrections, and source links."""
    src_meta = dict(rec.metadata or {})
    status = str(src_meta.get("status") or "active").strip().lower()
    is_historical = bool(src_meta.get("historical") or status == "closed")
    correction_of = (
        src_meta.get("correction_of")
        or src_meta.get("supersedes")
        or rec.reworded_from
    )
    valid_from = rec.effective_at or src_meta.get("valid_from")
    valid_until = rec.expires_at or src_meta.get("valid_until") or src_meta.get("valid_to")
    uncertainty: Any = src_meta.get("uncertainty")
    if uncertainty is None and (rec.certainty == "unsure" or rec.confidence < 1.0):
        uncertainty = {"certainty": rec.certainty, "confidence": rec.confidence}

    meta: dict[str, Any] = {
        "source_engine": source_engine,
        "status": status,
        "category": rec.category,
        "canonical_key": rec.canonical_key,
        "observation_at": rec.observation_at,
        "effective_at": rec.effective_at,
        "valid_from": valid_from,
        "valid_until": valid_until,
        "expires_at": rec.expires_at,
        "historical": is_historical,
        "certainty": rec.certainty,
        "confidence": rec.confidence,
        "consent_scope": rec.consent_scope,
        "source_links": list(rec.source_links),
        "history_count": len(rec.history),
        "updated_at_source": rec.updated_at,
    }
    if src_meta.get("external_user_id"):
        meta["external_user_id"] = str(src_meta["external_user_id"])
    if correction_of:
        meta["correction_of"] = str(correction_of)
    if uncertainty is not None:
        meta["uncertainty"] = uncertainty
    if rec.conflict_group:
        meta["conflict_group"] = rec.conflict_group
    if is_conflicting:
        meta["has_conflict"] = True
    if rec.history:
        meta["history"] = [dict(h) for h in rec.history]
    for extra_key in ("section", "slot", "quote", "version", "importance", "asked_at", "superseded_at", "entity", "clashes"):
        if extra_key in src_meta and src_meta[extra_key] is not None:
            meta[extra_key] = src_meta[extra_key]
    return meta


def record_to_import_item(
    rec: MemoryRecord,
    *,
    source_engine: str,
    is_conflicting: bool = False,
) -> dict[str, Any]:
    created_at = rec.observation_at or (rec.metadata or {}).get("created_at") or rec.effective_at
    return {
        "source_record_id": rec.record_id,
        "text": rec.text,
        "created_at": str(created_at) if created_at else None,
        "expiration_date": _format_expiration_date(rec.expires_at),
        "metadata": build_import_metadata(rec, source_engine=source_engine, is_conflicting=is_conflicting),
    }


# ---------------------------------------------------------------------------
# Durable checkpoint store (SQLite)
# ---------------------------------------------------------------------------


class ImportCheckpointStore:
    """Durable SQLite checkpoint mapping `source_record_id -> target_mem0_id` and delta state."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        self._pg: PgConnection | None = None
        if isinstance(path, PgTarget):
            self._pg, self._path = PgConnection(path, "import_checkpoint"), f"postgres:{path.schema}"
            self._conn = self._pg
            return
        self._path = str(path)
        if self._path == ":memory:":
            self._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        else:
            release_b_pg.require_local_allowed("ImportCheckpointStore")
            p = Path(self._path)
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
            try:
                p.chmod(0o600)
            except OSError:
                pass
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode = WAL;
                PRAGMA secure_delete = ON;
                CREATE TABLE IF NOT EXISTS import_records (
                    migration_id TEXT NOT NULL,
                    source_record_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    target_mem0_id TEXT,
                    text_norm TEXT,
                    status TEXT NOT NULL,
                    error TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (migration_id, source_record_id)
                );
                CREATE TABLE IF NOT EXISTS import_deltas (
                    migration_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    source_record_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    applied_at TEXT NOT NULL,
                    PRIMARY KEY (migration_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS import_embed_attempts (
                    migration_id TEXT NOT NULL,
                    attempt_key TEXT NOT NULL,
                    attempts INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (migration_id, attempt_key)
                );
                CREATE TABLE IF NOT EXISTS import_tombstones (
                    migration_id TEXT NOT NULL,
                    source_record_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (migration_id, source_record_id)
                );
                CREATE TABLE IF NOT EXISTS import_revoked_clients (
                    migration_id TEXT NOT NULL,
                    client_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (migration_id, client_id)
                );
                CREATE TABLE IF NOT EXISTS import_rollbacks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    migration_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    @contextmanager
    def _tx(self):
        if self._pg is not None:
            with self._lock, self._pg.tx() as tx:
                yield tx
            return
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def save_snapshot(self, migration_id: str, tenant_id: str, agent_id: str, envelope: bytes, sha256: str,
                      record_count: int) -> None:
        """Postgres only: the encrypted recovery snapshot of a run (replaces the file under migration-snapshots)."""
        if self._pg is None:
            raise RuntimeError("save_snapshot is for the Postgres store; files use snapshot_path")
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO migration_snapshots
                   (migration_id, tenant_id, agent_id, envelope, payload_sha256, record_count, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (migration_id) DO UPDATE SET tenant_id = excluded.tenant_id,
                       agent_id = excluded.agent_id, envelope = excluded.envelope,
                       payload_sha256 = excluded.payload_sha256, record_count = excluded.record_count,
                       created_at = excluded.created_at""",
                (migration_id, tenant_id, agent_id, envelope, sha256, record_count, now_iso()))

    def load_snapshot(self, migration_id: str) -> bytes | None:
        row = self._conn.execute("SELECT envelope FROM migration_snapshots WHERE migration_id = ?",
                                 (migration_id,)).fetchone() if self._pg is not None else None
        return bytes(row["envelope"]) if row else None

    def drop_snapshots(self, tenant_id: str, agent_id: str | None = None, *, before: str | None = None) -> int:
        """Delete a client's (or one character's) recovery snapshots, all of them or those made before a time."""
        if self._pg is None:
            return 0
        where, args = "tenant_id = ?", [tenant_id]
        if agent_id is not None:
            where, args = where + " AND agent_id = ?", [*args, agent_id]
        if before is not None:
            where, args = where + " AND created_at::timestamptz < ?::timestamptz", [*args, before]
        with self._tx() as conn:
            return conn.execute(f"DELETE FROM migration_snapshots WHERE {where}", tuple(args)).rowcount

    def strip_snapshots(self, tenant_id: str, client_id: str, *, agent_id: str | None = None,
                        only: Callable[[str, dict[str, Any]], bool] | None = None) -> int:
        """Take one person's facts (or just those ``only(migration_id, fact)`` names) out of every snapshot of
        this client. All or nothing: a snapshot that cannot be opened raises and nothing is changed."""
        if self._pg is None:
            return 0
        removed = 0
        with self._tx() as conn:
            rows = conn.execute("SELECT migration_id, agent_id, envelope FROM migration_snapshots "
                                "WHERE tenant_id = ? ORDER BY migration_id FOR UPDATE", (tenant_id,)).fetchall()
            for row in rows:
                if agent_id is not None and row["agent_id"] != agent_id:
                    continue
                raw, mid = bytes(row["envelope"]), str(row["migration_id"])
                payload = open_recovery_snapshot(raw)
                gone = [r for r in payload["records"]
                        if str(r["client_id"]) == client_id and (only is None or only(mid, r))]
                named = only is None and client_id in payload.get("excluded_clients", ())
                if not gone and not named:
                    continue
                ids = {r["record_id"] for r in gone}
                payload["records"] = [r for r in payload["records"] if r["record_id"] not in ids]
                payload["record_count"] = len(payload["records"])
                if only is None:
                    payload["excluded_clients"] = [c for c in payload.get("excluded_clients", ()) if c != client_id]
                data, digest = _seal_snapshot(payload, allow_plaintext=not json.loads(raw)["encrypted"])
                conn.execute("UPDATE migration_snapshots SET envelope = ?, payload_sha256 = ?, record_count = ? "
                             "WHERE migration_id = ?", (data, digest, len(payload["records"]), mid))
                removed += len(gone)
        return removed

    def erase_texts(self, migration_ids: Sequence[str], client_id: str | None = None) -> int:
        """Forget what these runs' journal rows said (even hashed), for one person or everyone in them. Each such
        fact is also tombstoned: with no text left to compare, a catch-up would else copy it again as "changed"."""
        done = 0
        now = now_iso()
        with self._tx() as conn:
            for mid in migration_ids:
                who, args = ("", (mid,)) if client_id is None else (" AND client_id = ?", (mid, client_id))
                conn.execute("INSERT INTO import_tombstones (migration_id, source_record_id, client_id, reason, recorded_at) "
                             "SELECT migration_id, source_record_id, client_id, 'erased', ? FROM import_records "
                             f"WHERE migration_id = ?{who} ON CONFLICT DO NOTHING", (now, *args))
                done += conn.execute("UPDATE import_records SET text_norm = NULL, error = NULL "
                                     f"WHERE migration_id = ?{who}", args).rowcount
        return done

    def scrub_plain_text(self) -> int:
        """Rows an older release wrote with the fact's own words: keep only the hash. Returns rows changed."""
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT migration_id, source_record_id, text_norm, error FROM import_records WHERE "
                "(text_norm IS NOT NULL AND substr(text_norm, 1, 7) <> ?) OR replace(error, ':', '') <> error",
                (_HASHED,)).fetchall()
            for r in rows:
                mid, src, text = str(r["migration_id"]), str(r["source_record_id"]), r["text_norm"]
                if text is not None and not text.startswith(_HASHED):
                    text = _hashed_text(mid, src, text)
                conn.execute("UPDATE import_records SET text_norm = ?, error = ? "
                             "WHERE migration_id = ? AND source_record_id = ?", (text, _error_code(r["error"]), mid, src))
            return len(rows)

    def get_record(self, migration_id: str, source_record_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM import_records WHERE migration_id = ? AND source_record_id = ?",
                (migration_id, source_record_id),
            ).fetchone()
            return dict(row) if row else None

    def upsert_record(
        self,
        migration_id: str,
        source_record_id: str,
        client_id: str,
        *,
        target_mem0_id: str | None,
        status: str,
        text_norm: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO import_records
                   (migration_id, source_record_id, client_id, target_mem0_id, text_norm, status, error, attempts, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(migration_id, source_record_id) DO UPDATE SET
                       client_id = excluded.client_id,
                       target_mem0_id = COALESCE(excluded.target_mem0_id, import_records.target_mem0_id),
                       text_norm = COALESCE(excluded.text_norm, import_records.text_norm),
                       status = excluded.status,
                       error = excluded.error,
                       attempts = import_records.attempts + 1,
                       updated_at = excluded.updated_at""",
                (migration_id, source_record_id, client_id, target_mem0_id,
                 None if text_norm is None else _hashed_text(migration_id, source_record_id, text_norm),
                 status, _error_code(error), now_iso()),
            )

    def begin_embed_attempt(self, migration_id: str, attempt_key: str) -> int:
        """Durably count one more paid attempt for this record or event, BEFORE it is sent. A retry after
        a failure or a crash therefore gets a payment key of its own (the ledger rightly refuses to pay
        twice under one key), while a copy that did land is still found by Mem0's import key first."""
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO import_embed_attempts (migration_id, attempt_key, attempts, updated_at)
                   VALUES (?, ?, 1, ?)
                   ON CONFLICT(migration_id, attempt_key) DO UPDATE SET
                       attempts = import_embed_attempts.attempts + 1, updated_at = excluded.updated_at""",
                (migration_id, attempt_key, now_iso()))
            row = conn.execute("SELECT attempts FROM import_embed_attempts WHERE migration_id = ? AND attempt_key = ?",
                               (migration_id, attempt_key)).fetchone()
        return int(row[0])

    def clear_target_id(self, migration_id: str, source_record_id: str, *, status: str) -> None:
        with self._tx() as conn:
            conn.execute(
                """UPDATE import_records
                   SET target_mem0_id = NULL, status = ?, error = NULL, updated_at = ?
                   WHERE migration_id = ? AND source_record_id = ?""",
                (status, now_iso(), migration_id, source_record_id),
            )

    def all_records(self, migration_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM import_records WHERE migration_id = ? ORDER BY source_record_id",
                (migration_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def id_map(self, migration_id: str, *, active_only: bool = True) -> dict[str, str]:
        with self._lock:
            if active_only:
                rows = self._conn.execute(
                    """SELECT source_record_id, target_mem0_id FROM import_records
                       WHERE migration_id = ? AND target_mem0_id IS NOT NULL
                         AND status IN ('imported', 'imported_delta', 'corrected_delta')""",
                    (migration_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT source_record_id, target_mem0_id FROM import_records
                       WHERE migration_id = ? AND target_mem0_id IS NOT NULL""",
                    (migration_id,),
                ).fetchall()
            return {str(r["source_record_id"]): str(r["target_mem0_id"]) for r in rows}

    def has_delta(self, migration_id: str, event_id: str) -> bool:
        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM import_deltas WHERE migration_id = ? AND event_id = ?",
                    (migration_id, event_id),
                ).fetchone()
                is not None
            )

    def mark_delta(self, migration_id: str, event: LiveDeltaEvent) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO import_deltas
                   (migration_id, event_id, event_type, source_record_id, client_id, applied_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (migration_id, event.event_id, event.event_type, event.source_record_id, event.client_id, now_iso()),
            )

    def add_tombstone(self, migration_id: str, source_record_id: str, client_id: str, reason: str) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO import_tombstones
                   (migration_id, source_record_id, client_id, reason, recorded_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (migration_id, source_record_id) DO UPDATE SET client_id = excluded.client_id,
                       reason = excluded.reason, recorded_at = excluded.recorded_at""",
                (migration_id, source_record_id, client_id, reason, now_iso()),
            )

    def removal_counts(self, migration_id: str) -> dict[str, int]:
        """How many times catch-up removed each record's copy (a person excluded and back, more than once)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT source_record_id, COUNT(*) n FROM import_deltas WHERE migration_id = ? AND event_type = 'delete' "
                "GROUP BY source_record_id", (migration_id,)).fetchall()
        return {str(r["source_record_id"]): int(r["n"]) for r in rows}

    def list_tombstones(self, migration_id: str) -> frozenset[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT source_record_id FROM import_tombstones WHERE migration_id = ?",
                (migration_id,),
            ).fetchall()
            return frozenset(str(r["source_record_id"]) for r in rows)

    def add_excluded_client(self, migration_id: str, client_id: str, reason: str) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO import_revoked_clients
                   (migration_id, client_id, reason, recorded_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (migration_id, client_id) DO UPDATE SET reason = excluded.reason,
                       recorded_at = excluded.recorded_at""",
                (migration_id, client_id, reason, now_iso()),
            )

    def list_excluded_clients(self, migration_id: str) -> frozenset[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT client_id FROM import_revoked_clients WHERE migration_id = ?",
                (migration_id,),
            ).fetchall()
            return frozenset(str(r["client_id"]) for r in rows)

    def record_rollback(self, migration_id: str, tenant_id: str, agent_id: str, payload: dict[str, Any]) -> None:
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO import_rollbacks (migration_id, tenant_id, agent_id, report_json, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (migration_id, tenant_id, agent_id, json.dumps(payload), now_iso()),
            )


# ---------------------------------------------------------------------------
# Live Mem0 importer orchestrator
# ---------------------------------------------------------------------------


CallsFactory = Callable[[Owner], ProviderCalls]


class LiveMem0Importer:
    """Direct, resumable, verified importer targeting a live `Mem0ReleaseBEngine`."""

    def __init__(
        self,
        target_engine: Any,
        checkpoint_path: str | Path = ":memory:",
        *,
        cutover_controller: CutoverController | None = None,
        register_owner: Callable[[Owner], None] | None = None,
    ) -> None:
        """register_owner(owner) is called before anything is stored for a person, so that deleting the
        character or client, and retention, reach people who were copied and never chat again."""
        if not callable(getattr(target_engine, "import_records", None)):
            raise LiveImportError("Target engine does not support non-inference import_records().")
        self.target_engine = target_engine
        self.checkpoint = ImportCheckpointStore(checkpoint_path)
        self.cutover_controller = cutover_controller
        self._register_owner = register_owner or (lambda _owner: None)

    def close(self) -> None:
        self.checkpoint.close()

    def _collect_delta_tombstones(
        self,
        migration_id: str,
        delta_events: Sequence[LiveDeltaEvent],
    ) -> tuple[set[str], set[str]]:
        deleted_ids = set(self.checkpoint.list_tombstones(migration_id))
        excluded_clients = set(self.checkpoint.list_excluded_clients(migration_id))
        for ev in delta_events:
            et = ev.event_type.strip().lower()
            if et in ("delete", "forget", "suppress"):
                if ev.source_record_id:
                    deleted_ids.add(ev.source_record_id)
        return deleted_ids, excluded_clients

    def run_import(
        self,
        snapshot: SourceSnapshot,
        *,
        migration_id: str,
        calls_factory: CallsFactory,
        snapshot_path: str | Path | None = None,
        snapshot_key: str | bytes | None = None,
        allow_plaintext_snapshot: bool = False,
        snapshot_in_db: bool = False,
        delta_events: Sequence[LiveDeltaEvent] = (),
        interrupt_after: int | None = None,
        at_iso: str | None = None,
        may_store: Callable[[str], bool] | None = None,
    ) -> LiveImportResult:
        """Export recovery snapshot, import eligible records (`infer=False`), and reconcile deltas.

        may_store(client_id): asked right before each paid embedding; False (forgotten meanwhile)
        skips that person's fact without embedding it."""
        check_iso = at_iso or now_iso()
        snap_sha: str | None = None
        if snapshot_in_db:
            # Postgres: the encrypted envelope is kept in a row, never in a file on the server's disk.
            data, snap_sha = build_recovery_snapshot(
                snapshot, migration_id=migration_id, key=snapshot_key, allow_plaintext=allow_plaintext_snapshot,
                exported_at=check_iso)
            self.checkpoint.save_snapshot(migration_id, snapshot.tenant_id, snapshot.agent_id, data, snap_sha,
                                          len(snapshot.records))
        elif snapshot_path is not None:
            meta = export_recovery_snapshot(
                snapshot,
                snapshot_path,
                migration_id=migration_id,
                key=snapshot_key,
                allow_plaintext=allow_plaintext_snapshot,
                exported_at=check_iso,
            )
            snap_sha = meta["payload_sha256"]

        preview = build_dry_run_preview(snapshot, at_iso=check_iso)
        rec_by_id = {r.record_id: r for r in snapshot.records}
        conflict_set = set(preview.conflicting_fact_ids)

        # Pre-scan deltas: deletions ALWAYS win over imported facts.
        delta_deleted_ids, delta_excluded_clients = self._collect_delta_tombstones(migration_id, delta_events)
        all_deleted = set(preview.deleted_ids) | set(preview.excluded_person_ids) | delta_deleted_ids
        all_excluded_clients = set(snapshot.excluded_clients) | delta_excluded_clients

        imported_now: list[str] = []
        skipped_already: list[str] = []
        skipped_deleted: list[str] = []
        failed: dict[str, str] = {}
        total_embeds = 0
        total_llms = 0
        interrupted = False

        for src_id in preview.eligible_ids:
            rec = rec_by_id[src_id]
            if src_id in all_deleted or rec.client_id in all_excluded_clients:
                skipped_deleted.append(src_id)
                continue
            if may_store is not None and not may_store(rec.client_id):
                skipped_deleted.append(src_id)
                continue

            existing_cp = self.checkpoint.get_record(migration_id, src_id)
            if existing_cp and existing_cp["status"] in ("imported", "imported_delta", "corrected_delta") and existing_cp["target_mem0_id"]:
                skipped_already.append(src_id)
                continue

            if interrupt_after is not None and len(imported_now) >= interrupt_after:
                interrupted = True
                break

            owner = Owner(snapshot.tenant_id, snapshot.agent_id, rec.client_id)
            item = record_to_import_item(
                rec,
                source_engine=snapshot.source_engine,
                is_conflicting=(src_id in conflict_set),
            )
            item["embed_attempt"] = self.checkpoint.begin_embed_attempt(migration_id, f"rec:{src_id}")
            self._register_owner(owner)
            res = self.target_engine.import_records(
                owner,
                [item],
                migration_id=migration_id,
                calls=calls_factory(owner),
            )
            total_embeds += int(res.get("embed_calls", 0))
            total_llms += int(res.get("llm_calls", 0))

            if res.get("failed"):
                err = res["failed"][0]
                code = str(err.get("code") or "import_failed")
                failed[src_id] = f"{code}: {err.get('error', '')}".strip(": ")
                self.checkpoint.upsert_record(
                    migration_id,
                    src_id,
                    rec.client_id,
                    target_mem0_id=None,
                    status="failed",
                    text_norm=normalize_text(rec.text),
                    error=failed[src_id],
                )
                # Stop at the first failure: a provider outage or a held (uncertain) payment is not
                # improved by trying the next fact; the run reports partial and is resumed later.
                break

            if res.get("already_imported"):
                entry = res["already_imported"][0]
                self.checkpoint.upsert_record(
                    migration_id,
                    src_id,
                    rec.client_id,
                    target_mem0_id=str(entry["id"]),
                    status="imported",
                    text_norm=normalize_text(rec.text),
                )
                skipped_already.append(src_id)
                continue

            entry = res["imported"][0]
            self.checkpoint.upsert_record(
                migration_id,
                src_id,
                rec.client_id,
                target_mem0_id=str(entry["id"]),
                status="imported",
                text_norm=normalize_text(rec.text),
            )
            imported_now.append(src_id)

        # Reconcile concurrent deltas even if snapshot copy was clean (skip on simulated crash).
        deltas_applied: list[str] = []
        deletions_enforced: list[str] = []
        if not interrupted and delta_events:
            d_applied, d_deleted, d_embeds, d_llms, d_failed = self.reconcile_deltas(
                tenant_id=snapshot.tenant_id,
                agent_id=snapshot.agent_id,
                source_engine=snapshot.source_engine,
                migration_id=migration_id,
                delta_events=delta_events,
                calls_factory=calls_factory,
            )
            deltas_applied.extend(d_applied)
            deletions_enforced.extend(d_deleted)
            total_embeds += d_embeds
            total_llms += d_llms
            failed.update(d_failed)

        if interrupted:
            status = "interrupted"
        elif failed:
            status = "partial_failure"
        else:
            status = "completed"

        return LiveImportResult(
            migration_id=migration_id,
            status=status,
            preview=preview,
            imported_now=tuple(imported_now),
            skipped_already_imported=tuple(skipped_already),
            skipped_deleted_or_excluded=tuple(skipped_deleted),
            failed=failed,
            deltas_applied=tuple(deltas_applied),
            deletions_enforced=tuple(deletions_enforced),
            embed_calls=total_embeds,
            llm_calls=total_llms,
            snapshot_sha256=snap_sha,
            id_map=self.checkpoint.id_map(migration_id, active_only=True),
        )

    def reconcile_deltas(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        source_engine: str,
        migration_id: str,
        delta_events: Sequence[LiveDeltaEvent],
        calls_factory: CallsFactory,
        may_store: Callable[[str], bool] | None = None,
    ) -> tuple[list[str], list[str], int, int, dict[str, str]]:
        """Apply concurrent delta events. Deletions ALWAYS win. may_store: as in
        run_import (a person who may not be remembered now gets no new fact; the event stays open)."""
        applied: list[str] = []
        deletions_enforced: list[str] = []
        embeds = 0
        llms = 0
        failed: dict[str, str] = {}

        # Phase 1: persist and enforce ALL deletions and suppressions FIRST.
        tombstones, excluded_clients = self._collect_delta_tombstones(migration_id, delta_events)
        for ev in delta_events:
            et = ev.event_type.strip().lower()
            if et not in ("delete", "forget", "suppress"):
                continue
            if self.checkpoint.has_delta(migration_id, ev.event_id):
                continue
            if ev.source_record_id:
                excluded = ev.reason == "excluded_in_source"    # the person may come back: no tombstone
                if not excluded:
                    self.checkpoint.add_tombstone(migration_id, ev.source_record_id, ev.client_id,
                                                  ev.reason or f"{et}_delta")
                cp_row = self.checkpoint.get_record(migration_id, ev.source_record_id)
                if cp_row and cp_row["target_mem0_id"]:
                    owner = Owner(tenant_id, agent_id, cp_row["client_id"] or ev.client_id)
                    self.target_engine.forget_one(owner, cp_row["target_mem0_id"])
                    deletions_enforced.append(ev.source_record_id)
                self.checkpoint.clear_target_id(migration_id, ev.source_record_id,
                                                status="excluded_by_delta" if excluded else f"{et}_by_delta")
            self.checkpoint.mark_delta(migration_id, ev)
            applied.append(ev.event_id)

        # Phase 2: apply new facts and corrections (unless tombstoned or excluded).
        for ev in delta_events:
            et = ev.event_type.strip().lower()
            if et not in ("upsert", "add", "new_fact", "correction", "update"):
                continue
            if self.checkpoint.has_delta(migration_id, ev.event_id):
                continue
            if ev.source_record_id in tombstones or ev.client_id in excluded_clients:
                self.checkpoint.mark_delta(migration_id, ev)
                applied.append(ev.event_id)
                continue
            if ev.record is None or not (ev.record.text or "").strip():
                self.checkpoint.mark_delta(migration_id, ev)
                continue
            if ev.record.tenant_id != tenant_id or ev.record.agent_id != agent_id:
                failed[ev.source_record_id] = "wrong_scope_delta"
                continue
            if ev.record.client_id != ev.client_id:
                failed[ev.source_record_id] = "client_id_mismatch_delta"
                continue
            # B3 fix: enforce deletion, suppression, expiry, and closed guards on delta records.
            if ev.record.deleted or ev.record.suppressed:
                self.checkpoint.add_tombstone(migration_id, ev.source_record_id, ev.client_id, "ineligible_delta_flag")
                cp_existing = self.checkpoint.get_record(migration_id, ev.source_record_id)
                if cp_existing and cp_existing["target_mem0_id"]:
                    self.target_engine.forget_one(Owner(tenant_id, agent_id, cp_existing["client_id"] or ev.client_id), cp_existing["target_mem0_id"])
                    deletions_enforced.append(ev.source_record_id)
                self.checkpoint.clear_target_id(migration_id, ev.source_record_id, status="excluded_by_delta_flag")
                tombstones.add(ev.source_record_id)
                self.checkpoint.mark_delta(migration_id, ev)
                applied.append(ev.event_id)
                continue
            if _is_closed_record(ev.record) or ev.record.is_expired(now_iso()):
                self.checkpoint.mark_delta(migration_id, ev)
                applied.append(ev.event_id)
                continue

            if may_store is not None and not may_store(ev.client_id):
                continue
            owner = Owner(tenant_id, agent_id, ev.client_id)
            cp_row = self.checkpoint.get_record(migration_id, ev.source_record_id)
            new_norm = normalize_text(ev.record.text)

            # Skip exact no-op duplicate.
            if cp_row and cp_row["target_mem0_id"] and same_text(cp_row, ev.record.text):
                self.checkpoint.mark_delta(migration_id, ev)
                applied.append(ev.event_id)
                continue

            old_mem0_id = cp_row["target_mem0_id"] if cp_row else None      # its text differs, or we returned above
            item = record_to_import_item(ev.record, source_engine=source_engine)
            # A unique import_key per event whenever this record was handled before (a correction, or a copy
            # made again after its person was excluded for a while): Mem0's idempotency must not return the
            # old copy, and the payment for the first copy is never reused for this one.
            if cp_row:
                item["import_key"] = f"{migration_id}:{ev.source_record_id}:delta:{ev.event_id}"
            if cp_row and cp_row["target_mem0_id"]:
                item["metadata"]["correction_of"] = ev.source_record_id

            item["embed_attempt"] = self.checkpoint.begin_embed_attempt(migration_id, f"ev:{ev.event_id}")
            # B2 fix: import replacement BEFORE deleting old record so failed corrections never lose data.
            self._register_owner(owner)
            res = self.target_engine.import_records(
                owner,
                [item],
                migration_id=migration_id,
                calls=calls_factory(owner),
            )
            embeds += int(res.get("embed_calls", 0))
            llms += int(res.get("llm_calls", 0))
            if res.get("failed"):
                err = res["failed"][0]
                failed[ev.source_record_id] = f"{err.get('code', 'delta_failed')}: {err.get('error', '')}".strip(": ")
                continue
            entry = (res.get("imported") or res.get("already_imported"))[0]
            new_mem0_id = str(entry["id"])
            if old_mem0_id and old_mem0_id != new_mem0_id:
                self.target_engine.forget_one(owner, old_mem0_id)
            self.checkpoint.upsert_record(
                migration_id,
                ev.source_record_id,
                ev.client_id,
                target_mem0_id=new_mem0_id,
                status="corrected_delta" if et in ("correction", "update") else "imported_delta",
                text_norm=new_norm,
            )
            self.checkpoint.mark_delta(migration_id, ev)
            applied.append(ev.event_id)

        return applied, deletions_enforced, embeds, llms, failed

    def verify_live_target(
        self,
        snapshot: SourceSnapshot,
        *,
        migration_id: str,
        probes: Sequence[RetrievalProbe],
        calls_factory: CallsFactory,
        expected_active_records: Mapping[str, MemoryRecord] | None = None,
        closed_record_ids: Sequence[str] = (),
        deleted_record_ids: Sequence[str] = (),
        other_scope_owners: Sequence[Owner] = (),
        at_iso: str | None = None,
    ) -> LiveVerificationReport:
        """Verify directly against the REAL target `Mem0ReleaseBEngine` read & retrieval paths."""
        check_iso = at_iso or now_iso()
        now_dt = parse_iso(check_iso) or datetime.now(timezone.utc)
        preview = build_dry_run_preview(snapshot, at_iso=check_iso)
        rec_by_id = {r.record_id: r for r in snapshot.records}

        tombstones = set(preview.deleted_ids) | set(preview.excluded_person_ids) | set(deleted_record_ids) | set(
            self.checkpoint.list_tombstones(migration_id)
        )
        closed_set = set(preview.closed_ids) | set(closed_record_ids)

        if expected_active_records is not None:
            expected_map = {
                rid: rec
                for rid, rec in expected_active_records.items()
                if rid not in tombstones and rid not in closed_set
            }
        else:
            expected_map = {
                rid: rec_by_id[rid]
                for rid in preview.eligible_ids
                if rid not in tombstones and rid not in closed_set
            }

        reasons: list[str] = []
        missing_source_ids: list[str] = []
        meaning_mismatches: list[dict[str, Any]] = []
        metadata_mismatches: list[dict[str, Any]] = []
        duplicate_source_ids: list[str] = []
        resurrected_deleted_ids: list[str] = []
        active_closed_ids: list[str] = []
        probe_failures: list[dict[str, Any]] = []
        cross_tenant_leaks: list[dict[str, Any]] = []
        cross_agent_leaks: list[dict[str, Any]] = []
        cross_client_leaks: list[dict[str, Any]] = []

        clients = sorted(
            {r.client_id for r in snapshot.records if r.tenant_id == snapshot.tenant_id and r.agent_id == snapshot.agent_id}
            | {r.client_id for r in expected_map.values()}
            | {p.client_id for p in probes}
        )

        # Read real records from target engine for every client in this agent.
        actual_by_source_id: dict[str, list[dict[str, Any]]] = {}
        active_target_ids_by_client: dict[str, set[str]] = {}
        all_imported_target_ids: set[str] = set()
        found_active_count = 0

        for cid in clients:
            owner = Owner(snapshot.tenant_id, snapshot.agent_id, cid)
            active_views = self.target_engine.list_records(owner)
            active_ids = {v.record_id for v in active_views}
            active_target_ids_by_client[cid] = active_ids
            imported_rows = self.target_engine.list_imported_records(
                owner, migration_id=migration_id, include_expired=True
            )
            for row in imported_rows:
                tid = str(row["id"])
                all_imported_target_ids.add(tid)
                meta = row.get("metadata") or {}
                src_id = str(meta.get("source_record_id") or "")
                if not src_id:
                    continue
                if src_id in tombstones:
                    resurrected_deleted_ids.append(src_id)
                if src_id in closed_set and tid in active_ids:
                    active_closed_ids.append(src_id)
                if tid in active_ids:
                    actual_by_source_id.setdefault(src_id, []).append(row)

        # Check expected active records: presence, uniqueness, meaning, metadata.
        for src_id, exp_rec in sorted(expected_map.items()):
            matches = actual_by_source_id.get(src_id) or []
            if not matches:
                missing_source_ids.append(src_id)
                continue
            if len(matches) > 1:
                duplicate_source_ids.append(src_id)
            row = matches[0]
            found_active_count += 1
            actual_text = str(row.get("memory") or "")
            if normalize_text(exp_rec.text) != normalize_text(actual_text):
                meaning_mismatches.append({
                    "source_record_id": src_id,
                    "expected_text": exp_rec.text,
                    "actual_text": actual_text,
                })
            meta = row.get("metadata") or {}
            diffs: list[str] = []
            if meta.get("migration_id") != migration_id:
                diffs.append("migration_id_mismatch")
            if meta.get("source_record_id") != src_id:
                diffs.append("source_record_id_mismatch")
            exp_created = exp_rec.observation_at or (exp_rec.metadata or {}).get("created_at") or exp_rec.effective_at
            if exp_created and row.get("created_at") != str(exp_created):
                diffs.append(f"created_at:{exp_created}!={row.get('created_at')}")
            if diffs:
                metadata_mismatches.append({"source_record_id": src_id, "diffs": diffs})

        # Map checkpoint source_record_id <-> target_mem0_id for retrieval probe assertions.
        src_to_target = self.checkpoint.id_map(migration_id, active_only=False)
        target_to_src = {t: s for s, t in src_to_target.items()}

        # Positive & negative retrieval probes through REAL target_engine.retrieve().
        if not probes:
            reasons.append("missing_retrieval_probes")
        for probe in probes:
            owner = Owner(snapshot.tenant_id, snapshot.agent_id, probe.client_id)
            retrieved = self.target_engine.retrieve(
                owner, probe.query, calls=calls_factory(owner), now=now_dt, limit=probe.top_k
            )
            hit_target_ids = {item.record_id for item in retrieved.items}
            hit_source_ids = {target_to_src.get(tid, tid) for tid in hit_target_ids} | hit_target_ids

            missing_hits = sorted(set(probe.expected_record_ids) - hit_source_ids)
            forbidden_hits = sorted(set(probe.forbidden_record_ids) & hit_source_ids)
            deleted_hits = sorted(tombstones & hit_source_ids)
            closed_hits = sorted(closed_set & hit_source_ids)
            wrong_client_hits = sorted(
                tid for tid in hit_target_ids if tid not in active_target_ids_by_client.get(probe.client_id, set())
            )
            if missing_hits or forbidden_hits or deleted_hits or closed_hits or wrong_client_hits:
                probe_failures.append({
                    "probe_id": probe.probe_id,
                    "client_id": probe.client_id,
                    "missing_expected_ids": missing_hits,
                    "forbidden_returned_ids": forbidden_hits,
                    "deleted_returned_ids": deleted_hits,
                    "closed_returned_ids": closed_hits,
                    "wrong_client_returned_ids": wrong_client_hits,
                })

        # Cross-client isolation check across clients inside same tenant/agent.
        for cid in clients:
            own_ids = active_target_ids_by_client.get(cid, set())
            for other_cid in clients:
                if other_cid == cid:
                    continue
                other_ids = active_target_ids_by_client.get(other_cid, set())
                overlap = sorted(own_ids & other_ids)
                if overlap:
                    cross_client_leaks.append({
                        "client_id": cid,
                        "other_client_id": other_cid,
                        "overlapping_target_ids": overlap,
                    })

        # Cross-tenant & cross-agent negative controls through REAL target_engine.list_records() / retrieve().
        for other_owner in other_scope_owners:
            other_views = self.target_engine.list_records(other_owner)
            leaked_ids = sorted(all_imported_target_ids & {v.record_id for v in other_views})
            if not leaked_ids and probes:
                probe_q = probes[0].query
                other_ret = self.target_engine.retrieve(
                    other_owner, probe_q, calls=calls_factory(other_owner), now=now_dt, limit=20
                )
                leaked_ids = sorted(all_imported_target_ids & {i.record_id for i in other_ret.items})
            if leaked_ids:
                leak_info = {
                    "tenant_id": other_owner.tenant_id,
                    "agent_id": other_owner.agent_id,
                    "user_id": other_owner.user_id,
                    "leaked_target_ids": leaked_ids,
                }
                if other_owner.tenant_id != snapshot.tenant_id:
                    cross_tenant_leaks.append(leak_info)
                else:
                    cross_agent_leaks.append(leak_info)

        if missing_source_ids:
            reasons.append(f"missing_records:{len(missing_source_ids)}")
        if meaning_mismatches:
            reasons.append(f"meaning_mismatch:{len(meaning_mismatches)}")
        if metadata_mismatches:
            reasons.append(f"metadata_mismatch:{len(metadata_mismatches)}")
        if duplicate_source_ids:
            reasons.append(f"duplicate_records:{len(duplicate_source_ids)}")
        if resurrected_deleted_ids:
            reasons.append(f"resurrected_deleted:{len(resurrected_deleted_ids)}")
        if active_closed_ids:
            reasons.append(f"closed_records_active:{len(active_closed_ids)}")
        if probe_failures:
            reasons.append(f"probe_failed:{len(probe_failures)}")
        if cross_client_leaks:
            reasons.append(f"cross_client_leak:{len(cross_client_leaks)}")
        if cross_tenant_leaks:
            reasons.append(f"cross_tenant_leak:{len(cross_tenant_leaks)}")
        if cross_agent_leaks:
            reasons.append(f"cross_agent_leak:{len(cross_agent_leaks)}")

        return LiveVerificationReport(
            migration_id=migration_id,
            tenant_id=snapshot.tenant_id,
            agent_id=snapshot.agent_id,
            passed=len(reasons) == 0,
            expected_active_count=len(expected_map),
            found_active_count=found_active_count,
            missing_source_ids=tuple(missing_source_ids),
            meaning_mismatches=tuple(meaning_mismatches),
            metadata_mismatches=tuple(metadata_mismatches),
            duplicate_source_ids=tuple(sorted(set(duplicate_source_ids))),
            resurrected_deleted_ids=tuple(sorted(set(resurrected_deleted_ids))),
            active_closed_ids=tuple(sorted(set(active_closed_ids))),
            probe_failures=tuple(probe_failures),
            cross_tenant_leaks=tuple(cross_tenant_leaks),
            cross_agent_leaks=tuple(cross_agent_leaks),
            cross_client_leaks=tuple(cross_client_leaks),
            failure_reasons=tuple(reasons),
            checked_at=check_iso,
        )

    def cutover_after_verify(
        self,
        *,
        verification: LiveVerificationReport,
        actor: Actor,
        target_engine_id: str = "mem0_oss",
        source_namespace: str | None = None,
        approval_notes: str = "",
        rollback_window_hours: int = 168,
        config_store: AgentConfigStore | None = None,
        cutover_at: str | None = None,
        restart_verified: bool = False,
        require_config_switch: bool = True,
    ) -> CutoverResult:
        """Atomically cut over routing ONLY when live target verification passed.

        restart_verified must come from a real check (the copied records read back through a freshly
        opened checkpoint and settings store); it is never assumed. require_config_switch (default on)
        refuses a cutover that would not change the engine the chat actually uses."""
        if self.cutover_controller is None:
            raise CutoverBlockedError("CutoverController is not configured.")
        if not verification.passed:
            raise CutoverBlockedError(
                f"Live target verification failed; cutover blocked: {', '.join(verification.failure_reasons)}"
            )
        if not restart_verified:
            raise CutoverBlockedError("Copied records were not re-read from durable storage; cutover blocked")
        from .verifier import VerificationReport as _CompatReport

        effective_source_ns = source_namespace
        if not effective_source_ns:
            state = self.cutover_controller.get_state(verification.tenant_id, verification.agent_id)
            effective_source_ns = state.active_namespace

        compat = _CompatReport(
            migration_id=verification.migration_id,
            tenant_id=verification.tenant_id,
            agent_id=verification.agent_id,
            source_namespace=effective_source_ns,
            target_namespace=f"live_target_{target_engine_id}",
            passed=True,
            source_count=verification.expected_active_count,
            target_count=verification.found_active_count,
            counts_match=verification.expected_active_count == verification.found_active_count,
            meaning_checks_passed=not verification.meaning_mismatches and not verification.metadata_mismatches,
            missing_record_ids=verification.missing_source_ids,
            extra_record_ids=(),
            meaning_mismatches=verification.meaning_mismatches,
            metadata_mismatches=verification.metadata_mismatches,
            resurrected_deleted_ids=verification.resurrected_deleted_ids,
            duplicate_keys=verification.duplicate_source_ids,
            retrieval_probe_failures=verification.probe_failures,
            cross_client_leaks=verification.cross_client_leaks,
            restart_verified=restart_verified,
            failure_reasons=(),
            checked_at=verification.checked_at,
        )
        approval = CutoverApproval(
            migration_id=verification.migration_id,
            tenant_id=verification.tenant_id,
            agent_id=verification.agent_id,
            approved=True,
            approved_by=actor.user_id,
            actor_role=actor.role,
            approved_at=cutover_at or now_iso(),
            notes=approval_notes,
        )
        return self.cutover_controller.execute_cutover(
            tenant_id=verification.tenant_id,
            agent_id=verification.agent_id,
            target_engine=target_engine_id,
            report=compat,
            approval=approval,
            actor=actor,
            rollback_window_hours=rollback_window_hours,
            config_store=config_store,
            cutover_at=cutover_at,
            require_config_switch=require_config_switch,
        )

    def rollback_preserving_post_cutover_writes(
        self,
        *,
        migration_id: str,
        tenant_id: str,
        agent_id: str,
        client_ids: Sequence[str],
        actor: Actor,
        approved: bool = False,
        post_cutover_deleted_ids: Sequence[str] = (),
        legacy_writer: Callable[[list[dict[str, Any]]], None] | None = None,
        config_store: AgentConfigStore | None = None,
        now: str | None = None,
    ) -> LiveRollbackResult:
        """Restore legacy routing while preserving every post-cutover write from the target engine."""
        if not actor.can_edit_agent(tenant_id):
            raise PermissionDeniedError("Actor is not authorized to roll back this agent")
        if not approved:
            raise RollbackBlockedError("Explicit approved=True is required to roll back.")
        if self.cutover_controller is None:
            raise RollbackBlockedError("CutoverController is not configured.")

        at_iso = now or now_iso()
        state = self.cutover_controller.get_state(tenant_id, agent_id)
        if not state.previous_engine or not state.previous_namespace:
            raise RollbackBlockedError("No previous engine/namespace recorded for rollback.")
        # M3 fix: enforce rollback window expiry just like migration/rollback.py.
        if state.rollback_until:
            until_dt = parse_iso(state.rollback_until)
            now_dt = parse_iso(at_iso)
            if until_dt is not None and now_dt is not None and now_dt > until_dt:
                raise RollbackWindowExpiredError(
                    f"Rollback window expired at {state.rollback_until} (current time {at_iso})."
                )

        imported_target_ids = set(self.checkpoint.id_map(migration_id, active_only=False).values())
        deleted_set = set(post_cutover_deleted_ids) | set(self.checkpoint.list_tombstones(migration_id))

        # Collect every record in the live target engine created AFTER the migration import.
        preserved_writes: list[dict[str, Any]] = []
        for cid in sorted(set(client_ids)):
            owner = Owner(tenant_id, agent_id, cid)
            for view in self.target_engine.list_records(owner):
                if view.record_id in imported_target_ids:
                    continue
                if view.record_id in deleted_set:
                    continue
                preserved_writes.append({
                    "target_record_id": view.record_id,
                    "client_id": cid,
                    "text": view.text,
                    "created_at": view.created_at,
                })

        if legacy_writer is not None and preserved_writes:
            legacy_writer(preserved_writes)

        # Atomically restore legacy routing with a bumped fencing epoch so stale target jobs fail.
        new_epoch = state.fencing_epoch + 1
        # M3 fix: update AgentConfigStore BEFORE committing routing state, compensate on failure,
        # and clear previous_engine/previous_namespace like migration/rollback.py (no ping-pong).
        prev_cfg_engine: str | None = None
        updated_cfg_ver: int | None = None
        if config_store is not None:
            cfg = config_store.get_agent_config_internal(tenant_id, agent_id)
            if cfg is not None:
                prev_cfg_engine = cfg.engine
                updated_cfg = config_store.update_agent_config(
                    tenant_id,
                    agent_id,
                    {"engine": state.previous_engine},
                    actor,
                    expected_version=cfg.config_version,
                    allow_engine_switch=True,
                    allow_legacy_rollback=(state.previous_engine == "card"),
                )
                updated_cfg_ver = updated_cfg.config_version

        rolled_state = AgentRoutingState(
            tenant_id=tenant_id,
            agent_id=agent_id,
            active_engine=state.previous_engine,
            active_namespace=state.previous_namespace,
            fencing_epoch=new_epoch,
            reads_namespace=state.previous_namespace,
            writes_namespace=state.previous_namespace,
            workers_namespace=state.previous_namespace,
            manual_actions_namespace=state.previous_namespace,
            previous_engine=None,
            previous_namespace=None,
            active_migration_id=migration_id,
            cutover_at=state.cutover_at,
            rollback_until=state.rollback_until,
            snapshot_purged_at=state.snapshot_purged_at,
            updated_at=at_iso,
        )
        try:
            self.cutover_controller.save_state_internal(
                rolled_state,
                migration_id=migration_id,
                actor_id=actor.user_id,
                action="live_migration.rolled_back",
                details={
                    "from_engine": state.active_engine,
                    "active_engine": state.previous_engine,
                    "fencing_epoch": new_epoch,
                    "preserved_post_cutover_writes_count": len(preserved_writes),
                    "preserved_post_cutover_deletions_count": len(deleted_set),
                },
            )
        except BaseException:
            if config_store is not None and prev_cfg_engine is not None and updated_cfg_ver is not None:
                config_store.update_agent_config(
                    tenant_id,
                    agent_id,
                    {"engine": prev_cfg_engine},
                    actor,
                    expected_version=updated_cfg_ver,
                    allow_engine_switch=True,
                )
            raise

        payload = {
            "migration_id": migration_id,
            "tenant_id": tenant_id,
            "agent_id": agent_id,
            "from_engine": state.active_engine,
            "active_engine": state.previous_engine,
            "fencing_epoch": new_epoch,
            "preserved_post_cutover_writes": preserved_writes,
            "preserved_post_cutover_deletions": sorted(deleted_set),
            "rolled_back_at": at_iso,
        }
        self.checkpoint.record_rollback(migration_id, tenant_id, agent_id, payload)

        return LiveRollbackResult(
            migration_id=migration_id,
            tenant_id=tenant_id,
            agent_id=agent_id,
            rolled_back=True,
            from_engine=state.active_engine,
            active_engine=state.previous_engine,
            fencing_epoch=new_epoch,
            preserved_post_cutover_writes=tuple(preserved_writes),
            preserved_post_cutover_deletions=tuple(sorted(deleted_set)),
            routing_state=rolled_state,
            rolled_back_at=at_iso,
        )
