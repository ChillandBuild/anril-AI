"""Restricted local request inspector & CLI for Anril Agents (memory_v3).

Safety & privacy guarantees:
- Strictly enforces `Scope` match on every `TraceEvent` and store record (`ScopeError` on mismatch).
- Logs every inspection (including scope denials) to `audit_log` with actor, scope, timestamp,
  and a redacted summary — never raw private text.
- Redacts `RESTRICTED_SAFETY`, `PROTECTED_BIRTH`, `DELETED`/tombstoned records, and raw
  `value` / `evidence_ref` strings in ordinary output (`[REDACTED:restricted_safety]`,
  `[REDACTED:protected_birth]`, `[REDACTED:deleted]`, `[REDACTED:value]`,
  `[REDACTED:evidence_ref]`).
- Shows correction (`SUPERSEDED` version chain) and deletion (`DELETED` + tombstone token)
  status WITHOUT resurrecting deleted text.
- Automatically identifies `first_failure_stage`, including saved-but-unretrieved evidence
  (e.g., birthday saved `status=ACTIVE` in store but missing from retrieval results -> `retrieval`).

Offline CLI:
    python -m app.companion.memory_v3.inspector --input trace_bundle.json --format text
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.companion.memory_v3.contracts import (
    CostSource,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    Provenance,
    Scope,
    ScopeError,
    Sensitivity,
    StageStatus,
    TraceEvent,
    utcnow,
)
from app.companion.memory_v3.memory_store import (
    LocalMemoryStore,
    ensure_utc,
    require_scope,
)


# ---------------------------------------------------------------------------
# Canonical Stage Timeline & Aliases
# ---------------------------------------------------------------------------

CANONICAL_STAGES: tuple[str, ...] = (
    "source_message",
    "extraction",
    "save",
    "retrieval",
    "prompt_inclusion",
    "draft",
    "validation",
    "final_answer",
    "delivery",
)

_STAGE_ALIASES: dict[str, str] = {
    "source_message": "source_message",
    "source": "source_message",
    "ingest": "source_message",
    "input": "source_message",
    "message_received": "source_message",
    "extraction": "extraction",
    "extract": "extraction",
    "memory_extraction": "extraction",
    "memory_worker_batch": "extraction",
    "writer": "extraction",
    "writer_extraction": "extraction",
    "save": "save",
    "memory_save": "save",
    "storage": "save",
    "store": "save",
    "commit": "save",
    "write": "save",
    "retrieval": "retrieval",
    "retrieve": "retrieval",
    "search": "retrieval",
    "memory_search": "retrieval",
    "memory_retrieval": "retrieval",
    "prompt_inclusion": "prompt_inclusion",
    "prompt": "prompt_inclusion",
    "prompt_assembly": "prompt_inclusion",
    "context_assembly": "prompt_inclusion",
    "context_inclusion": "prompt_inclusion",
    "draft": "draft",
    "reply_draft": "draft",
    "generation": "draft",
    "generate": "draft",
    "validation": "validation",
    "validate": "validation",
    "reply_validation": "validation",
    "safety_validation": "validation",
    "final_answer": "final_answer",
    "final": "final_answer",
    "answer": "final_answer",
    "reply_final": "final_answer",
    "delivery": "delivery",
    "deliver": "delivery",
    "send": "delivery",
    "delivered": "delivery",
}

_FAILURE_STATUSES = frozenset({StageStatus.FAILED, StageStatus.MISSING, StageStatus.BLOCKED})

_SENSITIVE_DETAIL_KEYS = frozenset(
    {
        "value",
        "raw_value",
        "raw_text",
        "text",
        "content",
        "message",
        "source_text",
        "evidence_ref",
        "draft_text",
        "final_text",
        "prompt",
        "prompt_text",
        "context_text",
        "deleted_text",
        "secret",
        "password",
        "api_key",
        "phone",
        "email",
        "birth_date",
        "dob",
    }
)


def _canonical_stage(stage: str) -> str:
    norm = (stage or "").strip().lower()
    return _STAGE_ALIASES.get(norm, norm)


def _redaction_tag(
    *,
    is_deleted: bool = False,
    sensitivity: str | Sensitivity | None = None,
    field_name: str = "value",
) -> str:
    if is_deleted:
        return "[REDACTED:deleted]"
    sens_val = sensitivity.value if isinstance(sensitivity, Sensitivity) else str(sensitivity or "").lower()
    if sens_val == Sensitivity.RESTRICTED_SAFETY.value:
        return "[REDACTED:restricted_safety]"
    if sens_val == Sensitivity.PROTECTED_BIRTH.value:
        return "[REDACTED:protected_birth]"
    if field_name == "evidence_ref":
        return "[REDACTED:evidence_ref]"
    return "[REDACTED:value]"


def redact_details(
    details: Mapping[str, Any],
    *,
    sensitivity: str | Sensitivity | None = None,
    is_deleted: bool = False,
) -> dict[str, Any]:
    """Recursively redact sensitive fields from trace event details."""
    out: dict[str, Any] = {}
    for key, val in details.items():
        key_l = str(key).lower()
        if key_l in _SENSITIVE_DETAIL_KEYS:
            if val is None:
                out[key] = None
            else:
                out[key] = _redaction_tag(
                    is_deleted=is_deleted or key_l == "deleted_text",
                    sensitivity=sensitivity,
                    field_name=("evidence_ref" if key_l == "evidence_ref" else "value"),
                )
        elif isinstance(val, Mapping):
            out[key] = redact_details(val, sensitivity=sensitivity, is_deleted=is_deleted)
        elif isinstance(val, list):
            out[key] = [
                redact_details(item, sensitivity=sensitivity, is_deleted=is_deleted)
                if isinstance(item, Mapping)
                else item
                for item in val
            ]
        else:
            out[key] = val
    return out


def _extract_id_set(details: Mapping[str, Any], keys: tuple[str, ...]) -> set[str]:
    out: set[str] = set()
    for key in keys:
        val = details.get(key)
        if isinstance(val, (list, tuple, set, frozenset)):
            for item in val:
                if item:
                    out.add(str(item))
    return out


# ---------------------------------------------------------------------------
# Report Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StageView:
    stage: str
    status: str  # StageStatus.value or "not_recorded"
    raw_stages: tuple[str, ...]
    event_count: int
    reason_codes: tuple[str, ...]
    total_latency_ms: float
    total_retries: int
    details: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "status": self.status,
            "raw_stages": list(self.raw_stages),
            "event_count": self.event_count,
            "reason_codes": list(self.reason_codes),
            "total_latency_ms": round(self.total_latency_ms, 3),
            "total_retries": self.total_retries,
            "details": list(self.details),
        }


@dataclass(frozen=True)
class InspectionReport:
    """Strictly redacted inspection result for a single scoped request."""

    scope: dict[str, str]
    request_ids: tuple[str, ...]
    actor: str
    inspected_at: datetime
    first_failure_stage: str | None
    first_failure_reason: str | None
    timeline: tuple[StageView, ...]
    extra_stages: tuple[StageView, ...]
    record_explanation: dict[str, Any] | None
    expected_evidence_status: dict[str, dict[str, Any]]
    redacted_summary: str
    redacted: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": dict(self.scope),
            "request_ids": list(self.request_ids),
            "actor": self.actor,
            "inspected_at": self.inspected_at.isoformat(),
            "first_failure_stage": self.first_failure_stage,
            "first_failure_reason": self.first_failure_reason,
            "timeline": [s.to_dict() for s in self.timeline],
            "extra_stages": [s.to_dict() for s in self.extra_stages],
            "record_explanation": self.record_explanation,
            "expected_evidence_status": dict(self.expected_evidence_status),
            "redacted_summary": self.redacted_summary,
            "redacted": self.redacted,
        }

    def render_text(self) -> str:
        lines: list[str] = [
            "=== Anril memory_v3 Restricted Request Inspection ===",
            f"Actor: {self.actor}",
            f"Inspected At: {self.inspected_at.isoformat()}",
            (
                f"Scope: {self.scope['namespace']}/{self.scope['tenant_id']}/"
                f"{self.scope['user_id']}/{self.scope['profile_id']}/{self.scope['agent_id']}"
            ),
            f"Request IDs: {', '.join(self.request_ids) if self.request_ids else '(none)'}",
            f"First Failure Stage: {self.first_failure_stage or 'none'}",
        ]
        if self.first_failure_reason:
            lines.append(f"First Failure Reason: {self.first_failure_reason}")

        lines.append("")
        lines.append("Stage Timeline:")
        for stage in self.timeline:
            reasons = f" reason={','.join(stage.reason_codes)}" if stage.reason_codes else ""
            lines.append(
                f"  - {stage.stage:<18} status={stage.status:<12} events={stage.event_count}"
                f" latency_ms={stage.total_latency_ms:.1f} retries={stage.total_retries}{reasons}"
            )

        if self.extra_stages:
            lines.append("Additional Stages:")
            for stage in self.extra_stages:
                reasons = f" reason={','.join(stage.reason_codes)}" if stage.reason_codes else ""
                lines.append(
                    f"  - {stage.stage:<18} status={stage.status:<12} events={stage.event_count}{reasons}"
                )

        if self.expected_evidence_status:
            lines.append("")
            lines.append("Expected Evidence:")
            for ev_id, info in sorted(self.expected_evidence_status.items()):
                lines.append(
                    f"  - {ev_id}: store_status={info['store_status']}"
                    f" retrieved={info['retrieved']}"
                    f" prompt_included={info['prompt_included']}"
                    f" diagnosis={info['diagnosis']}"
                )

        if self.record_explanation is not None:
            exp = self.record_explanation
            lines.append("")
            lines.append("Record Status (REDACTED):")
            lines.append(
                f"  record_id={exp['record_id']} found={exp['found']}"
                f" status={exp.get('status')} is_tombstoned={exp.get('is_tombstoned')}"
                f" value={exp.get('value')} evidence_ref={exp.get('evidence_ref')}"
            )
            if exp.get("tombstone"):
                tb = exp["tombstone"]
                lines.append(
                    f"  tombstone: token={tb['tombstone_token']} deleted_at={tb['deleted_at']}"
                    f" reason={tb['reason']}"
                )
            chain = exp.get("version_chain") or []
            if chain:
                lines.append("  version_chain:")
                for item in chain:
                    lines.append(
                        f"    v{item['version']} id={item['id']} status={item['status']}"
                        f" supersedes={item['supersedes']} superseded_by={item['superseded_by']}"
                        f" tombstone_token={item['tombstone_token']} is_tombstoned={item['is_tombstoned']}"
                    )

        lines.append("")
        lines.append(f"Summary: {self.redacted_summary}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Redacted Record Explanation
# ---------------------------------------------------------------------------


def _redact_explanation(raw: dict[str, Any]) -> dict[str, Any]:
    is_deleted = bool(raw.get("is_tombstoned")) or raw.get("status") == MemoryStatus.DELETED.value
    sensitivity = raw.get("sensitivity")

    safe_chain: list[dict[str, Any]] = []
    for item in raw.get("version_chain", []):
        item_deleted = bool(item.get("is_tombstoned")) or item.get("status") == MemoryStatus.DELETED.value
        safe_chain.append(
            {
                "id": item["id"],
                "version": item["version"],
                "status": item["status"],
                "ambiguity": item["ambiguity"],
                "provenance": item["provenance"],
                "sensitivity": item["sensitivity"],
                "source_message_id": item["source_message_id"],
                "observed_at": item["observed_at"],
                "supersedes": item["supersedes"],
                "superseded_by": item["superseded_by"],
                "tombstone_token": item["tombstone_token"],
                "is_tombstoned": item_deleted,
                "value": _redaction_tag(
                    is_deleted=item_deleted,
                    sensitivity=item["sensitivity"],
                    field_name="value",
                ),
                "redacted": True,
            }
        )

    out: dict[str, Any] = {
        "record_id": raw["record_id"],
        "scope": dict(raw["scope"]),
        "found": bool(raw["found"]),
        "is_tombstoned": is_deleted,
        "tombstone": dict(raw["tombstone"]) if raw.get("tombstone") else None,
        "version_chain": safe_chain,
        "redacted": True,
    }
    if raw["found"]:
        out.update(
            {
                "kind": raw["kind"],
                "status": raw["status"],
                "ambiguity": raw["ambiguity"],
                "provenance": raw["provenance"],
                "sensitivity": raw["sensitivity"],
                "source_message_id": raw["source_message_id"],
                "original_language": raw["original_language"],
                "entity_id": raw["entity_id"],
                "subject": raw["subject"],
                "relationship": raw["relationship"],
                "slot": raw["slot"],
                "version": raw["version"],
                "observed_at": raw["observed_at"],
                "effective_at": raw["effective_at"],
                "expires_at": raw["expires_at"],
                "tombstone_token": raw["tombstone_token"],
                "conflicts_with": list(raw.get("conflicts_with", [])),
                "value": _redaction_tag(
                    is_deleted=is_deleted,
                    sensitivity=sensitivity,
                    field_name="value",
                ),
                "evidence_ref": _redaction_tag(
                    is_deleted=is_deleted,
                    sensitivity=sensitivity,
                    field_name="evidence_ref",
                ),
            }
        )
    else:
        out["value"] = "[REDACTED:deleted]" if is_deleted else None
        out["evidence_ref"] = "[REDACTED:deleted]" if is_deleted else None
    return out


# ---------------------------------------------------------------------------
# Core Inspector Function
# ---------------------------------------------------------------------------


def _resolve_stage_status(events: list[TraceEvent]) -> StageStatus | None:
    if not events:
        return None
    # Priority: FAILED > BLOCKED > MISSING > OK > SKIPPED
    statuses = {ev.status for ev in events}
    for prio in (
        StageStatus.FAILED,
        StageStatus.BLOCKED,
        StageStatus.MISSING,
        StageStatus.OK,
        StageStatus.SKIPPED,
    ):
        if prio in statuses:
            return prio
    return events[-1].status


def inspect_request(
    trace_events: Sequence[TraceEvent],
    store: LocalMemoryStore,
    scope: Scope,
    *,
    record_id: str | None = None,
    expected_evidence_ids: Sequence[str] = (),
    audit_log: list[dict[str, Any]] | None = None,
    actor: str = "local_operator",
    now: datetime | None = None,
) -> InspectionReport:
    """Inspect a scoped request trace + store state with strict redaction and audit logging."""
    require_scope(scope)
    ts = ensure_utc(now or utcnow())
    actor_clean = actor.strip() if isinstance(actor, str) and actor.strip() else "local_operator"

    def _append_audit(
        *,
        outcome: str,
        first_failure_stage: str | None,
        summary: str,
        req_ids: Sequence[str],
    ) -> None:
        if audit_log is None:
            return
        audit_log.append(
            {
                "timestamp": ts.isoformat(),
                "actor": actor_clean,
                "scope": scope.to_safe_dict(),
                "record_id": record_id,
                "request_ids": list(req_ids),
                "outcome": outcome,
                "first_failure_stage": first_failure_stage,
                "redacted_summary": summary,
            }
        )

    # 1. Strict scope check across every trace event (never leak cross-scope details).
    request_ids: list[str] = []
    seen_req: set[str] = set()
    for ev in trace_events:
        try:
            scope.assert_matches(ev.scope)
        except ScopeError:
            _append_audit(
                outcome="scope_denied",
                first_failure_stage=None,
                summary="Inspection denied: trace event scope mismatch",
                req_ids=(),
            )
            raise
        if ev.request_id not in seen_req:
            seen_req.add(ev.request_id)
            request_ids.append(ev.request_id)

    # 2. Strict scope check & redacted explanation for optional record_id.
    redacted_explanation: dict[str, Any] | None = None
    if record_id is not None:
        try:
            raw_explanation = store.explain(scope, record_id)
        except ScopeError:
            _append_audit(
                outcome="scope_denied",
                first_failure_stage=None,
                summary=f"Inspection denied: record {record_id} outside requested scope",
                req_ids=request_ids,
            )
            raise
        redacted_explanation = _redact_explanation(raw_explanation)

    # 3. Group events into canonical stages & extras.
    grouped: dict[str, list[TraceEvent]] = {s: [] for s in CANONICAL_STAGES}
    extras: dict[str, list[TraceEvent]] = {}
    for ev in trace_events:
        canon = _canonical_stage(ev.stage)
        if canon in grouped:
            grouped[canon].append(ev)
        else:
            extras.setdefault(canon, []).append(ev)

    # 4. Diagnose expected evidence (e.g., saved-but-unretrieved birthday -> "retrieval").
    target_evidence_ids: list[str] = list(dict.fromkeys(str(x) for x in expected_evidence_ids if x))
    if record_id is not None and record_id not in target_evidence_ids:
        rec_check = store.get_record(scope, record_id)
        if rec_check is not None and rec_check.status == MemoryStatus.ACTIVE and not rec_check.is_expired(ts):
            target_evidence_ids.append(record_id)

    retrieval_events = grouped["retrieval"]
    prompt_events = grouped["prompt_inclusion"]
    retrieved_ids: set[str] = set()
    retrieval_explicitly_empty = False
    for ev in retrieval_events:
        ids = _extract_id_set(ev.details, ("candidate_ids", "returned_evidence_ids", "retrieved_ids"))
        retrieved_ids.update(ids)
        if (
            ev.details.get("had_hits") is False
            or ev.details.get("returned_count") == 0
            or ev.status == StageStatus.MISSING
        ):
            retrieval_explicitly_empty = True

    included_ids: set[str] = set()
    prompt_tracks_ids = False
    for ev in prompt_events:
        ids = _extract_id_set(ev.details, ("included_evidence_ids", "included_ids", "evidence_ids"))
        if ids or "included_evidence_ids" in ev.details or "included_ids" in ev.details:
            prompt_tracks_ids = True
        included_ids.update(ids)

    evidence_status: dict[str, dict[str, Any]] = {}
    synthetic_stage_failures: dict[str, tuple[StageStatus, str]] = {}

    for ev_id in target_evidence_ids:
        try:
            rec = store.get_record(scope, ev_id)
        except ScopeError:
            _append_audit(
                outcome="scope_denied",
                first_failure_stage=None,
                summary=f"Inspection denied: expected evidence {ev_id} outside requested scope",
                req_ids=request_ids,
            )
            raise

        if rec is None:
            store_status = "not_found"
            is_active = False
        else:
            is_deleted = rec.status == MemoryStatus.DELETED
            if is_deleted:
                store_status = MemoryStatus.DELETED.value
                is_active = False
            elif rec.is_expired(ts):
                store_status = MemoryStatus.EXPIRED.value
                is_active = False
            else:
                store_status = rec.status.value
                is_active = rec.status == MemoryStatus.ACTIVE

        was_retrieved = ev_id in retrieved_ids
        was_included = ev_id in included_ids

        if is_active:
            if not was_retrieved and (retrieval_events or retrieval_explicitly_empty or prompt_events or grouped["draft"]):
                diagnosis = "saved_but_unretrieved"
                synthetic_stage_failures.setdefault("retrieval", (StageStatus.MISSING, "saved_but_unretrieved"))
            elif not was_retrieved and not retrieval_events:
                diagnosis = "saved_but_unretrieved"
                synthetic_stage_failures.setdefault("retrieval", (StageStatus.MISSING, "saved_but_unretrieved"))
            elif was_retrieved and prompt_events and prompt_tracks_ids and not was_included:
                diagnosis = "retrieved_but_not_included"
                synthetic_stage_failures.setdefault(
                    "prompt_inclusion",
                    (StageStatus.MISSING, "retrieved_but_not_included"),
                )
            else:
                diagnosis = "ok"
        elif store_status == "not_found":
            diagnosis = "missing_from_store"
            synthetic_stage_failures.setdefault("save", (StageStatus.MISSING, "expected_evidence_not_saved"))
        elif store_status == MemoryStatus.DELETED.value:
            diagnosis = "deleted_tombstoned"
        elif store_status == MemoryStatus.SUPERSEDED.value:
            diagnosis = "superseded"
        elif store_status == MemoryStatus.EXPIRED.value:
            diagnosis = "expired"
        else:
            diagnosis = f"store_{store_status}"

        evidence_status[ev_id] = {
            "store_status": store_status,
            "retrieved": was_retrieved,
            "prompt_included": was_included,
            "diagnosis": diagnosis,
        }

    # 5. Build redacted timeline views and pick earliest failure stage.
    def _build_stage_view(stage_name: str, evs: list[TraceEvent]) -> StageView:
        status_enum = _resolve_stage_status(evs)
        reasons = list(dict.fromkeys(ev.reason_code for ev in evs if ev.reason_code))
        if stage_name in synthetic_stage_failures:
            syn_status, syn_reason = synthetic_stage_failures[stage_name]
            if status_enum is None or status_enum in (StageStatus.OK, StageStatus.SKIPPED):
                status_enum = syn_status
            if syn_reason not in reasons:
                reasons.append(syn_reason)

        safe_details: list[dict[str, Any]] = []
        for ev in evs:
            ev_deleted = bool(ev.details.get("is_tombstoned")) or ev.details.get("status") == "deleted"
            safe_details.append(
                redact_details(
                    ev.details,
                    sensitivity=ev.details.get("sensitivity"),
                    is_deleted=ev_deleted,
                )
            )
        return StageView(
            stage=stage_name,
            status=(status_enum.value if status_enum is not None else "not_recorded"),
            raw_stages=tuple(dict.fromkeys(ev.stage for ev in evs)),
            event_count=len(evs),
            reason_codes=tuple(reasons),
            total_latency_ms=sum(ev.latency_ms for ev in evs),
            total_retries=sum(ev.retries for ev in evs),
            details=tuple(safe_details),
        )

    timeline = tuple(_build_stage_view(stage_name, grouped[stage_name]) for stage_name in CANONICAL_STAGES)
    extra_views = tuple(_build_stage_view(name, extras[name]) for name in sorted(extras.keys()))

    first_failure_stage: str | None = None
    first_failure_reason: str | None = None
    for view in timeline:
        if view.status in {s.value for s in _FAILURE_STATUSES}:
            first_failure_stage = view.stage
            first_failure_reason = view.reason_codes[0] if view.reason_codes else view.status
            break
    if first_failure_stage is None:
        for view in extra_views:
            if view.status in {s.value for s in _FAILURE_STATUSES}:
                first_failure_stage = view.stage
                first_failure_reason = view.reason_codes[0] if view.reason_codes else view.status
                break

    if first_failure_stage is not None:
        summary = f"first_failure_stage={first_failure_stage} reason={first_failure_reason or 'unknown'}"
        outcome = "failure_detected"
    else:
        summary = f"ok stages_recorded={sum(1 for v in timeline if v.event_count > 0)}"
        outcome = "ok"

    _append_audit(
        outcome=outcome,
        first_failure_stage=first_failure_stage,
        summary=summary,
        req_ids=request_ids,
    )

    return InspectionReport(
        scope=scope.to_safe_dict(),
        request_ids=tuple(request_ids),
        actor=actor_clean,
        inspected_at=ts,
        first_failure_stage=first_failure_stage,
        first_failure_reason=first_failure_reason,
        timeline=timeline,
        extra_stages=extra_views,
        record_explanation=redacted_explanation,
        expected_evidence_status=evidence_status,
        redacted_summary=summary,
        redacted=True,
    )


# ---------------------------------------------------------------------------
# Offline CLI Loader & Entrypoint
# ---------------------------------------------------------------------------


def _parse_scope(raw: Mapping[str, Any]) -> Scope:
    return Scope(
        tenant_id=str(raw["tenant_id"]),
        user_id=str(raw["user_id"]),
        profile_id=str(raw["profile_id"]),
        agent_id=str(raw["agent_id"]),
        conversation_id=(str(raw["conversation_id"]) if raw.get("conversation_id") else None),
        namespace=str(raw.get("namespace", "default")),
    )


def _parse_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    return ensure_utc(datetime.fromisoformat(val))


def _load_offline_bundle(
    bundle: Mapping[str, Any],
) -> tuple[Scope, list[TraceEvent], LocalMemoryStore, str | None, list[str]]:
    bundle_scope = _parse_scope(bundle["scope"])
    store = LocalMemoryStore()

    for rec_raw in bundle.get("records", []):
        rec_scope = _parse_scope(rec_raw["scope"]) if "scope" in rec_raw else bundle_scope
        rec = MemoryRecord(
            id=str(rec_raw["id"]),
            scope=rec_scope,
            kind=MemoryKind(rec_raw.get("kind", MemoryKind.FACT.value)),
            value=str(rec_raw.get("value", "")),
            source_message_id=str(rec_raw.get("source_message_id", "offline_msg")),
            original_language=str(rec_raw.get("original_language", "en")),
            observed_at=_parse_dt(rec_raw.get("observed_at")) or utcnow(),
            entity_id=rec_raw.get("entity_id"),
            subject=rec_raw.get("subject"),
            relationship=rec_raw.get("relationship"),
            slot=rec_raw.get("slot"),
            evidence_ref=rec_raw.get("evidence_ref"),
            effective_at=_parse_dt(rec_raw.get("effective_at")),
            expires_at=_parse_dt(rec_raw.get("expires_at")),
            status=MemoryStatus(rec_raw.get("status", MemoryStatus.ACTIVE.value)),
            provenance=Provenance(rec_raw.get("provenance", Provenance.USER_STATEMENT.value)),
            sensitivity=Sensitivity(rec_raw.get("sensitivity", Sensitivity.NORMAL.value)),
            importance=float(rec_raw.get("importance", 0.5)),
            version=int(rec_raw.get("version", 1)),
            superseded_by=rec_raw.get("superseded_by"),
            supersedes=rec_raw.get("supersedes"),
            tombstone_token=int(rec_raw.get("tombstone_token", 0)),
            metadata=dict(rec_raw.get("metadata") or {}),
        )
        store.save_record(rec_scope, rec)
        if rec.status == MemoryStatus.DELETED:
            store.forget(rec_scope, record_id=rec.id, reason="offline_bundle_deleted")

    events: list[TraceEvent] = []
    for ev_raw in bundle.get("trace_events", []):
        ev_scope = _parse_scope(ev_raw["scope"]) if "scope" in ev_raw else bundle_scope
        events.append(
            TraceEvent(
                request_id=str(ev_raw.get("request_id", "req_offline")),
                stage=str(ev_raw["stage"]),
                status=StageStatus(ev_raw["status"]),
                scope=ev_scope,
                timestamp=_parse_dt(ev_raw.get("timestamp")) or utcnow(),
                job_id=ev_raw.get("job_id"),
                latency_ms=float(ev_raw.get("latency_ms", 0.0)),
                retries=int(ev_raw.get("retries", 0)),
                input_tokens=int(ev_raw.get("input_tokens", 0)),
                output_tokens=int(ev_raw.get("output_tokens", 0)),
                embedding_tokens=int(ev_raw.get("embedding_tokens", 0)),
                cost_inr=float(ev_raw.get("cost_inr", 0.0)),
                cost_source=CostSource(ev_raw.get("cost_source", CostSource.ZERO_LOCAL.value)),
                reason_code=ev_raw.get("reason_code"),
                details=dict(ev_raw.get("details") or {}),
            )
        )

    record_id = bundle.get("record_id")
    expected = [str(x) for x in bundle.get("expected_evidence_ids", [])]
    return bundle_scope, events, store, record_id, expected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.companion.memory_v3.inspector",
        description="Restricted local offline inspector for Anril memory_v3 traces.",
    )
    parser.add_argument("--input", required=True, help="Path to offline JSON inspection bundle.")
    parser.add_argument("--tenant-id", help="Override expected tenant_id for scope check.")
    parser.add_argument("--user-id", help="Override expected user_id for scope check.")
    parser.add_argument("--profile-id", help="Override expected profile_id for scope check.")
    parser.add_argument("--agent-id", help="Override expected agent_id for scope check.")
    parser.add_argument("--namespace", help="Override expected namespace for scope check.")
    parser.add_argument("--record-id", help="Record ID to explain (redacted).")
    parser.add_argument(
        "--expected-evidence-id",
        action="append",
        default=[],
        help="Expected active evidence record ID (repeatable).",
    )
    parser.add_argument("--audit-log", help="Optional JSONL file path to append audit records.")
    parser.add_argument("--actor", default="local_operator", help="Operator identifier for audit log.")
    parser.add_argument("--format", choices=("text", "json"), default="text", help="Output format.")

    args = parser.parse_args(argv)
    bundle = json.loads(Path(args.input).read_text(encoding="utf-8"))
    bundle_scope, events, store, bundle_record_id, bundle_expected = _load_offline_bundle(bundle)

    target_scope = Scope(
        tenant_id=args.tenant_id or bundle_scope.tenant_id,
        user_id=args.user_id or bundle_scope.user_id,
        profile_id=args.profile_id or bundle_scope.profile_id,
        agent_id=args.agent_id or bundle_scope.agent_id,
        conversation_id=bundle_scope.conversation_id,
        namespace=args.namespace or bundle_scope.namespace,
    )
    record_id = args.record_id if args.record_id is not None else bundle_record_id
    expected_ids = args.expected_evidence_id if args.expected_evidence_id else bundle_expected

    audit_entries: list[dict[str, Any]] = []
    try:
        report = inspect_request(
            events,
            store,
            target_scope,
            record_id=record_id,
            expected_evidence_ids=expected_ids,
            audit_log=audit_entries,
            actor=args.actor,
        )
    except ScopeError as exc:
        if args.audit_log and audit_entries:
            audit_path = Path(args.audit_log)
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            with audit_path.open("a", encoding="utf-8") as fh:
                for entry in audit_entries:
                    fh.write(json.dumps(entry, sort_keys=True) + "\n")
        print(f"SCOPE DENIED: {exc}", file=sys.stderr)
        return 2

    if args.audit_log and audit_entries:
        audit_path = Path(args.audit_log)
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as fh:
            for entry in audit_entries:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")

    if args.format == "json":
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(report.render_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
