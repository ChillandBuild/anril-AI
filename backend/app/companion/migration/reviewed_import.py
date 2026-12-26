"""Reviewed historical memory import & incremental post-cutoff chat catch-up (Release B).

Replaces direct Card V1 (`companion_memory_facts`) copying for reviewed-chat migrations:
1. Validates independently reviewed historical memory datasets (JSON/JSONL), verifies
   SHA-256 manifest checksums, enforces strict `(tenant_id, agent_id)` scoping, skips
   `"excluded_ambiguous"` rows, and hard-refuses any Card V1 source (`CardV1SourceForbiddenError`).
2. Idempotently imports `"accepted"` reviewed memories via `engine.import_records(..., infer=False)`
   with deterministic `import_key = f"reviewed:{migration_id}:{end_user_id}:{memory_id}"`,
   zero LLM calls, original `said_at` (`anril_said_at`), `slot` (`anril_slot`), and
   `source_exchange_id` provenance, while honoring `ForgettingStore` erasure markers and
   durable `(migration_id, end_user_id, memory_id)` checkpoint receipts.
3. Incrementally catches up chat messages strictly AFTER `cutoff_at`, ordered by
   `(observed_at, stable_exchange_id)`, scrubbed via Phase 2C `memory_privacy`, deduplicated
   across restarts, and guarded against forgetting markers & out-of-order overwrites.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Mapping, Sequence
from zoneinfo import ZoneInfo

from .. import memory_privacy
from ..memory_v3.memory_rules import SAID_AT_KEY, SLOT_KEY
from ..release_b_engines.contract import Exchange, Owner, ProviderCalls, WriterSelection
from ..release_b_engines.jobs import RESOLVED_FOR_REPLAY, JobQueue
from ..release_b_pg import PgTarget
from .live_importer import ImportCheckpointStore, LiveDeltaEvent
from .planner import normalize_text, now_iso, parse_iso

logger = logging.getLogger(__name__)

REVIEWED_SOURCE_KIND = "reviewed_chat"
VALID_REVIEW_STATUSES: tuple[str, ...] = ("accepted", "excluded_ambiguous")
CARD_V1_FORBIDDEN_SOURCES = frozenset({"card", "card_v1", "companion_memory_facts"})
CARD_V1_FORBIDDEN_ENGINES = frozenset({"card", "card_v1"})
_DEFAULT_TIMEZONE = "UTC"


class CardV1SourceForbiddenError(PermissionError):
    """Raised immediately whenever Card V1 facts/sources are supplied to a reviewed migration."""


class DatasetIntegrityError(ValueError):
    """Raised when a reviewed dataset fails schema, checksum, cutoff, or uniqueness checks."""


class CrossTenantDatasetError(PermissionError, DatasetIntegrityError):
    """Raised when a dataset or catch-up message crosses tenant or agent boundaries."""


@dataclass(frozen=True)
class ReviewedMemoryRow:
    """Single validated row from an independently reviewed chat-derived memory dataset."""

    tenant_id: str
    agent_id: str
    end_user_id: str
    memory_id: str
    text: str
    said_at: str
    source_exchange_id: str
    status: Literal["accepted", "excluded_ambiguous"]
    slot: str | None = None
    source_quote_hash: str | None = None
    reviewed_by: str | None = None
    category: str = "semantic"
    expires_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReviewedDataset:
    """Validated, integrity-checked reviewed memory dataset for one `(tenant_id, agent_id)`."""

    tenant_id: str
    agent_id: str
    cutoff_at: str
    sha256: str
    accepted: tuple[ReviewedMemoryRow, ...]
    excluded_ambiguous: tuple[ReviewedMemoryRow, ...]
    total_rows: int
    manifest: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ImportReceipt:
    """Durable per-row receipt for an imported or skipped reviewed memory."""

    migration_id: str
    end_user_id: str
    memory_id: str
    target_mem0_id: str | None
    status: str
    import_key: str


@dataclass(frozen=True)
class ReviewedImportResult:
    """Summary of an idempotent reviewed historical import run."""

    migration_id: str
    tenant_id: str
    agent_id: str
    status: Literal["completed", "partial_failure", "interrupted"]
    imported_now: tuple[str, ...]
    skipped_already_imported: tuple[str, ...]
    skipped_excluded_ambiguous: tuple[str, ...]
    skipped_forgotten: tuple[str, ...]
    failed: dict[str, str]
    receipts: tuple[ImportReceipt, ...]
    embed_calls: int
    llm_calls: int


@dataclass(frozen=True)
class PlannedCatchUpExchange:
    """One scrubbed, ordered, deduplicated post-cutoff exchange ready for memory writing."""

    owner: Owner
    exchange: Exchange
    message_id: str
    slot: str | None = None
    redacted_kinds: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatchUpPlan:
    """Non-mutating plan produced by `CatchUpPlanner.plan()`."""

    tenant_id: str
    agent_id: str
    cutoff_at: str
    messages_scanned: int
    skipped_before_cutoff: int
    deduplicated: int
    skipped_deleted: int
    planned: tuple[PlannedCatchUpExchange, ...]
    last_cursor: dict[str, str] | None
    errors: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True)
class CatchUpResult:
    """Explicit outcome & counters from `run_incremental_catchup()`."""

    tenant_id: str
    agent_id: str
    cutoff_at: str
    messages_scanned: int
    skipped_before_cutoff: int
    deduplicated: int
    skipped_deleted: int
    queued_or_processed: int
    last_cursor: dict[str, str] | None
    errors: tuple[dict[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "cutoff_at": self.cutoff_at,
            "messages_scanned": self.messages_scanned,
            "skipped_before_cutoff": self.skipped_before_cutoff,
            "deduplicated": self.deduplicated,
            "skipped_deleted": self.skipped_deleted,
            "queued_or_processed": self.queued_or_processed,
            "last_cursor": dict(self.last_cursor) if self.last_cursor is not None else None,
            "errors": [dict(e) for e in self.errors],
        }


def parse_aware_iso(value: Any, *, field_name: str = "timestamp") -> datetime:
    """Parse an ISO-8601 timestamp and require an explicit UTC offset / timezone."""
    if not isinstance(value, str) or not value.strip():
        raise DatasetIntegrityError(f"Missing or non-string {field_name}")
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise DatasetIntegrityError(f"Malformed ISO timestamp for {field_name}: {value!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise DatasetIntegrityError(f"Timestamp for {field_name} must include timezone offset: {value!r}")
    return dt


def _clean_opt_str(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DatasetIntegrityError(f"Expected string value, got {type(value).__name__}")
    text = value.strip()
    return text or None


def _require_non_empty_str(row: Mapping[str, Any], key: str) -> str:
    val = row.get(key)
    if not isinstance(val, str) or not val.strip():
        raise DatasetIntegrityError(f"Missing or empty required field {key!r}")
    return val.strip()


def assert_not_card_v1(obj: Mapping[str, Any], *, context: str = "row") -> None:
    """Fail closed if a row, manifest, or header carries any Card V1 engine/source tag."""
    for field_name in ("engine", "source_engine"):
        raw = obj.get(field_name)
        if raw is not None and str(raw).strip().lower() in CARD_V1_FORBIDDEN_ENGINES:
            raise CardV1SourceForbiddenError(
                f"Card V1 {field_name}={raw!r} is forbidden in reviewed-chat migration ({context})"
            )
    for field_name in ("source", "origin", "migration_origin", "source_table", "table"):
        raw = obj.get(field_name)
        if raw is not None and str(raw).strip().lower() in CARD_V1_FORBIDDEN_SOURCES:
            raise CardV1SourceForbiddenError(
                f"Card V1 {field_name}={raw!r} is forbidden in reviewed-chat migration ({context})"
            )


def _extract_manifest_sha256(manifest: Mapping[str, Any]) -> str:
    for key in ("sha256", "dataset_sha256", "checksum"):
        val = manifest.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    raise DatasetIntegrityError("Manifest is missing 'sha256' checksum")


def verify_dataset_integrity(
    dataset_path: str | Path,
    *,
    manifest_path: str | Path | None = None,
    expected_sha256: str | None = None,
    expected_tenant_id: str | None = None,
    expected_agent_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Verify SHA-256 integrity (and optional manifest metadata) before reading any rows."""
    p = Path(dataset_path)
    if not p.is_file() or p.is_symlink():
        raise DatasetIntegrityError(f"Dataset file does not exist or is not a regular file: {p}")
    raw_bytes = p.read_bytes()
    actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    manifest: dict[str, Any] = {}
    if manifest_path is not None:
        mp = Path(manifest_path)
        if not mp.is_file() or mp.is_symlink():
            raise DatasetIntegrityError(f"Manifest file does not exist or is not a regular file: {mp}")
        try:
            loaded_manifest = json.loads(mp.read_text(encoding="utf-8"))
        except Exception as exc:
            raise DatasetIntegrityError(f"Malformed manifest JSON: {exc}") from exc
        if not isinstance(loaded_manifest, dict):
            raise DatasetIntegrityError("Manifest JSON must be an object")
        assert_not_card_v1(loaded_manifest, context="manifest")
        if expected_tenant_id and loaded_manifest.get("tenant_id") not in (None, expected_tenant_id):
            raise CrossTenantDatasetError("Manifest tenant_id does not match target tenant")
        if expected_agent_id and loaded_manifest.get("agent_id") not in (None, expected_agent_id):
            raise CrossTenantDatasetError("Manifest agent_id does not match target agent")
        manifest_sha = _extract_manifest_sha256(loaded_manifest)
        if not hmac.compare_digest(actual_sha256, manifest_sha):
            raise DatasetIntegrityError(
                f"Dataset SHA-256 mismatch: expected {manifest_sha}, got {actual_sha256}"
            )
        manifest = loaded_manifest

    if expected_sha256 is not None:
        exp = expected_sha256.strip().lower()
        if not exp or not hmac.compare_digest(actual_sha256, exp):
            raise DatasetIntegrityError(
                f"Dataset SHA-256 mismatch: expected {exp}, got {actual_sha256}"
            )

    return actual_sha256, manifest


def _parse_dataset_payload(
    raw_text: str,
) -> tuple[list[Any], dict[str, Any]]:
    """Parse JSON object/array or JSONL text into (rows, header_metadata)."""
    stripped = raw_text.lstrip()
    if not stripped:
        return [], {}
    if stripped[0] in ("{", "["):
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            if stripped[0] == "[":
                raise DatasetIntegrityError("Malformed JSON dataset array") from None
            # A JSONL file starts with '{' on line 1; fall through to JSONL parsing.
        else:
            if isinstance(parsed, list):
                return parsed, {}
            if isinstance(parsed, dict):
                assert_not_card_v1(parsed, context="dataset_header")
                rows_val = None
                for key in ("rows", "memories", "records"):
                    if key in parsed:
                        rows_val = parsed[key]
                        break
                if rows_val is None:
                    # Single-row JSON object if it looks like a memory row
                    if "memory_id" in parsed or "tenant_id" in parsed:
                        return [parsed], {}
                    raise DatasetIntegrityError("Dataset JSON object must contain 'rows', 'memories', or 'records'")
                if not isinstance(rows_val, list):
                    raise DatasetIntegrityError("Dataset rows container must be a JSON array")
                header = {k: v for k, v in parsed.items() if k not in ("rows", "memories", "records")}
                return rows_val, header
            raise DatasetIntegrityError("Dataset JSON must be an object, array, or JSONL")

    rows: list[Any] = []
    for line_no, line in enumerate(raw_text.splitlines(), start=1):
        clean = line.strip()
        if not clean:
            continue
        try:
            item = json.loads(clean)
        except json.JSONDecodeError as exc:
            raise DatasetIntegrityError(f"Malformed JSONL at line {line_no}: {exc}") from exc
        rows.append(item)
    return rows, {}


def _validate_row(
    raw: Any,
    *,
    index: int,
    tenant_id: str,
    agent_id: str,
    cutoff_dt: datetime | None,
    seen_memory_ids: set[str],
) -> ReviewedMemoryRow:
    if not isinstance(raw, Mapping):
        raise DatasetIntegrityError(f"Row {index} must be a JSON object")
    assert_not_card_v1(raw, context=f"row[{index}]")

    row_tenant = raw.get("tenant_id")
    row_agent = raw.get("agent_id")
    if row_tenant != tenant_id or row_agent != agent_id:
        raise CrossTenantDatasetError(
            f"Row {index} scope ({row_tenant!r}, {row_agent!r}) violates ({tenant_id!r}, {agent_id!r})"
        )

    end_user_id = _require_non_empty_str(raw, "end_user_id")
    memory_id = _require_non_empty_str(raw, "memory_id")
    if memory_id in seen_memory_ids:
        raise DatasetIntegrityError(f"Duplicate memory_id in dataset: {memory_id!r}")
    seen_memory_ids.add(memory_id)

    status = _require_non_empty_str(raw, "status")
    if status not in VALID_REVIEW_STATUSES:
        raise DatasetIntegrityError(
            f"Invalid review status {status!r} for memory_id={memory_id!r}; expected {VALID_REVIEW_STATUSES}"
        )

    raw_text = raw.get("text")
    if not isinstance(raw_text, str):
        raise DatasetIntegrityError(f"Field 'text' must be a string for memory_id={memory_id!r}")
    if status == "accepted" and not raw_text.strip():
        raise DatasetIntegrityError(f"Accepted row memory_id={memory_id!r} has empty text")

    said_dt = parse_aware_iso(raw.get("said_at"), field_name="said_at")
    if cutoff_dt is not None and said_dt > cutoff_dt:
        raise DatasetIntegrityError(
            f"Historical row memory_id={memory_id!r} has said_at={raw.get('said_at')!r} after cutoff"
        )

    source_exchange_id = _require_non_empty_str(raw, "source_exchange_id")
    slot = _clean_opt_str(raw.get("slot"))
    source_quote_hash = _clean_opt_str(raw.get("source_quote_hash"))
    reviewed_by = _clean_opt_str(raw.get("reviewed_by"))
    category = _clean_opt_str(raw.get("category")) or "semantic"
    expires_at = _clean_opt_str(raw.get("expires_at"))
    if expires_at is not None:
        parse_aware_iso(expires_at, field_name="expires_at")

    extra_meta: dict[str, Any] = {}
    if isinstance(raw.get("metadata"), Mapping):
        assert_not_card_v1(raw["metadata"], context=f"row[{index}].metadata")
        extra_meta = dict(raw["metadata"])

    return ReviewedMemoryRow(
        tenant_id=tenant_id,
        agent_id=agent_id,
        end_user_id=end_user_id,
        memory_id=memory_id,
        text=raw_text.strip(),
        said_at=said_dt.isoformat(),
        source_exchange_id=source_exchange_id,
        status=status,  # type: ignore[arg-type]
        slot=slot,
        source_quote_hash=source_quote_hash,
        reviewed_by=reviewed_by,
        category=category,
        expires_at=expires_at,
        metadata=extra_meta,
    )


def load_reviewed_dataset(
    source: str | Path | Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    tenant_id: str,
    agent_id: str,
    cutoff_at: str | None = None,
    manifest_path: str | Path | None = None,
    expected_sha256: str | None = None,
) -> ReviewedDataset:
    """Load, verify checksum, enforce scoping & schema, and refuse any Card V1 rows."""
    if not tenant_id or not agent_id:
        raise DatasetIntegrityError("tenant_id and agent_id are required")

    header: dict[str, Any] = {}
    manifest: dict[str, Any] = {}

    if isinstance(source, (str, Path)):
        actual_sha256, manifest = verify_dataset_integrity(
            source,
            manifest_path=manifest_path,
            expected_sha256=expected_sha256,
            expected_tenant_id=tenant_id,
            expected_agent_id=agent_id,
        )
        raw_rows, header = _parse_dataset_payload(Path(source).read_text(encoding="utf-8"))
    elif isinstance(source, Mapping):
        assert_not_card_v1(source, context="dataset_mapping")
        raw_rows = source.get("rows") or source.get("memories") or source.get("records")
        if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, (str, bytes)):
            raise DatasetIntegrityError("Dataset mapping must contain a sequence under 'rows'/'memories'/'records'")
        header = {k: v for k, v in source.items() if k not in ("rows", "memories", "records")}
        canonical = json.dumps(source, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        actual_sha256 = hashlib.sha256(canonical).hexdigest()
        if expected_sha256 is not None:
            exp = expected_sha256.strip().lower()
            if not exp or not hmac.compare_digest(actual_sha256, exp):
                raise DatasetIntegrityError(f"Dataset SHA-256 mismatch: expected {exp}, got {actual_sha256}")
    elif isinstance(source, Sequence) and not isinstance(source, (str, bytes)):
        raw_rows = list(source)
        canonical = json.dumps(raw_rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        actual_sha256 = hashlib.sha256(canonical).hexdigest()
        if expected_sha256 is not None:
            exp = expected_sha256.strip().lower()
            if not exp or not hmac.compare_digest(actual_sha256, exp):
                raise DatasetIntegrityError(f"Dataset SHA-256 mismatch: expected {exp}, got {actual_sha256}")
    else:
        raise DatasetIntegrityError(f"Unsupported dataset source type: {type(source).__name__}")

    if header.get("tenant_id") not in (None, tenant_id) or header.get("agent_id") not in (None, agent_id):
        raise CrossTenantDatasetError("Dataset header scope does not match target (tenant_id, agent_id)")

    effective_cutoff = cutoff_at or _clean_opt_str(header.get("cutoff_at")) or _clean_opt_str(manifest.get("cutoff_at"))
    cutoff_dt: datetime | None = None
    if effective_cutoff is not None:
        cutoff_dt = parse_aware_iso(effective_cutoff, field_name="cutoff_at")
        for meta_src in (header, manifest):
            other_cut = _clean_opt_str(meta_src.get("cutoff_at"))
            if other_cut is not None and parse_aware_iso(other_cut, field_name="cutoff_at") != cutoff_dt:
                raise DatasetIntegrityError("Dataset/manifest cutoff_at disagrees with requested cutoff_at")
        effective_cutoff = cutoff_dt.isoformat()
    else:
        effective_cutoff = ""

    accepted: list[ReviewedMemoryRow] = []
    excluded_ambiguous: list[ReviewedMemoryRow] = []
    seen_memory_ids: set[str] = set()
    for idx, raw in enumerate(raw_rows):
        row = _validate_row(
            raw,
            index=idx,
            tenant_id=tenant_id,
            agent_id=agent_id,
            cutoff_dt=cutoff_dt,
            seen_memory_ids=seen_memory_ids,
        )
        if row.status == "accepted":
            accepted.append(row)
        else:
            excluded_ambiguous.append(row)

    return ReviewedDataset(
        tenant_id=tenant_id,
        agent_id=agent_id,
        cutoff_at=effective_cutoff,
        sha256=actual_sha256,
        accepted=tuple(accepted),
        excluded_ambiguous=tuple(excluded_ambiguous),
        total_rows=len(raw_rows),
        manifest=manifest,
    )


def reviewed_import_key(migration_id: str, end_user_id: str, memory_id: str) -> str:
    """Deterministic idempotency key for reviewed-chat historical imports."""
    return f"reviewed:{migration_id}:{end_user_id}:{memory_id}"


def _format_expiration_date(expires_at: str | None) -> str | None:
    if not expires_at:
        return None
    dt = parse_iso(expires_at)
    return dt.date().isoformat() if dt is not None else None


def _row_to_import_item(row: ReviewedMemoryRow, *, migration_id: str, embed_attempt: int) -> dict[str, Any]:
    meta: dict[str, Any] = dict(row.metadata)
    meta.update({
        "source_engine": REVIEWED_SOURCE_KIND,
        "migration_origin": REVIEWED_SOURCE_KIND,
        SAID_AT_KEY: row.said_at,
        "source_exchange_id": row.source_exchange_id,
        "source_links": [row.source_exchange_id],
        "category": row.category,
    })
    if row.slot is not None:
        meta[SLOT_KEY] = row.slot
        meta["slot"] = row.slot
    if row.source_quote_hash is not None:
        meta["source_quote_hash"] = row.source_quote_hash
    if row.reviewed_by is not None:
        meta["reviewed_by"] = row.reviewed_by

    return {
        "source_record_id": row.memory_id,
        "text": row.text,
        "created_at": row.said_at,
        "expiration_date": _format_expiration_date(row.expires_at),
        "import_key": reviewed_import_key(migration_id, row.end_user_id, row.memory_id),
        "embed_attempt": embed_attempt,
        "metadata": meta,
    }


def _is_row_forgotten(forgetting_store: Any, row: ReviewedMemoryRow) -> bool:
    if forgetting_store is None:
        return False
    said_dt = parse_aware_iso(row.said_at, field_name="said_at")
    if forgetting_store.is_blocked(
        row.tenant_id,
        row.end_user_id,
        source="import",
        text=row.text,
        target_id=row.memory_id,
        item_timestamp=said_dt,
    ).blocked:
        return True
    cutoff = forgetting_store.memory_write_cutoff(row.tenant_id, row.agent_id, row.end_user_id)
    if cutoff is not None and said_dt.timestamp() <= cutoff:
        return True
    return False


def import_reviewed_memories(
    dataset: ReviewedDataset | Sequence[ReviewedMemoryRow],
    *,
    engine: Any,
    migration_id: str,
    calls_factory: Callable[[Owner], ProviderCalls],
    tenant_id: str | None = None,
    agent_id: str | None = None,
    forgetting_store: Any = None,
    checkpoint: ImportCheckpointStore | None = None,
    checkpoint_path: str | Path | PgTarget | None = None,
    register_owner: Callable[[Owner], None] | None = None,
    may_store: Callable[[str], bool] | None = None,
    interrupt_after: int | None = None,
) -> ReviewedImportResult:
    """Import accepted reviewed memories with `infer=False`, zero LLM calls, and durable receipts."""
    if not migration_id or not migration_id.strip():
        raise DatasetIntegrityError("migration_id is required")
    if not callable(getattr(engine, "import_records", None)):
        raise RuntimeError("Target engine does not support non-inference import_records()")

    if isinstance(dataset, ReviewedDataset):
        eff_tenant = tenant_id or dataset.tenant_id
        eff_agent = agent_id or dataset.agent_id
        if eff_tenant != dataset.tenant_id or eff_agent != dataset.agent_id:
            raise CrossTenantDatasetError("ReviewedDataset scope does not match target (tenant_id, agent_id)")
        accepted_rows = list(dataset.accepted)
        skipped_ambiguous = [r.memory_id for r in dataset.excluded_ambiguous]
    else:
        if not tenant_id or not agent_id:
            raise DatasetIntegrityError("tenant_id and agent_id are required when passing a row sequence")
        eff_tenant, eff_agent = tenant_id, agent_id
        accepted_rows = []
        skipped_ambiguous = []
        seen_ids: set[str] = set()
        for idx, row in enumerate(dataset):
            if not isinstance(row, ReviewedMemoryRow):
                raise DatasetIntegrityError(f"Expected ReviewedMemoryRow at index {idx}")
            assert_not_card_v1(row.metadata, context=f"row[{idx}].metadata")
            if row.tenant_id != eff_tenant or row.agent_id != eff_agent:
                raise CrossTenantDatasetError("ReviewedMemoryRow scope mismatch")
            if row.memory_id in seen_ids:
                raise DatasetIntegrityError(f"Duplicate memory_id: {row.memory_id!r}")
            seen_ids.add(row.memory_id)
            if row.status == "accepted":
                accepted_rows.append(row)
            else:
                skipped_ambiguous.append(row.memory_id)

    own_cp = checkpoint is None
    cp = checkpoint if checkpoint is not None else ImportCheckpointStore(checkpoint_path or ":memory:")
    imported_now: list[str] = []
    skipped_already: list[str] = []
    skipped_forgotten: list[str] = []
    failed: dict[str, str] = {}
    receipts: list[ImportReceipt] = []
    total_embeds = 0
    total_llms = 0
    interrupted = False

    try:
        for row in accepted_rows:
            assert_not_card_v1(row.metadata, context=row.memory_id)
            ikey = reviewed_import_key(migration_id, row.end_user_id, row.memory_id)

            if _is_row_forgotten(forgetting_store, row) or (may_store is not None and not may_store(row.end_user_id)):
                skipped_forgotten.append(row.memory_id)
                cp.upsert_record(
                    migration_id,
                    row.memory_id,
                    row.end_user_id,
                    target_mem0_id=None,
                    status="skipped_forgotten",
                    text_norm=normalize_text(row.text),
                )
                receipts.append(ImportReceipt(migration_id, row.end_user_id, row.memory_id, None, "skipped_forgotten", ikey))
                continue

            existing_cp = cp.get_record(migration_id, row.memory_id)
            if (
                existing_cp is not None
                and str(existing_cp.get("client_id") or "") == row.end_user_id
                and existing_cp.get("status") in ("imported", "imported_delta", "corrected_delta")
                and existing_cp.get("target_mem0_id")
            ):
                tgt = str(existing_cp["target_mem0_id"])
                skipped_already.append(row.memory_id)
                receipts.append(ImportReceipt(migration_id, row.end_user_id, row.memory_id, tgt, "already_imported", ikey))
                continue

            if interrupt_after is not None and len(imported_now) >= interrupt_after:
                interrupted = True
                break

            owner = Owner(eff_tenant, eff_agent, row.end_user_id)
            attempt = cp.begin_embed_attempt(migration_id, f"reviewed:{row.end_user_id}:{row.memory_id}")
            item = _row_to_import_item(row, migration_id=migration_id, embed_attempt=attempt)
            if register_owner is not None:
                register_owner(owner)

            res = engine.import_records(owner, [item], migration_id=migration_id, calls=calls_factory(owner))
            total_embeds += int(res.get("embed_calls", 0))
            total_llms += int(res.get("llm_calls", 0))
            if total_llms != 0:
                raise RuntimeError(f"Non-inference invariant violated: import_reviewed_memories made {total_llms} LLM call(s)")

            if res.get("failed"):
                err = res["failed"][0]
                code = str(err.get("code") or "import_failed")
                msg = f"{code}: {err.get('error', '')}".strip(": ")
                failed[row.memory_id] = msg
                cp.upsert_record(
                    migration_id,
                    row.memory_id,
                    row.end_user_id,
                    target_mem0_id=None,
                    status="failed",
                    text_norm=normalize_text(row.text),
                    error=msg,
                )
                receipts.append(ImportReceipt(migration_id, row.end_user_id, row.memory_id, None, "failed", ikey))
                break

            if res.get("already_imported"):
                entry = res["already_imported"][0]
                tgt = str(entry["id"])
                cp.upsert_record(
                    migration_id,
                    row.memory_id,
                    row.end_user_id,
                    target_mem0_id=tgt,
                    status="imported",
                    text_norm=normalize_text(row.text),
                )
                skipped_already.append(row.memory_id)
                receipts.append(ImportReceipt(migration_id, row.end_user_id, row.memory_id, tgt, "already_imported", ikey))
                continue

            entry = res["imported"][0]
            tgt = str(entry["id"])
            cp.upsert_record(
                migration_id,
                row.memory_id,
                row.end_user_id,
                target_mem0_id=tgt,
                status="imported",
                text_norm=normalize_text(row.text),
            )
            imported_now.append(row.memory_id)
            receipts.append(ImportReceipt(migration_id, row.end_user_id, row.memory_id, tgt, "imported", ikey))
    finally:
        if own_cp:
            cp.close()

    status: Literal["completed", "partial_failure", "interrupted"]
    if interrupted:
        status = "interrupted"
    elif failed:
        status = "partial_failure"
    else:
        status = "completed"

    return ReviewedImportResult(
        migration_id=migration_id,
        tenant_id=eff_tenant,
        agent_id=eff_agent,
        status=status,
        imported_now=tuple(imported_now),
        skipped_already_imported=tuple(skipped_already),
        skipped_excluded_ambiguous=tuple(skipped_ambiguous),
        skipped_forgotten=tuple(skipped_forgotten),
        failed=failed,
        receipts=tuple(receipts),
        embed_calls=total_embeds,
        llm_calls=total_llms,
    )


# ---------------------------------------------------------------------------
# Incremental post-cutoff chat catch-up
# ---------------------------------------------------------------------------


def stable_exchange_id(
    tenant_id: str,
    agent_id: str,
    end_user_id: str,
    message_id: str,
    observed_at: str,
) -> str:
    """Compute a deterministic exchange ID for strict catch-up deduplication across restarts."""
    norm_obs = parse_aware_iso(observed_at, field_name="observed_at").astimezone(timezone.utc).isoformat()
    payload = f"{tenant_id}|{agent_id}|{end_user_id}|{message_id}|{norm_obs}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_cursor(cursor: str | Mapping[str, Any] | None) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    if isinstance(cursor, str):
        return parse_aware_iso(cursor, field_name="cursor"), ""
    if isinstance(cursor, Mapping):
        obs = cursor.get("observed_at")
        if not obs:
            return None
        return parse_aware_iso(obs, field_name="cursor.observed_at"), str(cursor.get("exchange_id") or "")
    raise DatasetIntegrityError(f"Unsupported cursor type: {type(cursor).__name__}")


def _fetch_companion_messages(
    db: Any,
    *,
    tenant_id: str,
    agent_id: str,
    after_iso: str,
    page_size: int = 500,
) -> list[dict[str, Any]]:
    """Read ONLY `companion_messages` strictly after `after_iso`. Never touches Card V1 tables."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        q = (
            db.table("companion_messages")
            .select("id, tenant_id, companion_id, end_user_id, role, content, created_at, conversation_id")
            .eq("tenant_id", tenant_id)
            .eq("companion_id", agent_id)
            .gt("created_at", after_iso)
            .order("created_at")
            .order("id")
            .range(offset, offset + page_size - 1)
        )
        response = q.execute()
        page = response.data
        if getattr(response, "error", None) or not isinstance(page, list):
            raise DatasetIntegrityError("Chat source returned an invalid response")
        rows.extend(page)
        if len(page) < page_size:
            break
        offset += page_size
    return rows


def _extract_turn_records(
    raw_messages: Iterable[Mapping[str, Any]],
    *,
    tenant_id: str,
    agent_id: str,
    cutoff_dt: datetime,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Normalize pre-paired exchanges or raw `companion_messages` rows into post-cutoff user turns."""
    scanned = 0
    skipped_before_cutoff = 0
    pre_paired: list[dict[str, Any]] = []
    raw_by_stream: dict[tuple[str, str], list[tuple[datetime, str, Mapping[str, Any]]]] = {}

    for item in raw_messages:
        if not isinstance(item, Mapping):
            raise DatasetIntegrityError("Chat message entry must be a mapping")
        assert_not_card_v1(item, context="catchup_message")
        scanned += 1

        row_tid = item.get("tenant_id")
        row_aid = item.get("companion_id") if "companion_id" in item else item.get("agent_id")
        if (row_tid is not None and row_tid != tenant_id) or (row_aid is not None and row_aid != agent_id):
            raise CrossTenantDatasetError(
                f"Catch-up message scope ({row_tid!r}, {row_aid!r}) violates ({tenant_id!r}, {agent_id!r})"
            )

        end_user_id = _clean_opt_str(item.get("end_user_id") or item.get("client_id"))
        if not end_user_id:
            raise DatasetIntegrityError("Catch-up message missing end_user_id/client_id")

        raw_ts = item.get("observed_at") if item.get("observed_at") is not None else item.get("created_at")
        obs_dt = parse_aware_iso(raw_ts, field_name="observed_at")
        if obs_dt <= cutoff_dt:
            skipped_before_cutoff += 1
            continue

        msg_id = _clean_opt_str(item.get("message_id") or item.get("id"))
        if not msg_id:
            raise DatasetIntegrityError("Catch-up message missing message_id/id")

        if "role" not in item and ("user_text" in item or "user" in item):
            user_text = str(item.get("user_text") if "user_text" in item else item.get("user") or "")
            if not user_text.strip():
                continue
            assistant_text = str(item.get("assistant_text") if "assistant_text" in item else item.get("assistant") or "")
            pre_paired.append({
                "end_user_id": end_user_id,
                "conversation_id": _clean_opt_str(item.get("conversation_id")),
                "message_id": msg_id,
                "user_text": user_text,
                "assistant_text": assistant_text,
                "observed_dt": obs_dt,
                "exchange_id": _clean_opt_str(item.get("exchange_id")),
                "timezone_name": _clean_opt_str(item.get("timezone_name") or item.get("timezone")) or _DEFAULT_TIMEZONE,
                "slot": _clean_opt_str(item.get("slot")),
            })
        else:
            conv_id = _clean_opt_str(item.get("conversation_id")) or ""
            raw_by_stream.setdefault((end_user_id, conv_id), []).append((obs_dt, msg_id, item))

    paired = list(pre_paired)
    for (end_user_id, conv_id), stream in raw_by_stream.items():
        stream.sort(key=lambda entry: (entry[0], entry[1]))
        i = 0
        while i < len(stream):
            obs_dt, msg_id, row = stream[i]
            role = str(row.get("role") or "").strip().lower()
            if role != "user":
                i += 1
                continue
            user_text = str(row.get("content") if "content" in row else row.get("text") or "")
            next_row = stream[i + 1][2] if i + 1 < len(stream) else None
            if not user_text.strip():
                i += 1
                continue
            if next_row is None or str(next_row.get("role") or "").strip().lower() != "assistant":
                raise DatasetIntegrityError("Raw catch-up chat contains a user turn without an assistant reply")
            assistant_text = str(next_row.get("content") or "")
            if not assistant_text.strip():
                raise DatasetIntegrityError("Raw catch-up chat contains an empty assistant reply")
            i += 2
            paired.append({
                "end_user_id": end_user_id,
                "conversation_id": conv_id or None,
                "message_id": msg_id,
                "user_text": user_text,
                "assistant_text": assistant_text,
                "observed_dt": obs_dt,
                "exchange_id": _clean_opt_str(row.get("exchange_id")),
                "timezone_name": _clean_opt_str(row.get("timezone_name") or row.get("timezone")) or _DEFAULT_TIMEZONE,
                "slot": _clean_opt_str(row.get("slot")),
            })

    return scanned, skipped_before_cutoff, paired


def read_catchup_turns(
    *,
    tenant_id: str,
    agent_id: str,
    cutoff_at: str,
    messages: Sequence[Mapping[str, Any]] | None = None,
    db: Any = None,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Read and validate post-cutoff chat without queueing it."""
    cutoff_dt = parse_aware_iso(cutoff_at, field_name="cutoff_at")
    if messages is None:
        if db is None:
            raise DatasetIntegrityError("A chat source is required for reviewed catch-up")
        try:
            messages = _fetch_companion_messages(
                db, tenant_id=tenant_id, agent_id=agent_id, after_iso=cutoff_dt.isoformat(),
            )
        except DatasetIntegrityError:
            raise
        except Exception:
            raise DatasetIntegrityError("Chat source read failed") from None
    return _extract_turn_records(messages, tenant_id=tenant_id, agent_id=agent_id, cutoff_dt=cutoff_dt)


class CatchUpPlanner:
    """Plans & tracks incremental post-cutoff chat catch-up without touching Card V1."""

    def __init__(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        cutoff_at: str,
        migration_id: str = "reviewed_catchup",
        forgetting_store: Any = None,
        checkpoint: ImportCheckpointStore | None = None,
        jobs: JobQueue | None = None,
        engine: Any = None,
        excluded_clients: Sequence[str] = (),
        queue_is_receipt: bool = False,
    ) -> None:
        if not tenant_id or not agent_id:
            raise DatasetIntegrityError("tenant_id and agent_id are required")
        self.tenant_id = tenant_id
        self.agent_id = agent_id
        self.cutoff_dt = parse_aware_iso(cutoff_at, field_name="cutoff_at")
        self.cutoff_at = self.cutoff_dt.isoformat()
        self.migration_id = migration_id
        self.forgetting_store = forgetting_store
        self.checkpoint = checkpoint
        self.jobs = jobs
        self.queue_is_receipt = queue_is_receipt
        self.engine = engine
        self.excluded_clients = frozenset(str(c) for c in excluded_clients if c)

    def _is_deduplicated(self, owner: Owner, exchange_id: str, message_id: str) -> bool:
        if (not self.queue_is_receipt and self.checkpoint is not None
                and self.checkpoint.has_delta(self.migration_id, f"catchup:{exchange_id}")):
            return True
        if self.jobs is not None:
            prefix = f"{owner.tenant_id}:{owner.agent_id}:"
            for turn_id in dict.fromkeys((exchange_id, message_id)):
                if self.jobs.queued_by_chat(f"{prefix}{turn_id}"):
                    return True
            states = self.jobs.turn_states(owner.tenant_id, owner.agent_id, [message_id, exchange_id])
            if any(state in RESOLVED_FOR_REPLAY for state in states.values()):
                return True
        return False

    def _is_blocked_or_outdated(
        self,
        owner: Owner,
        *,
        raw_user_text: str,
        scrubbed_user_text: str,
        message_id: str,
        observed_dt: datetime,
        slot: str | None,
        latest_slot_ts: dict[tuple[str, str], datetime],
    ) -> bool:
        if owner.user_id in self.excluded_clients:
            return True
        if self.checkpoint is not None and owner.user_id in self.checkpoint.list_excluded_clients(self.migration_id):
            return True
        if self.forgetting_store is not None:
            for candidate_text in (raw_user_text, scrubbed_user_text):
                if self.forgetting_store.is_blocked(
                    owner.tenant_id,
                    owner.user_id,
                    source="old_chat",
                    text=candidate_text,
                    target_id=message_id,
                    item_timestamp=observed_dt,
                ).blocked:
                    return True
            edge = self.forgetting_store.memory_write_cutoff(owner.tenant_id, owner.agent_id, owner.user_id)
            if edge is not None and observed_dt.timestamp() <= edge:
                return True
        if slot:
            latest = latest_slot_ts.get((owner.user_id, slot))
            if latest is None and self.engine is not None and callable(getattr(self.engine, "list_records", None)):
                for view in self.engine.list_records(owner):
                    if view.slot != slot:
                        continue
                    ts_str = view.said_at or view.created_at
                    if not ts_str:
                        continue
                    try:
                        v_dt = parse_aware_iso(ts_str, field_name="record_said_at")
                    except DatasetIntegrityError:
                        continue
                    if latest is None or v_dt > latest:
                        latest = v_dt
                if latest is not None:
                    latest_slot_ts[(owner.user_id, slot)] = latest
            if latest is not None and observed_dt < latest:
                return True
        return False

    def plan(
        self,
        *,
        messages: Sequence[Mapping[str, Any]] | None = None,
        db: Any = None,
        cursor: str | Mapping[str, Any] | None = None,
    ) -> CatchUpPlan:
        """Build an ordered, scrubbed, deduplicated, deletion-safe catch-up plan."""
        cursor_key = _parse_cursor(cursor)
        scanned, skipped_before_cutoff, turns = read_catchup_turns(
            tenant_id=self.tenant_id,
            agent_id=self.agent_id,
            cutoff_at=self.cutoff_at,
            messages=messages,
            db=db,
        )

        # Assign stable exchange IDs and sort strictly by (observed_at, stable_exchange_id).
        enriched: list[tuple[datetime, str, dict[str, Any]]] = []
        for turn in turns:
            obs_dt: datetime = turn["observed_dt"]
            obs_iso = obs_dt.astimezone(timezone.utc).isoformat()
            ex_id = turn["exchange_id"] or stable_exchange_id(
                self.tenant_id,
                self.agent_id,
                turn["end_user_id"],
                turn["message_id"],
                obs_iso,
            )
            enriched.append((obs_dt, ex_id, turn))
        enriched.sort(key=lambda item: (item[0], item[1]))

        deduplicated = 0
        skipped_deleted = 0
        planned: list[PlannedCatchUpExchange] = []
        errors: list[dict[str, str]] = []
        latest_slot_ts: dict[tuple[str, str], datetime] = {}
        last_cursor = (
            {"observed_at": cursor_key[0].astimezone(timezone.utc).isoformat(), "exchange_id": cursor_key[1]}
            if cursor_key is not None
            else None
        )

        for obs_dt, ex_id, turn in enriched:
            obs_utc = obs_dt.astimezone(timezone.utc)
            if cursor_key is not None and (obs_utc, ex_id) <= (cursor_key[0].astimezone(timezone.utc), cursor_key[1]):
                deduplicated += 1
                continue

            owner = Owner(self.tenant_id, self.agent_id, turn["end_user_id"], turn["conversation_id"])
            if self._is_deduplicated(owner, ex_id, turn["message_id"]):
                deduplicated += 1
                last_cursor = {"observed_at": obs_utc.isoformat(), "exchange_id": ex_id}
                continue

            scrubbed_user, scrubbed_assistant, redacted_kinds = memory_privacy.scrub_exchange_for_memory_writer(
                turn["user_text"], turn["assistant_text"]
            )
            if redacted_kinds:
                logger.info(
                    "reviewed_catchup: scrubbed exchange %s (%s)",
                    ex_id[:12],
                    memory_privacy.safe_log_summary(redacted_kinds),
                )

            if self._is_blocked_or_outdated(
                owner,
                raw_user_text=turn["user_text"],
                scrubbed_user_text=scrubbed_user,
                message_id=turn["message_id"],
                observed_dt=obs_utc,
                slot=turn["slot"],
                latest_slot_ts=latest_slot_ts,
            ):
                skipped_deleted += 1
                continue

            try:
                tz = ZoneInfo(turn["timezone_name"])
            except Exception:
                tz = ZoneInfo(_DEFAULT_TIMEZONE)
                tz_name = _DEFAULT_TIMEZONE
            else:
                tz_name = turn["timezone_name"]

            said_on = obs_dt.astimezone(tz).date().isoformat()
            exchange = Exchange(
                exchange_id=ex_id,
                user_text=scrubbed_user,
                assistant_text=scrubbed_assistant,
                observed_at=obs_utc,
                timezone_name=tz_name,
                said_on=said_on,
            )
            planned.append(
                PlannedCatchUpExchange(
                    owner=owner,
                    exchange=exchange,
                    message_id=turn["message_id"],
                    slot=turn["slot"],
                    redacted_kinds=redacted_kinds,
                )
            )
            if turn["slot"]:
                latest_slot_ts[(owner.user_id, turn["slot"])] = obs_utc

        return CatchUpPlan(
            tenant_id=self.tenant_id,
            agent_id=self.agent_id,
            cutoff_at=self.cutoff_at,
            messages_scanned=scanned,
            skipped_before_cutoff=skipped_before_cutoff,
            deduplicated=deduplicated,
            skipped_deleted=skipped_deleted,
            planned=tuple(planned),
            last_cursor=last_cursor,
            errors=tuple(errors),
        )


def run_incremental_catchup(
    *,
    tenant_id: str,
    agent_id: str,
    cutoff_at: str,
    migration_id: str = "reviewed_catchup",
    messages: Sequence[Mapping[str, Any]] | None = None,
    db: Any = None,
    cursor: str | Mapping[str, Any] | None = None,
    forgetting_store: Any = None,
    checkpoint: ImportCheckpointStore | None = None,
    checkpoint_path: str | Path | PgTarget | None = None,
    jobs: JobQueue | None = None,
    service: Any = None,
    effective_config: Any = None,
    engine: Any = None,
    writer: WriterSelection | None = None,
    calls_factory: Callable[[Owner], ProviderCalls] | None = None,
    processor: Callable[[Owner, Exchange], str | bool | None] | None = None,
    register_owner: Callable[[Owner], None] | None = None,
    excluded_clients: Sequence[str] = (),
) -> CatchUpResult:
    """Execute incremental post-cutoff chat catch-up with scrubbing, dedup, and crash safety."""
    own_cp = checkpoint is None and checkpoint_path is not None
    cp = checkpoint if checkpoint is not None else (ImportCheckpointStore(checkpoint_path) if checkpoint_path else None)
    eff_jobs = jobs if jobs is not None else getattr(service, "jobs", None)
    eff_forgetting = forgetting_store if forgetting_store is not None else getattr(service, "forgetting", None)

    try:
        planner = CatchUpPlanner(
            tenant_id=tenant_id,
            agent_id=agent_id,
            cutoff_at=cutoff_at,
            migration_id=migration_id,
            forgetting_store=eff_forgetting,
            checkpoint=cp,
            jobs=eff_jobs,
            engine=engine,
            excluded_clients=excluded_clients,
            queue_is_receipt=service is not None and eff_jobs is not None,
        )
        plan = planner.plan(messages=messages, db=db, cursor=cursor)
        deduplicated = plan.deduplicated
        skipped_deleted = plan.skipped_deleted
        queued_or_processed = 0
        last_cursor = plan.last_cursor
        errors: list[dict[str, str]] = list(plan.errors)

        for item in plan.planned:
            owner, exchange = item.owner, item.exchange
            # Re-check forgetting right before dispatch in case a forget landed mid-run.
            if eff_forgetting is not None and eff_forgetting.is_blocked(
                owner.tenant_id,
                owner.user_id,
                source="old_chat",
                text=exchange.user_text,
                target_id=item.message_id,
                item_timestamp=exchange.observed_at,
            ).blocked:
                skipped_deleted += 1
                continue

            if register_owner is not None:
                register_owner(owner)

            try:
                if service is not None:
                    if effective_config is None:
                        raise DatasetIntegrityError("effective_config is required when dispatching via MemoryService")
                    # Live chat uses the persisted user message's ID. The same queue key
                    # deduplicates even if live chat records it after the planner's check.
                    status = service.record(
                        effective_config, owner, replace(exchange, exchange_id=item.message_id)
                    )
                    if status == "duplicate":
                        deduplicated += 1
                    elif status == "queued":
                        queued_or_processed += 1
                    else:
                        errors.append({"exchange_id": exchange.exchange_id, "error": str(status)})
                        break
                elif engine is not None:
                    if writer is None or calls_factory is None:
                        raise DatasetIntegrityError("writer and calls_factory are required when saving via engine")
                    outcome = engine.save_exchanges(owner, [exchange], writer=writer, calls=calls_factory(owner))
                    if outcome.status in ("stored", "nothing_to_store"):
                        queued_or_processed += 1
                    else:
                        errors.append({"exchange_id": exchange.exchange_id, "error": outcome.code or outcome.status})
                        break
                elif processor is not None:
                    res = processor(owner, exchange)
                    if res == "duplicate":
                        deduplicated += 1
                    else:
                        queued_or_processed += 1
                else:
                    raise DatasetIntegrityError(
                        "Provide one of 'service', 'engine', or 'processor' to run_incremental_catchup()"
                    )
            except Exception as exc:
                errors.append({"exchange_id": exchange.exchange_id, "error": f"{type(exc).__name__}: {exc}"})
                break

            if cp is not None and not planner.queue_is_receipt:
                cp.mark_delta(
                    migration_id,
                    LiveDeltaEvent(
                        event_id=f"catchup:{exchange.exchange_id}",
                        event_type="upsert",
                        client_id=owner.user_id,
                        source_record_id=item.message_id,
                    ),
                )
            last_cursor = {
                "observed_at": exchange.observed_at.astimezone(timezone.utc).isoformat(),
                "exchange_id": exchange.exchange_id,
            }

        return CatchUpResult(
            tenant_id=tenant_id,
            agent_id=agent_id,
            cutoff_at=plan.cutoff_at,
            messages_scanned=plan.messages_scanned,
            skipped_before_cutoff=plan.skipped_before_cutoff,
            deduplicated=deduplicated,
            skipped_deleted=skipped_deleted,
            queued_or_processed=queued_or_processed,
            last_cursor=last_cursor,
            errors=tuple(errors),
        )
    finally:
        if own_cp and cp is not None:
            cp.close()
