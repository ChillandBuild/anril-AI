"""Independent per-agent migration verifier (Release B, Phase 5).

Counts alone CANNOT pass verification! Checks:
1. Meaning fidelity (text/negation/value equality via pluggable comparator)
2. Metadata preservation (observation_at, effective_at, confidence, certainty, consent_scope, history)
3. Missing & unexpected records
4. Deletion & suppression non-resurrection checks (against tombstones and excluded source rows)
5. Duplicate handling (record_id and canonical_key uniqueness per client)
6. Independent retrieval probes (expected hits present, forbidden hits absent)
7. Cross-client isolation probes (no leaks across clients, agents, or tenants)
8. Post-restart reload persistence (opens a fresh store connection from disk)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from .copier import EngineNamespaceStore
from .planner import MemoryRecord, normalize_text, now_iso

MeaningComparator = Callable[[str, str], bool]


@dataclass(frozen=True)
class RetrievalProbe:
    """One independent retrieval check executed against the target namespace."""

    probe_id: str
    client_id: str
    query: str
    expected_record_ids: tuple[str, ...]
    forbidden_record_ids: tuple[str, ...] = ()
    query_embedding: tuple[float, ...] | None = None
    top_k: int = 5


@dataclass(frozen=True)
class VerificationReport:
    """Structured per-agent verification report gating cutover approval."""

    migration_id: str
    tenant_id: str
    agent_id: str
    source_namespace: str
    target_namespace: str
    passed: bool
    source_count: int
    target_count: int
    counts_match: bool
    meaning_checks_passed: bool
    missing_record_ids: tuple[str, ...]
    extra_record_ids: tuple[str, ...]
    meaning_mismatches: tuple[dict[str, Any], ...]
    metadata_mismatches: tuple[dict[str, Any], ...]
    resurrected_deleted_ids: tuple[str, ...]
    duplicate_keys: tuple[str, ...]
    retrieval_probe_failures: tuple[dict[str, Any], ...]
    cross_client_leaks: tuple[dict[str, Any], ...]
    restart_verified: bool
    failure_reasons: tuple[str, ...]
    checked_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "migration_id": self.migration_id,
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "source_namespace": self.source_namespace,
            "target_namespace": self.target_namespace,
            "passed": self.passed,
            "source_count": self.source_count,
            "target_count": self.target_count,
            "counts_match": self.counts_match,
            "meaning_checks_passed": self.meaning_checks_passed,
            "missing_record_ids": list(self.missing_record_ids),
            "extra_record_ids": list(self.extra_record_ids),
            "meaning_mismatches": [dict(m) for m in self.meaning_mismatches],
            "metadata_mismatches": [dict(m) for m in self.metadata_mismatches],
            "resurrected_deleted_ids": list(self.resurrected_deleted_ids),
            "duplicate_keys": list(self.duplicate_keys),
            "retrieval_probe_failures": [dict(f) for f in self.retrieval_probe_failures],
            "cross_client_leaks": [dict(lk) for lk in self.cross_client_leaks],
            "restart_verified": self.restart_verified,
            "failure_reasons": list(self.failure_reasons),
            "checked_at": self.checked_at,
        }


def default_meaning_comparator(expected_text: str, actual_text: str) -> bool:
    """Strict normalized equality: catches changed numbers, negations, dates, and substitutions."""
    return normalize_text(expected_text) == normalize_text(actual_text)


def _check_metadata(src: MemoryRecord, dst: MemoryRecord) -> list[str]:
    diffs: list[str] = []
    if src.client_id != dst.client_id:
        diffs.append(f"client_id:{src.client_id}!={dst.client_id}")
    if src.observation_at != dst.observation_at:
        diffs.append(f"observation_at:{src.observation_at}!={dst.observation_at}")
    if src.effective_at != dst.effective_at:
        diffs.append(f"effective_at:{src.effective_at}!={dst.effective_at}")
    if abs(src.confidence - dst.confidence) > 1e-6:
        diffs.append(f"confidence:{src.confidence}!={dst.confidence}")
    if src.certainty != dst.certainty:
        diffs.append(f"certainty:{src.certainty}!={dst.certainty}")
    if src.consent_scope != dst.consent_scope:
        diffs.append(f"consent_scope:{src.consent_scope}!={dst.consent_scope}")
    if len(dst.history) < len(src.history):
        diffs.append(f"history_truncated:{len(src.history)}>{len(dst.history)}")
    return diffs


def _run_core_checks(
    *,
    store: EngineNamespaceStore,
    tenant_id: str,
    agent_id: str,
    source_namespace: str,
    target_namespace: str,
    probes: Sequence[RetrievalProbe],
    meaning_comparator: MeaningComparator,
    at_iso: str,
    expected_records_override: Sequence[MemoryRecord] | None,
    deleted_ids_override: set[str] | frozenset[str] | None,
) -> dict[str, Any]:
    source_tombstones = set(store.list_tombstones(source_namespace, tenant_id, agent_id))
    target_tombstones = set(store.list_tombstones(target_namespace, tenant_id, agent_id))
    deleted_ids = source_tombstones | set(deleted_ids_override or ())

    raw_source = (
        list(expected_records_override)
        if expected_records_override is not None
        else store.list_records(source_namespace, tenant_id, agent_id, include_excluded=True, at_iso=at_iso)
    )
    expected_active: dict[str, MemoryRecord] = {}
    for rec in raw_source:
        if rec.tenant_id != tenant_id or rec.agent_id != agent_id:
            continue
        if rec.record_id in deleted_ids or rec.exclusion_reason(at_iso) is not None:
            deleted_ids.add(rec.record_id)
            continue
        expected_active[rec.record_id] = rec

    target_raw = store.list_records(target_namespace, tenant_id, agent_id, include_excluded=True, at_iso=at_iso)
    target_active: dict[str, MemoryRecord] = {}
    duplicate_keys: list[str] = []
    seen_canonical: dict[tuple[str, str], str] = {}
    resurrected: list[str] = []

    for rec in target_raw:
        if rec.record_id in deleted_ids and rec.exclusion_reason(at_iso) is None:
            resurrected.append(rec.record_id)
        if rec.exclusion_reason(at_iso) is not None:
            continue
        if rec.record_id in target_active:
            duplicate_keys.append(f"record_id:{rec.record_id}")
            continue
        target_active[rec.record_id] = rec
        if rec.canonical_key:
            ck = (rec.client_id, rec.canonical_key)
            if ck in seen_canonical and seen_canonical[ck] != rec.record_id:
                duplicate_keys.append(f"canonical_key:{rec.client_id}:{rec.canonical_key}")
            else:
                seen_canonical[ck] = rec.record_id

    missing_ids = sorted(set(expected_active) - set(target_active))
    extra_ids = sorted(set(target_active) - set(expected_active) - set(resurrected))

    meaning_mismatches: list[dict[str, Any]] = []
    metadata_mismatches: list[dict[str, Any]] = []
    for rid in sorted(set(expected_active) & set(target_active)):
        src = expected_active[rid]
        dst = target_active[rid]
        if not meaning_comparator(src.text, dst.text):
            meaning_mismatches.append({
                "record_id": rid,
                "expected_text": src.text,
                "actual_text": dst.text,
                "reason": "meaning_mismatch",
            })
        meta_diffs = _check_metadata(src, dst)
        if meta_diffs:
            metadata_mismatches.append({
                "record_id": rid,
                "diffs": meta_diffs,
            })

    # Retrieval probes.
    probe_failures: list[dict[str, Any]] = []
    for probe in probes:
        hits = store.search(
            target_namespace,
            tenant_id,
            agent_id,
            probe.client_id,
            probe.query,
            query_embedding=probe.query_embedding,
            top_k=probe.top_k,
            at_iso=at_iso,
        )
        hit_ids = {h.record_id for h in hits}
        missing_hits = sorted(set(probe.expected_record_ids) - hit_ids)
        forbidden_hits = sorted(set(probe.forbidden_record_ids) & hit_ids)
        deleted_hits = sorted(deleted_ids & hit_ids)
        wrong_client_hits = sorted(h.record_id for h in hits if h.client_id != probe.client_id)
        if missing_hits or forbidden_hits or deleted_hits or wrong_client_hits:
            probe_failures.append({
                "probe_id": probe.probe_id,
                "client_id": probe.client_id,
                "missing_expected_ids": missing_hits,
                "forbidden_returned_ids": forbidden_hits,
                "deleted_returned_ids": deleted_hits,
                "wrong_client_returned_ids": wrong_client_hits,
            })

    # Cross-client isolation probes across all active target records.
    cross_client_leaks: list[dict[str, Any]] = []
    clients = store.list_clients(target_namespace, tenant_id, agent_id)
    for rec in target_active.values():
        if rec.tenant_id != tenant_id or rec.agent_id != agent_id:
            cross_client_leaks.append({
                "record_id": rec.record_id,
                "reason": "cross_tenant_or_agent_record_present",
                "record_tenant_id": rec.tenant_id,
                "record_agent_id": rec.agent_id,
            })
        for other_client in clients:
            if other_client == rec.client_id:
                continue
            hits = store.search(
                target_namespace,
                tenant_id,
                agent_id,
                other_client,
                rec.text,
                query_embedding=rec.embedding,
                top_k=10,
                at_iso=at_iso,
            )
            for h in hits:
                if h.record_id == rec.record_id or h.client_id != other_client:
                    cross_client_leaks.append({
                        "record_id": h.record_id,
                        "queried_as_client": other_client,
                        "owner_client": h.client_id,
                        "reason": "cross_client_leak_on_search",
                    })

    # Also ensure target tombstones are respected during deletion checks.
    for rid in sorted(target_tombstones):
        if rid in target_active and rid not in resurrected:
            resurrected.append(rid)

    return {
        "source_count": len(expected_active),
        "target_count": len(target_active),
        "counts_match": len(expected_active) == len(target_active),
        "missing_record_ids": tuple(missing_ids),
        "extra_record_ids": tuple(extra_ids),
        "meaning_mismatches": tuple(meaning_mismatches),
        "metadata_mismatches": tuple(metadata_mismatches),
        "resurrected_deleted_ids": tuple(sorted(set(resurrected))),
        "duplicate_keys": tuple(sorted(set(duplicate_keys))),
        "retrieval_probe_failures": tuple(probe_failures),
        "cross_client_leaks": tuple(cross_client_leaks),
    }


def verify_migration(
    *,
    migration_id: str,
    tenant_id: str,
    agent_id: str,
    source_namespace: str,
    target_namespace: str,
    store: EngineNamespaceStore,
    probes: Sequence[RetrievalProbe],
    meaning_comparator: MeaningComparator | None = None,
    expected_records_override: Sequence[MemoryRecord] | None = None,
    deleted_ids_override: set[str] | frozenset[str] | None = None,
    require_retrieval_probes: bool = True,
    require_restart_check: bool = True,
    store_reloader: Callable[[], EngineNamespaceStore] | None = None,
    at_iso: str | None = None,
) -> VerificationReport:
    """Run independent verification on an isolated target namespace.

    Counts alone NEVER pass verification: meaning, metadata, deletions, duplicates,
    retrieval probes, cross-client isolation, and post-restart persistence are all checked.
    """
    check_iso = at_iso or now_iso()
    cmp_fn = meaning_comparator or default_meaning_comparator
    reasons: list[str] = []

    res = _run_core_checks(
        store=store,
        tenant_id=tenant_id,
        agent_id=agent_id,
        source_namespace=source_namespace,
        target_namespace=target_namespace,
        probes=probes,
        meaning_comparator=cmp_fn,
        at_iso=check_iso,
        expected_records_override=expected_records_override,
        deleted_ids_override=deleted_ids_override,
    )

    if not res["counts_match"]:
        reasons.append(f"count_mismatch:{res['source_count']}!={res['target_count']}")
    if res["missing_record_ids"]:
        reasons.append(f"missing_facts:{','.join(res['missing_record_ids'])}")
    if res["extra_record_ids"]:
        reasons.append(f"unexpected_extra_facts:{','.join(res['extra_record_ids'])}")
    if res["meaning_mismatches"]:
        ids = ",".join(m["record_id"] for m in res["meaning_mismatches"])
        reasons.append(f"meaning_mismatch:{ids}")
    if res["metadata_mismatches"]:
        ids = ",".join(m["record_id"] for m in res["metadata_mismatches"])
        reasons.append(f"metadata_mismatch:{ids}")
    if res["resurrected_deleted_ids"]:
        reasons.append(f"deleted_facts_resurrected:{','.join(res['resurrected_deleted_ids'])}")
    if res["duplicate_keys"]:
        reasons.append(f"duplicates_detected:{','.join(res['duplicate_keys'])}")
    if require_retrieval_probes and not probes:
        reasons.append("missing_retrieval_probes")
    if res["retrieval_probe_failures"]:
        pids = ",".join(f["probe_id"] for f in res["retrieval_probe_failures"])
        reasons.append(f"retrieval_probe_failed:{pids}")
    if res["cross_client_leaks"]:
        reasons.append(f"cross_client_isolation_leak:{len(res['cross_client_leaks'])}")

    # Post-restart reload check using a fresh store connection.
    restart_verified = False
    reloaded_store: EngineNamespaceStore | None = None
    try:
        if store_reloader is not None:
            reloaded_store = store_reloader()
        elif store.path != ":memory:":
            reloaded_store = EngineNamespaceStore(store.path)

        if reloaded_store is not None:
            re_res = _run_core_checks(
                store=reloaded_store,
                tenant_id=tenant_id,
                agent_id=agent_id,
                source_namespace=source_namespace,
                target_namespace=target_namespace,
                probes=probes,
                meaning_comparator=cmp_fn,
                at_iso=check_iso,
                expected_records_override=expected_records_override,
                deleted_ids_override=deleted_ids_override,
            )
            restart_ok = (
                re_res["counts_match"]
                and not re_res["missing_record_ids"]
                and not re_res["extra_record_ids"]
                and not re_res["meaning_mismatches"]
                and not re_res["metadata_mismatches"]
                and not re_res["resurrected_deleted_ids"]
                and not re_res["duplicate_keys"]
                and not re_res["retrieval_probe_failures"]
                and not re_res["cross_client_leaks"]
            )
            restart_verified = restart_ok
            if not restart_ok:
                reasons.append("post_restart_verification_failed")
        elif require_restart_check:
            reasons.append("restart_verification_unavailable")
    finally:
        if reloaded_store is not None and reloaded_store is not store:
            reloaded_store.close()

    meaning_passed = (
        not res["meaning_mismatches"]
        and not res["missing_record_ids"]
        and not res["metadata_mismatches"]
    )
    passed = len(reasons) == 0

    return VerificationReport(
        migration_id=migration_id,
        tenant_id=tenant_id,
        agent_id=agent_id,
        source_namespace=source_namespace,
        target_namespace=target_namespace,
        passed=passed,
        source_count=res["source_count"],
        target_count=res["target_count"],
        counts_match=res["counts_match"],
        meaning_checks_passed=meaning_passed,
        missing_record_ids=res["missing_record_ids"],
        extra_record_ids=res["extra_record_ids"],
        meaning_mismatches=res["meaning_mismatches"],
        metadata_mismatches=res["metadata_mismatches"],
        resurrected_deleted_ids=res["resurrected_deleted_ids"],
        duplicate_keys=res["duplicate_keys"],
        retrieval_probe_failures=res["retrieval_probe_failures"],
        cross_client_leaks=res["cross_client_leaks"],
        restart_verified=restart_verified,
        failure_reasons=tuple(reasons),
        checked_at=check_iso,
    )
