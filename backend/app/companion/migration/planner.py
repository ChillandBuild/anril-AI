"""Per-agent migration dry-run planner (Release B, Phase 5 & Decision 01).

Strictly non-mutating: inspects ONE individual agent's source records, policy,
and target engine contract without modifying any store, config, or source data.
Never treats "visible in Memory Lab" as proof that retrieval works.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .. import config_catalog as catalog
from ..agent_config import AgentConfigStore, ClientPolicy

SUPPORTED_MIGRATION_PATHS: frozenset[tuple[str, str]] = frozenset({
    ("card", "mem0_oss"),
})

DOWNGRADE_PATHS: frozenset[tuple[str, str]] = frozenset({
    ("mem0_oss", "card"),
})

_SAFE_NS_RE = re.compile(r"[^A-Za-z0-9_-]+")
_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_text(value: str) -> str:
    lowered = (value or "").strip().lower()
    cleaned = _PUNCT_RE.sub(" ", lowered)
    return _WS_RE.sub(" ", cleaned).strip()


def build_target_namespace(migration_id: str, agent_id: str) -> str:
    if not migration_id or not migration_id.strip():
        raise ValueError("migration_id is required")
    if not agent_id or not agent_id.strip():
        raise ValueError("agent_id is required")
    mid = _SAFE_NS_RE.sub("_", migration_id.strip()).strip("_")
    aid = _SAFE_NS_RE.sub("_", agent_id.strip()).strip("_")
    if not mid or not aid:
        raise ValueError("migration_id and agent_id must contain alphanumeric characters")
    return f"migration_{mid}_{aid}"


@dataclass(frozen=True)
class MemoryRecord:
    """Engine-neutral representation of a single memory fact for migration."""

    record_id: str
    tenant_id: str
    agent_id: str
    client_id: str
    text: str
    category: str = "semantic"
    canonical_key: str | None = None
    observation_at: str | None = None
    effective_at: str | None = None
    expires_at: str | None = None
    confidence: float = 1.0
    certainty: str = "stated"
    consent_scope: str = "long_term_memory"
    history: tuple[dict[str, Any], ...] = ()
    source_links: tuple[str, ...] = ()
    deleted: bool = False
    suppressed: bool = False
    reworded_from: str | None = None
    conflict_group: str | None = None
    embedding: tuple[float, ...] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    updated_at: str = field(default_factory=now_iso)

    def is_expired(self, at_iso: str) -> bool:
        exp = parse_iso(self.expires_at)
        now = parse_iso(at_iso)
        if exp is None or now is None:
            return False
        return exp <= now

    def exclusion_reason(self, at_iso: str) -> str | None:
        if self.deleted:
            return "deleted"
        if self.suppressed:
            return "suppressed"
        if self.is_expired(at_iso):
            return "expired"
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "client_id": self.client_id,
            "text": self.text,
            "category": self.category,
            "canonical_key": self.canonical_key,
            "observation_at": self.observation_at,
            "effective_at": self.effective_at,
            "expires_at": self.expires_at,
            "confidence": self.confidence,
            "certainty": self.certainty,
            "consent_scope": self.consent_scope,
            "history": [dict(h) for h in self.history],
            "source_links": list(self.source_links),
            "deleted": self.deleted,
            "suppressed": self.suppressed,
            "reworded_from": self.reworded_from,
            "conflict_group": self.conflict_group,
            "embedding": list(self.embedding) if self.embedding is not None else None,
            "metadata": dict(self.metadata),
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MemoryRecord:
        emb = data.get("embedding")
        return cls(
            record_id=str(data["record_id"]),
            tenant_id=str(data["tenant_id"]),
            agent_id=str(data["agent_id"]),
            client_id=str(data["client_id"]),
            text=str(data.get("text", "")),
            category=str(data.get("category", "semantic")),
            canonical_key=data.get("canonical_key"),
            observation_at=data.get("observation_at"),
            effective_at=data.get("effective_at"),
            expires_at=data.get("expires_at"),
            confidence=float(data.get("confidence", 1.0)),
            certainty=str(data.get("certainty", "stated")),
            consent_scope=str(data.get("consent_scope", "long_term_memory")),
            history=tuple(dict(h) for h in (data.get("history") or ())),
            source_links=tuple(str(s) for s in (data.get("source_links") or ())),
            deleted=bool(data.get("deleted", False)),
            suppressed=bool(data.get("suppressed", False)),
            reworded_from=data.get("reworded_from"),
            conflict_group=data.get("conflict_group"),
            embedding=tuple(float(x) for x in emb) if emb is not None else None,
            metadata=dict(data.get("metadata") or {}),
            updated_at=str(data.get("updated_at") or now_iso()),
        )


@dataclass(frozen=True)
class MigrationPlanRequest:
    """Inputs for a single-agent dry-run migration plan."""

    migration_id: str
    tenant_id: str
    agent_id: str
    source_engine: str
    target_engine: str
    target_tenant_id: str | None = None
    target_agent_id: str | None = None
    policy: ClientPolicy | None = None
    embedding_route: str | None = None
    target_embedding_model: str = catalog.FIXED_EMBEDDING_MODEL
    target_embedding_dims: int = catalog.FIXED_EMBEDDING_DIMS
    allow_downgrade: bool = False
    downgrade_approved_by: str | None = None
    estimated_cost_per_embedding_usd: float = 0.00001
    memory_lab_visible: bool = False
    now_iso: str | None = None


@dataclass(frozen=True)
class ConflictItem:
    conflict_key: str
    record_ids: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "conflict_key": self.conflict_key,
            "record_ids": list(self.record_ids),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class IrrecoverableDifference:
    kind: str
    detail: str
    record_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "detail": self.detail,
            "record_id": self.record_id,
        }


@dataclass(frozen=True)
class MigrationPlan:
    """Structured output of a non-mutating single-agent migration dry-run."""

    migration_id: str
    tenant_id: str
    agent_id: str
    source_engine: str
    target_engine: str
    target_namespace: str
    supported: bool
    blocked: bool
    block_reasons: tuple[str, ...]
    eligible_record_ids: tuple[str, ...]
    eligible_count: int
    excluded_records: tuple[dict[str, str], ...]
    unresolved_conflicts: tuple[ConflictItem, ...]
    expected_paid_operations: dict[str, Any]
    irrecoverable_differences: tuple[IrrecoverableDifference, ...]
    retrieval_verified: bool
    retrieval_verification_note: str
    config_snapshot_version: int | None
    created_at: str
    mutated: bool = False
    staged_settings: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "migration_id": self.migration_id,
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "source_engine": self.source_engine,
            "target_engine": self.target_engine,
            "target_namespace": self.target_namespace,
            "supported": self.supported,
            "blocked": self.blocked,
            "block_reasons": list(self.block_reasons),
            "eligible_record_ids": list(self.eligible_record_ids),
            "eligible_count": self.eligible_count,
            "excluded_records": [dict(r) for r in self.excluded_records],
            "unresolved_conflicts": [c.to_dict() for c in self.unresolved_conflicts],
            "expected_paid_operations": dict(self.expected_paid_operations),
            "irrecoverable_differences": [d.to_dict() for d in self.irrecoverable_differences],
            "retrieval_verified": self.retrieval_verified,
            "retrieval_verification_note": self.retrieval_verification_note,
            "config_snapshot_version": self.config_snapshot_version,
            "staged_settings": dict(self.staged_settings) if self.staged_settings is not None else None,
            "created_at": self.created_at,
            "mutated": self.mutated,
        }


def _validate_path(req: MigrationPlanRequest, policy: ClientPolicy | None) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    target_tenant = req.target_tenant_id if req.target_tenant_id is not None else req.tenant_id
    target_agent = req.target_agent_id if req.target_agent_id is not None else req.agent_id

    if not req.tenant_id or not req.agent_id:
        reasons.append("missing_tenant_or_agent_id")
    if target_tenant != req.tenant_id:
        reasons.append(f"cross_tenant_target_blocked:{req.tenant_id}->{target_tenant}")
    if target_agent != req.agent_id:
        reasons.append(f"cross_agent_target_blocked:{req.agent_id}->{target_agent}")

    # Reject legacy 'mem0' token or unknown tokens explicitly.
    src_valid = False
    dst_valid = False
    if req.source_engine in catalog.REJECTED_ENGINE_TOKENS:
        reasons.append("legacy_engine_token_rejected:source:mem0")
    else:
        try:
            catalog.validate_engine_token(req.source_engine, allow_legacy=True)
            src_valid = True
        except ValueError:
            reasons.append(f"invalid_source_engine:{req.source_engine}")

    if req.target_engine in catalog.REJECTED_ENGINE_TOKENS:
        reasons.append("legacy_engine_token_rejected:target:mem0")
    else:
        try:
            catalog.validate_engine_token(req.target_engine, allow_legacy=True)
            dst_valid = True
        except ValueError:
            reasons.append(f"invalid_target_engine:{req.target_engine}")

    supported = False
    if src_valid and dst_valid:
        pair = (req.source_engine, req.target_engine)
        if pair in SUPPORTED_MIGRATION_PATHS:
            supported = True
        elif pair in DOWNGRADE_PATHS:
            if req.allow_downgrade and req.downgrade_approved_by:
                supported = True
            else:
                reasons.append(f"downgrade_without_policy_approval:{req.source_engine}->{req.target_engine}")
        else:
            reasons.append(f"unsupported_migration_path:{req.source_engine}->{req.target_engine}")

    # Embedding target and route checks for new engines (mem0_oss).
    resolved_emb_route = req.embedding_route
    if resolved_emb_route is None and policy is not None:
        resolved_emb_route = policy.provider_routes.get("embedding")

    if req.target_engine in catalog.NEW_AGENT_ALLOWED_ENGINES:
        if (req.target_embedding_model, req.target_embedding_dims) != (
            catalog.FIXED_EMBEDDING_MODEL,
            catalog.FIXED_EMBEDDING_DIMS,
        ):
            reasons.append(
                f"invalid_embedding_target:{req.target_embedding_model}:{req.target_embedding_dims}"
            )
        if not resolved_emb_route:
            reasons.append("missing_embedding_route")
        elif resolved_emb_route not in catalog.FIXED_EMBEDDING_ALLOWED_ROUTES:
            reasons.append(f"unsupported_embedding_route:{resolved_emb_route}")

        if policy is not None and req.target_engine not in policy.allowed_engines:
            reasons.append(f"target_engine_not_allowed_by_policy:{req.target_engine}")

    return supported, reasons


def plan_migration(
    request: MigrationPlanRequest,
    source_records: Sequence[MemoryRecord],
    *,
    tombstone_ids: set[str] | frozenset[str] | None = None,
    config_store: AgentConfigStore | None = None,
) -> MigrationPlan:
    """Create a non-mutating dry-run migration plan for ONE individual agent.

    Guarantees:
    - Never modifies `source_records`, `config_store`, or any engine namespace.
    - Reports eligible records, exclusions, conflicts, paid ops, and irrecoverable differences.
    - Explicitly blocks unsupported paths, legacy `mem0` tokens, cross-tenant targets,
      missing embedding routes, and unapproved downgrades.
    - Never assumes visibility in Memory Lab proves retrieval works (`retrieval_verified=False`).
    """
    at_iso = request.now_iso or now_iso()
    policy = request.policy
    cfg_version: int | None = None
    staged_snapshot: dict[str, Any] | None = None
    if config_store is not None:
        if policy is None:
            policy = config_store.get_policy_internal(request.tenant_id)
        existing_cfg = config_store.get_agent_config_internal(request.tenant_id, request.agent_id)
        if existing_cfg is not None:
            cfg_version = existing_cfg.config_version
            staged_snapshot = {
                "config_version": existing_cfg.config_version,
                "writer_model_id": existing_cfg.writer_model_id,
                "reply_model_id": existing_cfg.reply_model_id,
                "memory_enabled": bool(existing_cfg.memory_enabled),
            }

    target_ns = build_target_namespace(request.migration_id, request.agent_id)
    supported, block_reasons = _validate_path(request, policy)

    tombstones = set(tombstone_ids or ())
    eligible: list[MemoryRecord] = []
    excluded: list[dict[str, str]] = []
    irrecoverable: list[IrrecoverableDifference] = []

    for rec in source_records:
        if rec.tenant_id != request.tenant_id:
            excluded.append({"record_id": rec.record_id, "reason": "wrong_tenant"})
            continue
        if rec.agent_id != request.agent_id:
            excluded.append({"record_id": rec.record_id, "reason": "wrong_agent"})
            continue
        if rec.record_id in tombstones:
            excluded.append({"record_id": rec.record_id, "reason": "deleted_tombstone"})
            continue
        reason = rec.exclusion_reason(at_iso)
        if reason is not None:
            excluded.append({"record_id": rec.record_id, "reason": reason})
            continue
        eligible.append(rec)

        if rec.reworded_from:
            irrecoverable.append(
                IrrecoverableDifference(
                    kind="reworded_memory",
                    record_id=rec.record_id,
                    detail="Memory text was previously reworded; original verbatim phrasing is unavailable.",
                )
            )
        if not rec.source_links:
            irrecoverable.append(
                IrrecoverableDifference(
                    kind="missing_source_link",
                    record_id=rec.record_id,
                    detail="Record has no source_links; provenance back to original turn cannot be guaranteed.",
                )
            )

    if request.source_engine == "card" and request.target_engine == "mem0_oss":
        irrecoverable.append(
            IrrecoverableDifference(
                kind="legacy_card_schema_conversion",
                detail=f"Legacy {request.source_engine} slot records are normalized into {request.target_engine} facts; card layout cannot be round-tripped verbatim.",
            )
        )

    # Detect unresolved conflicts among eligible records (same client + canonical_key or conflict_group).
    conflicts: list[ConflictItem] = []
    by_canonical: dict[tuple[str, str], list[MemoryRecord]] = {}
    by_group: dict[tuple[str, str], list[MemoryRecord]] = {}
    for rec in eligible:
        if rec.canonical_key:
            by_canonical.setdefault((rec.client_id, rec.canonical_key), []).append(rec)
        if rec.conflict_group:
            by_group.setdefault((rec.client_id, rec.conflict_group), []).append(rec)

    for (client_id, key), group in sorted(by_canonical.items()):
        distinct_texts = {normalize_text(r.text) for r in group}
        if len(group) > 1 and len(distinct_texts) > 1:
            conflicts.append(
                ConflictItem(
                    conflict_key=f"{client_id}:{key}",
                    record_ids=tuple(r.record_id for r in group),
                    reason="conflicting_values_for_canonical_key",
                )
            )

    for (client_id, grp), group in sorted(by_group.items()):
        distinct_texts = {normalize_text(r.text) for r in group}
        if len(group) > 1 and len(distinct_texts) > 1:
            conflicts.append(
                ConflictItem(
                    conflict_key=f"{client_id}:group:{grp}",
                    record_ids=tuple(r.record_id for r in group),
                    reason="unresolved_conflict_group",
                )
            )

    resolved_emb_route = request.embedding_route
    if resolved_emb_route is None and policy is not None:
        resolved_emb_route = policy.provider_routes.get("embedding")

    needs_embedding = request.target_engine in catalog.NEW_AGENT_ALLOWED_ENGINES
    embedding_calls = len(eligible) if needs_embedding else 0
    estimated_usd = round(embedding_calls * request.estimated_cost_per_embedding_usd, 8)
    expected_paid_ops = {
        "embedding_calls": embedding_calls,
        "embedding_model": request.target_embedding_model if needs_embedding else None,
        "embedding_dims": request.target_embedding_dims if needs_embedding else None,
        "embedding_route": resolved_emb_route if needs_embedding else None,
        "estimated_usd": estimated_usd,
        "requires_paid_import_approval": embedding_calls > 0,
        "transcript_reextraction_used": False,
    }

    note = (
        "Memory Lab visibility alone does NOT prove retrieval works. "
        "Independent retrieval, meaning, deletion, cross-client isolation, and post-restart "
        "verification probes are required before cutover."
    )
    if request.memory_lab_visible:
        irrecoverable.append(
            IrrecoverableDifference(
                kind="memory_lab_visibility_not_retrieval_proof",
                detail="Records reported as visible in Memory Lab still require independent retrieval probes.",
            )
        )

    blocked = len(block_reasons) > 0
    return MigrationPlan(
        migration_id=request.migration_id,
        tenant_id=request.tenant_id,
        agent_id=request.agent_id,
        source_engine=request.source_engine,
        target_engine=request.target_engine,
        target_namespace=target_ns,
        supported=supported,
        blocked=blocked,
        block_reasons=tuple(block_reasons),
        eligible_record_ids=tuple(r.record_id for r in eligible),
        eligible_count=len(eligible),
        excluded_records=tuple(excluded),
        unresolved_conflicts=tuple(conflicts),
        expected_paid_operations=expected_paid_ops,
        irrecoverable_differences=tuple(irrecoverable),
        retrieval_verified=False,
        retrieval_verification_note=note,
        config_snapshot_version=cfg_version,
        created_at=at_iso,
        mutated=False,
        staged_settings=staged_snapshot,
    )
