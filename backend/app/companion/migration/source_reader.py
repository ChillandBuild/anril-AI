"""Scoped source-memory reader for Anril Release B migration engine.

Reads strictly scoped `(tenant_id, agent_id)` source records across:
- **Card V1** (`companion_memory_facts` where `engine = 'card'`)
- **Mem0 OSS** (via an attached `EngineNamespaceStore` namespace)
- **Tombstones / suppressions state**

All rows are strictly filtered by `(tenant_id, agent_id)` inside both the backend and
the converter so one tenant's or sibling agent's memories can never leak into another's.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol, Sequence

from ..agent_config import Actor
from .copier import EngineNamespaceStore
from .planner import MemoryRecord, now_iso, parse_iso

MAX_SUPERSESSION_DEPTH = 50
_PAGE_SIZE = 1000


class CrossTenantSourceAccessError(PermissionError):
    """Raised when attempting to read migration source records across tenant boundaries."""


@dataclass(frozen=True)
class SourceSnapshot:
    """Immutable, strictly scoped snapshot of one agent's source memories."""

    tenant_id: str
    agent_id: str
    source_engine: str
    records: tuple[MemoryRecord, ...]
    tombstone_ids: frozenset[str] = frozenset()
    suppressed_ids: frozenset[str] = frozenset()
    excluded_clients: frozenset[str] = frozenset()   # people not to copy now (forget request pending)
    entities_count: int = 0
    open_clashes_count: int = 0
    source_metadata: dict[str, Any] = field(default_factory=dict)

    def to_summary(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "source_engine": self.source_engine,
            "total_source_rows": len(self.records),
            "tombstone_count": len(self.tombstone_ids),
            "suppressed_count": len(self.suppressed_ids),
            "excluded_clients_count": len(self.excluded_clients),
            "entities_count": self.entities_count,
            "open_clashes_count": self.open_clashes_count,
            "source_metadata": dict(self.source_metadata),
        }


class SourceBackend(Protocol):
    """Injectable source-memory backend contract."""

    def read_snapshot(
        self,
        tenant_id: str,
        agent_id: str,
        source_engine: str,
        *,
        at_iso: str | None = None,
    ) -> SourceSnapshot:
        ...


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _row_agent_id(row: Mapping[str, Any]) -> str | None:
    return _clean_str(row.get("companion_id") if "companion_id" in row else row.get("agent_id"))


def _row_client_id(row: Mapping[str, Any]) -> str:
    return _clean_str(row.get("end_user_id") if "end_user_id" in row else row.get("client_id")) or ""


def _extract_source_links(row: Mapping[str, Any]) -> tuple[str, ...]:
    raw_links = row.get("source_links")
    if raw_links:
        if isinstance(raw_links, str):
            return (raw_links,)
        return tuple(str(s) for s in raw_links if str(s).strip())
    msg_id = _clean_str(row.get("source_message_id"))
    return (msg_id,) if msg_id else ()


def _extract_confidence(row: Mapping[str, Any], certainty: str) -> float:
    raw = row.get("confidence")
    if raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    if certainty == "unsure":
        return 0.5
    return 1.0


def _extract_history(row: Mapping[str, Any], chain_history: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], ...]:
    items: list[dict[str, Any]] = []
    if chain_history:
        items.extend(chain_history)
    raw_hist = row.get("history")
    if raw_hist:
        for h in raw_hist:
            if isinstance(h, Mapping):
                items.append(dict(h))
    return tuple(items)


def _extract_expires_at(row: Mapping[str, Any], status: str) -> str | None:
    explicit = _clean_str(row.get("expires_at"))
    if explicit:
        return explicit
    valid_to = _clean_str(row.get("valid_to"))
    if valid_to:
        return valid_to
    if status == "closed":
        # A closed fact without valid_to is no longer active; stamp expiry at its update time.
        return _clean_str(row.get("superseded_at")) or _clean_str(row.get("updated_at")) or _clean_str(row.get("created_at"))
    return None


def _build_metadata(
    row: Mapping[str, Any],
    *,
    source_engine: str,
    entity: Mapping[str, Any] | None = None,
    clash_infos: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if isinstance(row.get("metadata"), Mapping):
        meta.update(dict(row["metadata"]))
    meta["source_engine"] = source_engine
    for key in ("section", "slot", "quote", "status", "version", "importance", "asked_at", "superseded_at", "supersedes"):
        if row.get(key) is not None:
            meta[key] = row[key]
    if entity is not None:
        meta["entity"] = {
            "id": entity.get("id"),
            "kind": entity.get("kind"),
            "name": entity.get("name"),
            "relation": entity.get("relation"),
            "aliases": list(entity.get("aliases") or ()),
        }
    if clash_infos:
        meta["clashes"] = [dict(c) for c in clash_infos]
    return meta


def _row_to_memory_record(
    row: Mapping[str, Any],
    *,
    tenant_id: str,
    agent_id: str,
    source_engine: str,
    tombstone_ids: frozenset[str],
    suppressed_ids: frozenset[str],
    entity: Mapping[str, Any] | None = None,
    chain_history: list[dict[str, Any]] | None = None,
    clash_infos: list[dict[str, Any]] | None = None,
    default_conflict_group: str | None = None,
    at_iso: str,
) -> MemoryRecord:
    record_id = _clean_str(row.get("id") if "id" in row else row.get("record_id"))
    if not record_id:
        raise ValueError("Source memory row is missing 'id' / 'record_id'")
    client_id = _row_client_id(row)
    status = str(row.get("status") or "active").strip().lower()

    certainty = _clean_str(row.get("certainty")) or "stated"
    confidence = _extract_confidence(row, certainty)

    created_at = _clean_str(row.get("created_at"))
    observation_at = _clean_str(row.get("observation_at")) or created_at
    effective_at = _clean_str(row.get("effective_at")) or _clean_str(row.get("valid_from")) or created_at
    expires_at = _extract_expires_at(row, status)
    updated_at = _clean_str(row.get("updated_at")) or observation_at or at_iso

    slot = _clean_str(row.get("slot")) or _clean_str(row.get("canonical_key"))
    canonical_key = slot

    deleted = (
        bool(row.get("deleted", False))
        or status in ("deleted", "forgotten")
        or record_id in tombstone_ids
    )
    suppressed = (
        bool(row.get("suppressed", False))
        or status == "suppressed"
        or record_id in suppressed_ids
    )
    consent_scope = _clean_str(row.get("consent_scope")) or "long_term_memory"
    category = _clean_str(row.get("category")) or _clean_str(row.get("section")) or "semantic"
    conflict_group = _clean_str(row.get("conflict_group")) or default_conflict_group
    reworded_from = _clean_str(row.get("reworded_from"))

    emb_raw = row.get("embedding")
    embedding = tuple(float(x) for x in emb_raw) if emb_raw is not None else None

    return MemoryRecord(
        record_id=record_id,
        tenant_id=tenant_id,
        agent_id=agent_id,
        client_id=client_id,
        text=str(row.get("text") or ""),
        category=category,
        canonical_key=canonical_key,
        observation_at=observation_at,
        effective_at=effective_at,
        expires_at=expires_at,
        confidence=confidence,
        certainty=certainty,
        consent_scope=consent_scope,
        history=_extract_history(row, chain_history),
        source_links=_extract_source_links(row),
        deleted=deleted,
        suppressed=suppressed,
        reworded_from=reworded_from,
        conflict_group=conflict_group,
        embedding=embedding,
        metadata=_build_metadata(row, source_engine=source_engine, entity=entity, clash_infos=clash_infos),
        updated_at=updated_at,
    )


def _filter_scoped_rows(
    rows: Sequence[Mapping[str, Any]],
    tenant_id: str,
    agent_id: str,
    *,
    expected_engine: str | None = None,
) -> tuple[list[Mapping[str, Any]], int]:
    scoped: list[Mapping[str, Any]] = []
    filtered_out = 0
    for row in rows:
        row_tid = _clean_str(row.get("tenant_id"))
        row_aid = _row_agent_id(row)
        if row_tid != tenant_id or row_aid != agent_id:
            filtered_out += 1
            continue
        if expected_engine is not None:
            row_engine = _clean_str(row.get("engine"))
            if row_engine is not None and row_engine != expected_engine:
                continue
        scoped.append(row)
    return scoped, filtered_out


def card_v1_rows_to_records(
    tenant_id: str,
    agent_id: str,
    fact_rows: Sequence[Mapping[str, Any]],
    *,
    tombstone_ids: frozenset[str] | set[str] = frozenset(),
    suppressed_ids: frozenset[str] | set[str] = frozenset(),
    at_iso: str | None = None,
) -> tuple[tuple[MemoryRecord, ...], int]:
    """Convert raw Card V1 `companion_memory_facts` rows into scoped `MemoryRecord` objects."""
    check_iso = at_iso or now_iso()
    scoped_rows, filtered_out = _filter_scoped_rows(
        fact_rows, tenant_id, agent_id, expected_engine="card"
    )
    tomb_set = frozenset(tombstone_ids)
    sup_set = frozenset(suppressed_ids)

    records = [
        _row_to_memory_record(
            row,
            tenant_id=tenant_id,
            agent_id=agent_id,
            source_engine="card",
            tombstone_ids=tomb_set,
            suppressed_ids=sup_set,
            at_iso=check_iso,
        )
        for row in scoped_rows
    ]
    records.sort(key=lambda r: r.record_id)
    return tuple(records), filtered_out


def _fetch_paged_scoped(
    db: Any,
    table_name: str,
    tenant_id: str,
    agent_id: str,
    *,
    extra_eq: Sequence[tuple[str, Any]] = (),
    order_by: str | None = "created_at",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        q = (
            db.table(table_name)
            .select("*")
            .eq("tenant_id", tenant_id)
            .eq("companion_id", agent_id)
        )
        for col, val in extra_eq:
            q = q.eq(col, val)
        if order_by:
            q = q.order(order_by)
        page = q.range(offset, offset + _PAGE_SIZE - 1).execute().data or []
        rows.extend(page)
        if len(page) < _PAGE_SIZE:
            break
        offset += _PAGE_SIZE
    return rows


class DefaultCompanionSourceBackend:
    """Reads real scoped tenant/agent records through Anril's companion tables.

    Strictly filters every query by `(tenant_id, companion_id)` (no engine column exists on the live facts table).
    For the `mem0_oss` source engine, reads from the provided `EngineNamespaceStore`.
    """

    def __init__(
        self,
        *,
        supabase_factory: Callable[[], Any] | None = None,
        namespace_store: EngineNamespaceStore | None = None,
        namespace_resolver: Callable[[str, str, str], str] | None = None,
    ) -> None:
        self._supabase_factory = supabase_factory
        self._namespace_store = namespace_store
        self._namespace_resolver = namespace_resolver

    def _db(self) -> Any:
        if self._supabase_factory is not None:
            return self._supabase_factory()
        from .. import store as companion_store

        return companion_store.get_supabase()

    def read_snapshot(
        self,
        tenant_id: str,
        agent_id: str,
        source_engine: str,
        *,
        at_iso: str | None = None,
    ) -> SourceSnapshot:
        if not tenant_id or not agent_id:
            raise ValueError("tenant_id and agent_id are required")
        check_iso = at_iso or now_iso()

        if source_engine == "mem0_oss":
            if self._namespace_store is None:
                return SourceSnapshot(
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    source_engine=source_engine,
                    records=(),
                    source_metadata={"backend": "default_companion", "namespace_store_attached": False},
                )
            ns = (
                self._namespace_resolver(tenant_id, agent_id, source_engine)
                if self._namespace_resolver is not None
                else f"source_{source_engine}_{tenant_id}_{agent_id}"
            )
            recs = self._namespace_store.list_records(
                ns, tenant_id, agent_id, include_excluded=True, at_iso=check_iso
            )
            tombs = frozenset(self._namespace_store.list_tombstones(ns, tenant_id, agent_id).keys())
            sup_ids = frozenset(r.record_id for r in recs if r.suppressed)
            return SourceSnapshot(
                tenant_id=tenant_id,
                agent_id=agent_id,
                source_engine=source_engine,
                records=tuple(recs),
                tombstone_ids=tombs,
                suppressed_ids=sup_ids,
                source_metadata={"backend": "namespace_store", "source_namespace": ns},
            )

        if source_engine != "card":
            raise ValueError(f"Unsupported source_engine for DefaultCompanionSourceBackend: {source_engine!r}")

        db = self._db()
        fact_rows = _fetch_paged_scoped(
            db,
            "companion_memory_facts",
            tenant_id,
            agent_id,
            order_by="created_at",
        )
        state_rows = _fetch_paged_scoped(
            db,
            "companion_memory_state",
            tenant_id,
            agent_id,
            order_by=None,
        )
        forget_pending_clients = sorted({
            str(r.get("end_user_id"))
            for r in state_rows
            if r.get("tenant_id") == tenant_id
            and _row_agent_id(r) == agent_id
            and r.get("forget_pending")
            and r.get("end_user_id")
        })

        tombstone_ids: set[str] = set()
        if self._namespace_store is not None:
            ns = (
                self._namespace_resolver(tenant_id, agent_id, source_engine)
                if self._namespace_resolver is not None
                else f"source_{source_engine}_{tenant_id}_{agent_id}"
            )
            tombstone_ids.update(self._namespace_store.list_tombstones(ns, tenant_id, agent_id).keys())

        records, filtered_out = card_v1_rows_to_records(
            tenant_id,
            agent_id,
            fact_rows,
            tombstone_ids=tombstone_ids,
            at_iso=check_iso,
        )
        sup_ids = frozenset(r.record_id for r in records if r.suppressed)
        all_tombs = frozenset(tombstone_ids | {r.record_id for r in records if r.deleted})
        return SourceSnapshot(
            tenant_id=tenant_id,
            agent_id=agent_id,
            source_engine=source_engine,
            records=records,
            tombstone_ids=all_tombs,
            suppressed_ids=sup_ids,
            source_metadata={
                "backend": "default_companion",
                "raw_fact_rows": len(fact_rows),
                "filtered_cross_scope_count": filtered_out,
                "forget_pending_clients": forget_pending_clients,
            },
        )


class InMemorySourceBackend:
    """Thread-safe deterministic offline source backend supporting Card V1 and engine records."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._card_v1_rows: list[dict[str, Any]] = []
        self._records: dict[tuple[str, str, str], dict[str, MemoryRecord]] = {}
        self._tombstones: dict[tuple[str, str], set[str]] = {}
        self._suppressed: dict[tuple[str, str], set[str]] = {}

    def seed_card_v1(self, rows: Sequence[Mapping[str, Any]]) -> None:
        with self._lock:
            for row in rows:
                d = dict(row)
                d.setdefault("engine", "card")
                self._card_v1_rows.append(d)

    def upsert_card_v1_row(self, row: Mapping[str, Any]) -> None:
        with self._lock:
            d = dict(row)
            d.setdefault("engine", "card")
            rid = _clean_str(d.get("id") if "id" in d else d.get("record_id"))
            tid = _clean_str(d.get("tenant_id"))
            aid = _row_agent_id(d)
            self._card_v1_rows = [
                r
                for r in self._card_v1_rows
                if not (
                    _clean_str(r.get("id") if "id" in r else r.get("record_id")) == rid
                    and _clean_str(r.get("tenant_id")) == tid
                    and _row_agent_id(r) == aid
                )
            ]
            self._card_v1_rows.append(d)

    def seed_records(self, source_engine: str, records: Sequence[MemoryRecord]) -> None:
        with self._lock:
            for rec in records:
                key = (rec.tenant_id, rec.agent_id, source_engine)
                self._records.setdefault(key, {})[rec.record_id] = rec

    def mark_deleted(self, tenant_id: str, agent_id: str, record_id: str) -> None:
        with self._lock:
            self._tombstones.setdefault((tenant_id, agent_id), set()).add(record_id)

    def mark_suppressed(self, tenant_id: str, agent_id: str, record_id: str) -> None:
        with self._lock:
            self._suppressed.setdefault((tenant_id, agent_id), set()).add(record_id)

    def read_snapshot(
        self,
        tenant_id: str,
        agent_id: str,
        source_engine: str,
        *,
        at_iso: str | None = None,
    ) -> SourceSnapshot:
        check_iso = at_iso or now_iso()
        with self._lock:
            scope = (tenant_id, agent_id)
            tomb_set = frozenset(self._tombstones.get(scope, ()))
            sup_set = frozenset(self._suppressed.get(scope, ()))

            if source_engine == "card":
                records, filtered_out = card_v1_rows_to_records(
                    tenant_id,
                    agent_id,
                    self._card_v1_rows,
                    tombstone_ids=tomb_set,
                    suppressed_ids=sup_set,
                    at_iso=check_iso,
                )
                return SourceSnapshot(
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    source_engine=source_engine,
                    records=records,
                    tombstone_ids=frozenset(tomb_set | {r.record_id for r in records if r.deleted}),
                    suppressed_ids=frozenset(sup_set | {r.record_id for r in records if r.suppressed}),
                    source_metadata={
                        "backend": "in_memory",
                        "filtered_cross_scope_count": filtered_out,
                    },
                )


            raw_recs = list(self._records.get((tenant_id, agent_id, source_engine), {}).values())
            adjusted: list[MemoryRecord] = []
            filtered_out = 0
            for rec in raw_recs:
                if rec.tenant_id != tenant_id or rec.agent_id != agent_id:
                    filtered_out += 1
                    continue
                adjusted.append(
                    MemoryRecord(
                        **{
                            **rec.to_dict(),
                            "history": rec.history,
                            "source_links": rec.source_links,
                            "embedding": rec.embedding,
                            "deleted": rec.deleted or rec.record_id in tomb_set,
                            "suppressed": rec.suppressed or rec.record_id in sup_set,
                        }
                    )
                )
            adjusted.sort(key=lambda r: r.record_id)
            return SourceSnapshot(
                tenant_id=tenant_id,
                agent_id=agent_id,
                source_engine=source_engine,
                records=tuple(adjusted),
                tombstone_ids=frozenset(tomb_set | {r.record_id for r in adjusted if r.deleted}),
                suppressed_ids=frozenset(sup_set | {r.record_id for r in adjusted if r.suppressed}),
                source_metadata={
                    "backend": "in_memory",
                    "filtered_cross_scope_count": filtered_out,
                },
            )


class ReviewedSourceBackend:
    """SourceBackend reading ONLY independently reviewed chat-derived datasets.

    Strictly forbids Card V1 (`card` / `card_v1` / `companion_memory_facts`) and enforces
    `(tenant_id, agent_id)` isolation, checksum verification, and `ForgettingStore` checks.
    """

    def __init__(
        self,
        dataset: Any = None,
        *,
        dataset_path: str | Any | None = None,
        manifest_path: str | Any | None = None,
        expected_sha256: str | None = None,
        cutoff_at: str | None = None,
        excluded_clients: Sequence[str] = (),
        forgetting_store: Any = None,
    ) -> None:
        self._datasets: dict[tuple[str, str], Any] = {}
        self._dataset_path = dataset_path
        self._manifest_path = manifest_path
        self._expected_sha256 = expected_sha256
        self._cutoff_at = cutoff_at
        self._excluded_clients = frozenset(str(c) for c in excluded_clients if c)
        self._forgetting_store = forgetting_store
        if dataset is not None:
            self.register_dataset(dataset)

    def register_dataset(self, dataset: Any) -> None:
        from .reviewed_import import ReviewedDataset
        if not isinstance(dataset, ReviewedDataset):
            raise TypeError(f"Expected ReviewedDataset, got {type(dataset).__name__}")
        self._datasets[(dataset.tenant_id, dataset.agent_id)] = dataset

    def _resolve_dataset(self, tenant_id: str, agent_id: str):
        from .reviewed_import import ReviewedDataset, load_reviewed_dataset
        key = (tenant_id, agent_id)
        if key in self._datasets:
            return self._datasets[key]
        if self._datasets and self._dataset_path is None:
            raise CrossTenantSourceAccessError(
                f"No reviewed dataset registered for ({tenant_id!r}, {agent_id!r})"
            )
        if self._dataset_path is not None:
            ds = load_reviewed_dataset(
                self._dataset_path,
                tenant_id=tenant_id,
                agent_id=agent_id,
                cutoff_at=self._cutoff_at,
                manifest_path=self._manifest_path,
                expected_sha256=self._expected_sha256,
            )
            if isinstance(ds, ReviewedDataset):
                return ds
        raise ValueError(f"No reviewed dataset configured for ({tenant_id!r}, {agent_id!r})")

    def read_snapshot(
        self,
        tenant_id: str,
        agent_id: str,
        source_engine: str,
        *,
        at_iso: str | None = None,
    ) -> SourceSnapshot:
        from ..memory_v3.memory_rules import SAID_AT_KEY, SLOT_KEY
        from .reviewed_import import (
            CARD_V1_FORBIDDEN_ENGINES,
            REVIEWED_SOURCE_KIND,
            CardV1SourceForbiddenError,
            parse_aware_iso,
        )

        if not tenant_id or not agent_id:
            raise ValueError("tenant_id and agent_id are required")
        norm_engine = str(source_engine or "").strip().lower()
        if norm_engine in CARD_V1_FORBIDDEN_ENGINES:
            raise CardV1SourceForbiddenError(
                f"ReviewedSourceBackend forbids Card V1 source_engine={source_engine!r}"
            )
        if norm_engine not in (REVIEWED_SOURCE_KIND, "reviewed"):
            raise ValueError(f"Unsupported source_engine for ReviewedSourceBackend: {source_engine!r}")

        dataset = self._resolve_dataset(tenant_id, agent_id)
        if dataset.tenant_id != tenant_id or dataset.agent_id != agent_id:
            raise CrossTenantSourceAccessError(
                f"Reviewed dataset scope ({dataset.tenant_id!r}, {dataset.agent_id!r}) violates ({tenant_id!r}, {agent_id!r})"
            )

        check_iso = at_iso or now_iso()
        records: list[MemoryRecord] = []
        tombstones: set[str] = set()
        excluded = set(self._excluded_clients)

        for row in dataset.accepted:
            if row.tenant_id != tenant_id or row.agent_id != agent_id:
                raise CrossTenantSourceAccessError("Cross-scope row encountered in reviewed dataset")
            said_dt = parse_aware_iso(row.said_at, field_name="said_at")
            deleted = False
            if self._forgetting_store is not None:
                decision = self._forgetting_store.is_blocked(
                    tenant_id,
                    row.end_user_id,
                    source="import",
                    text=row.text,
                    target_id=row.memory_id,
                    item_timestamp=said_dt,
                )
                if decision.blocked:
                    deleted = True
                    tombstones.add(row.memory_id)
                    if decision.action_kind == "erase_all":
                        excluded.add(row.end_user_id)
                else:
                    cutoff = self._forgetting_store.memory_write_cutoff(tenant_id, agent_id, row.end_user_id)
                    if cutoff is not None and said_dt.timestamp() <= cutoff:
                        deleted = True
                        tombstones.add(row.memory_id)

            meta: dict[str, Any] = dict(row.metadata)
            meta.update({
                "source_engine": REVIEWED_SOURCE_KIND,
                "migration_origin": REVIEWED_SOURCE_KIND,
                "created_at": row.said_at,
                SAID_AT_KEY: row.said_at,
                "source_exchange_id": row.source_exchange_id,
            })
            if row.slot is not None:
                meta[SLOT_KEY] = row.slot
                meta["slot"] = row.slot
            if row.source_quote_hash is not None:
                meta["source_quote_hash"] = row.source_quote_hash
            if row.reviewed_by is not None:
                meta["reviewed_by"] = row.reviewed_by

            records.append(
                MemoryRecord(
                    record_id=row.memory_id,
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    client_id=row.end_user_id,
                    text=row.text,
                    category=row.category,
                    canonical_key=row.slot,
                    observation_at=row.said_at,
                    effective_at=row.said_at,
                    expires_at=row.expires_at,
                    source_links=(row.source_exchange_id,),
                    deleted=deleted,
                    metadata=meta,
                    updated_at=row.said_at or check_iso,
                )
            )

        records.sort(key=lambda r: r.record_id)
        return SourceSnapshot(
            tenant_id=tenant_id,
            agent_id=agent_id,
            source_engine=REVIEWED_SOURCE_KIND,
            records=tuple(records),
            tombstone_ids=frozenset(tombstones),
            excluded_clients=frozenset(excluded),
            source_metadata={
                "backend": "reviewed_source",
                "migration_origin": REVIEWED_SOURCE_KIND,
                "cutoff_at": dataset.cutoff_at,
                "dataset_sha256": dataset.sha256,
                "accepted_count": len(dataset.accepted),
                "excluded_ambiguous_count": len(dataset.excluded_ambiguous),
                "forget_pending_clients": [],
            },
        )


def read_source_snapshot(
    backend: SourceBackend,
    tenant_id: str,
    agent_id: str,
    source_engine: str,
    *,
    actor: Actor | None = None,
    at_iso: str | None = None,
) -> SourceSnapshot:
    """Authorized, strictly scoped entry point for reading an agent's source memories."""
    if actor is not None and not actor.can_access_tenant(tenant_id):
        raise CrossTenantSourceAccessError(
            f"Actor {actor.user_id!r} is not authorized to read source memories for tenant {tenant_id!r}"
        )
    snap = backend.read_snapshot(tenant_id, agent_id, source_engine, at_iso=at_iso)

    # Defense-in-depth: guarantee zero cross-tenant or cross-agent rows even with custom backends.
    safe_records = tuple(
        r for r in snap.records if r.tenant_id == tenant_id and r.agent_id == agent_id
    )
    dropped = len(snap.records) - len(safe_records)
    if dropped == 0 and snap.tenant_id == tenant_id and snap.agent_id == agent_id:
        return snap
    meta = dict(snap.source_metadata)
    meta["filtered_cross_scope_count"] = int(meta.get("filtered_cross_scope_count", 0)) + dropped
    return SourceSnapshot(
        tenant_id=tenant_id,
        agent_id=agent_id,
        source_engine=source_engine,
        records=safe_records,
        tombstone_ids=snap.tombstone_ids,
        suppressed_ids=snap.suppressed_ids,
        excluded_clients=snap.excluded_clients,
        entities_count=snap.entities_count,
        open_clashes_count=snap.open_clashes_count,
        source_metadata=meta,
    )


def has_record_changed(old: MemoryRecord, new: MemoryRecord) -> bool:
    """Compare two versions of the same record for live delta detection."""
    old_upd = parse_iso(old.updated_at)
    new_upd = parse_iso(new.updated_at)
    newer_ts = (
        new_upd > old_upd
        if (old_upd is not None and new_upd is not None)
        else new.updated_at > old.updated_at
    )
    return (
        old.text != new.text
        or old.observation_at != new.observation_at
        or old.effective_at != new.effective_at
        or old.expires_at != new.expires_at
        or abs(old.confidence - new.confidence) > 1e-6
        or old.certainty != new.certainty
        or old.consent_scope != new.consent_scope
        or old.suppressed != new.suppressed
        or old.deleted != new.deleted
        or len(new.history) > len(old.history)
        or newer_ts
    )
