"""Offline Paths A / B / C non-degradation comparison harness.

Runs IDENTICAL synthetic native records and search results through:
  - PATH A: Mem0 Native baseline (direct engine output)
  - PATH B: Mem0 Native + Mem0NativeCommonAdapter(enable_classification=False)
  - PATH C: Mem0 Native + Mem0NativeCommonAdapter(enable_classification=True)

Reports all 13 metrics and asserts all 8 deterministic acceptance invariants.
Strictly offline (₹0, MEM0_TELEMETRY=false, network blocked).
Supports ``--use-real-mem0`` once ``app.companion.memory_v3.mem0_native`` exists.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from app.companion.memory_v3.contracts import Scope
from app.companion.memory_v3.native_adapter import (
    Mem0NativeCommonAdapter,
    Mem0NativeEngineProtocol,
)


# ---------------------------------------------------------------------------
# Deterministic offline stub implementing Mem0NativeEngineProtocol
# ---------------------------------------------------------------------------


@dataclass
class _StoredItem:
    scope: Scope
    record: dict[str, Any]
    history: list[dict[str, Any]] = field(default_factory=list)


class DeterministicMem0NativeStub:
    """Offline Mem0NativeEngine double tracking model/embed/storage ops."""

    def __init__(self, *, preloaded: Sequence[tuple[Scope, dict[str, Any]]] = ()) -> None:
        self._items: dict[str, _StoredItem] = {}
        self._order: list[str] = []
        self._seq = 0
        self.llm_calls = 0
        self.embedding_calls = 0
        self.storage_writes = 0
        for scope, record in preloaded:
            rec = copy.deepcopy(record)
            nid = rec["id"]
            self._items[nid] = _StoredItem(scope=scope, record=rec, history=[])
            self._order.append(nid)

    def reset_counters(self) -> None:
        self.llm_calls = 0
        self.embedding_calls = 0
        self.storage_writes = 0

    def snapshot_counters(self) -> dict[str, int]:
        return {
            "llm_calls": self.llm_calls,
            "embedding_calls": self.embedding_calls,
            "storage_writes": self.storage_writes,
        }

    def add_messages(
        self,
        scope: Scope,
        messages: Sequence[Mapping[str, Any]],
        *,
        metadata: Mapping[str, Any] | None = None,
        expiration_date: str | None = None,
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for msg in messages:
            if str(msg.get("role", "user")).lower() != "user":
                continue
            content = msg.get("content", "")
            if not isinstance(content, str):
                continue
            self._seq += 1
            self.storage_writes += 1
            self.embedding_calls += 1
            nid = f"mem_{self._seq:03d}"
            meta = copy.deepcopy(dict(metadata)) if metadata is not None else {}
            rec: dict[str, Any] = {
                "id": nid,
                "memory": content,
                "metadata": meta,
                "created_at": "2026-12-22T10:00:00Z",
                "updated_at": None,
                "expiration_date": expiration_date,
            }
            self._items[nid] = _StoredItem(
                scope=scope,
                record=rec,
                history=[{"event": "ADD", "memory": content, "id": nid}],
            )
            self._order.append(nid)
            results.append(copy.deepcopy(rec))
        return {"results": results}

    def _scope_matches(self, stored: Scope, target: Scope, *, user_level: bool = False) -> bool:
        if user_level:
            return (
                stored.tenant_id == target.tenant_id
                and stored.user_id == target.user_id
                and stored.namespace == target.namespace
            )
        return stored.cache_prefix() == target.cache_prefix()

    def search(
        self,
        scope: Scope,
        query: str,
        *,
        top_k: int = 20,
        threshold: float = 0.0,
        filters: Mapping[str, Any] | None = None,
        explain: bool = True,
        show_expired: bool = False,
    ) -> list[dict[str, Any]]:
        # Deterministic scoring: fixed preset score in metadata if supplied, else token overlap
        self.embedding_calls += 1
        q_tokens = {tok.lower() for tok in query.split() if tok.strip()}
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for idx, nid in enumerate(self._order):
            item = self._items[nid]
            if not self._scope_matches(item.scope, scope):
                continue
            rec = copy.deepcopy(item.record)
            preset = rec.get("_stub_score")
            if preset is not None:
                score = float(preset)
                rec.pop("_stub_score", None)
            else:
                text = str(rec.get("memory", ""))
                t_tokens = {tok.lower() for tok in text.split() if tok.strip()}
                overlap = len(q_tokens & t_tokens)
                score = round(0.5 + 0.05 * overlap - 0.001 * idx, 6)
            if score < threshold:
                continue
            rec["score"] = score
            if explain:
                rec["score_details"] = {"mode": "deterministic_stub", "score": score}
            scored.append((score, -idx, rec))
        scored.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
        return [row for _, _, row in scored[:top_k]]

    def get(self, scope: Scope, memory_id: str) -> dict[str, Any] | None:
        item = self._items.get(memory_id)
        if item is None or not self._scope_matches(item.scope, scope):
            return None
        rec = copy.deepcopy(item.record)
        rec.pop("_stub_score", None)
        return rec

    def get_all(self, scope: Scope, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Same contract as the real engine: limit=None means every memory in scope."""
        out: list[dict[str, Any]] = []
        for nid in self._order:
            item = self._items[nid]
            if self._scope_matches(item.scope, scope):
                rec = copy.deepcopy(item.record)
                rec.pop("_stub_score", None)
                out.append(rec)
                if limit is not None and len(out) >= limit:
                    break
        return out

    def update(
        self,
        scope: Scope,
        memory_id: str,
        *,
        text: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        item = self._items.get(memory_id)
        if item is None or not self._scope_matches(item.scope, scope):
            raise KeyError(f"Memory {memory_id!r} not found in scope")
        self.storage_writes += 1
        old_text = item.record.get("memory", "")
        if text is not None:
            item.record["memory"] = text
        if metadata is not None:
            item.record["metadata"] = copy.deepcopy(dict(metadata))
        item.record["updated_at"] = "2026-12-22T10:05:00Z"
        item.history.append(
            {"event": "UPDATE", "old_memory": old_text, "new_memory": item.record["memory"]}
        )
        rec = copy.deepcopy(item.record)
        rec.pop("_stub_score", None)
        return rec

    def delete(self, scope: Scope, memory_id: str) -> dict[str, Any]:
        item = self._items.get(memory_id)
        if item is None or not self._scope_matches(item.scope, scope):
            return {"deleted": False, "id": memory_id}
        self.storage_writes += 1
        self._items.pop(memory_id, None)
        self._order = [nid for nid in self._order if nid != memory_id]
        return {"deleted": True, "id": memory_id}

    def delete_scope(self, scope: Scope, *, user_level: bool = False) -> dict[str, Any]:
        to_remove = [
            nid
            for nid in self._order
            if self._scope_matches(self._items[nid].scope, scope, user_level=user_level)
        ]
        for nid in to_remove:
            self.storage_writes += 1
            self._items.pop(nid, None)
        self._order = [nid for nid in self._order if nid not in set(to_remove)]
        return {"deleted_count": len(to_remove)}

    def history(self, scope: Scope, memory_id: str) -> list[dict[str, Any]]:
        item = self._items.get(memory_id)
        if item is None or not self._scope_matches(item.scope, scope):
            return []
        return copy.deepcopy(item.history)

    def get_capabilities(self) -> dict[str, Any]:
        return {
            "name": "mem0_native_stub",
            "supports_history": True,
            "supports_expiry": True,
            "supports_explain": True,
        }


# ---------------------------------------------------------------------------
# Synthetic benchmark corpus (identical across Paths A, B, and C)
# ---------------------------------------------------------------------------


def build_synthetic_dataset() -> tuple[Scope, Scope, list[tuple[Scope, dict[str, Any]]], str]:
    target_scope = Scope(
        tenant_id="tenant-alpha",
        user_id="user-1",
        profile_id="profile-main",
        agent_id="agent-companion",
        namespace="mem0_non_deg",
    )
    other_scope = Scope(
        tenant_id="tenant-beta",
        user_id="user-1",
        profile_id="profile-main",
        agent_id="agent-companion",
        namespace="mem0_non_deg",
    )
    records: list[tuple[Scope, dict[str, Any]]] = [
        (
            target_scope,
            {
                "id": "n-001",
                "memory": "I work at Zoho as a backend engineer in Chennai",
                "metadata": {"lang": "en", "source": "chat"},
                "created_at": "2026-12-20T09:00:00Z",
                "updated_at": None,
                "expiration_date": None,
                "_stub_score": 0.95,
            },
        ),
        (
            target_scope,
            {
                "id": "n-002",
                "memory": "Inimey enna sir nu koopidadha",
                "metadata": {"lang": "ta-en", "custom_tag": "boundary"},
                "created_at": "2026-12-20T09:01:00Z",
                "updated_at": None,
                "expiration_date": None,
                "_stub_score": 0.91,
            },
        ),
        (
            target_scope,
            {
                "id": "n-003",
                "memory": "Tomorrow dentist appointment at 4pm",
                "metadata": {"lang": "en"},
                "created_at": "2026-12-20T09:02:00Z",
                "updated_at": None,
                "expiration_date": "2026-12-24",
                "_stub_score": 0.87,
            },
        ),
        (
            target_scope,
            {
                "id": "n-004",
                "memory": "I am vegetarian and please reply in Tamil with bullet points only",
                "metadata": {"lang": "en", "nested": {"k": "v"}},
                "created_at": "2026-12-20T09:03:00Z",
                "updated_at": None,
                "expiration_date": None,
                "_stub_score": 0.83,
            },
        ),
        (
            target_scope,
            {
                "id": "n-005",
                "memory": "X-42 blue lantern delta",
                "metadata": {"opaque": True},
                "created_at": None,
                "updated_at": None,
                "expiration_date": None,
                "_stub_score": 0.79,
            },
        ),
        (
            target_scope,
            {
                "id": "n-006",
                "memory": "...",
                "metadata": {},
                "created_at": None,
                "updated_at": None,
                "expiration_date": None,
                "_stub_score": 0.72,
            },
        ),
        (
            other_scope,
            {
                "id": "n-999",
                "memory": "SECRET_OTHER_TENANT_MEMORY",
                "metadata": {"tenant": "beta"},
                "created_at": "2026-12-20T09:04:00Z",
                "updated_at": None,
                "expiration_date": None,
                "_stub_score": 0.99,
            },
        ),
    ]
    return target_scope, other_scope, records, "user preferences work dentist"


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4) if text else 0


def _build_native_context_text(rows: Sequence[Mapping[str, Any]]) -> str:
    if not rows:
        return ""
    return "Memories:\n" + "\n".join(f"- {r.get('memory', '')}" for r in rows)


# ---------------------------------------------------------------------------
# Paths A / B / C runner
# ---------------------------------------------------------------------------


def run_comparison(
    *,
    engine_factory=None,
    shared_engine: Mem0NativeEngineProtocol | None = None,
) -> dict[str, Any]:
    """Run Path A (baseline), Path B (adapter, classification off), Path C (on)."""
    target_scope, other_scope, preloaded, query = build_synthetic_dataset()

    def _make_engine() -> Mem0NativeEngineProtocol:
        if shared_engine is not None:
            return shared_engine
        if engine_factory is not None:
            return engine_factory(target_scope, other_scope, preloaded)
        return DeterministicMem0NativeStub(preloaded=preloaded)

    # --- PATH A: Mem0 Native baseline ---
    eng_a = _make_engine()
    if hasattr(eng_a, "reset_counters"):
        eng_a.reset_counters()
    t0 = time.perf_counter()
    a_all = eng_a.get_all(target_scope, limit=1000)
    a_search = eng_a.search(target_scope, query, top_k=20, threshold=0.0, explain=True)
    a_ms = (time.perf_counter() - t0) * 1000.0
    a_counters = eng_a.snapshot_counters() if hasattr(eng_a, "snapshot_counters") else {"llm_calls": 0, "embedding_calls": 0, "storage_writes": 0}
    a_ctx_text = _build_native_context_text(a_search)
    a_tokens = _estimate_tokens(a_ctx_text)

    a_ids = [r["id"] for r in a_search]
    a_all_ids = [r["id"] for r in a_all]
    a_texts = {r["id"]: r["memory"] for r in a_all}
    a_metas = {r["id"]: copy.deepcopy(r.get("metadata", {})) for r in a_all}
    a_created_at = {r["id"]: r.get("created_at") for r in a_all}
    a_scores = [float(r["score"]) if r.get("score") is not None else None for r in a_search]

    unclassified_texts = ("X-42 blue lantern delta", "...")
    present_unclassified_texts = {
        txt for txt in unclassified_texts if any(txt == v for v in a_texts.values())
    }

    def _eval_adapter_path(enable_classification: bool) -> dict[str, Any]:
        eng = _make_engine()
        adapter = Mem0NativeCommonAdapter(eng, enable_classification=enable_classification)
        # Do NOT count engine's own single embed call per search as "extra" — compare delta vs Path A
        if hasattr(eng, "reset_counters"):
            eng.reset_counters()
        start = time.perf_counter()
        all_views = adapter.list_memories(target_scope, limit=1000)
        search_views = adapter.search(target_scope, query, top_k=20, threshold=0.0, explain=True)
        ctx = adapter.build_reply_context(target_scope, search_views)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        counters = eng.snapshot_counters() if hasattr(eng, "snapshot_counters") else {"llm_calls": 0, "embedding_calls": 0, "storage_writes": 0}

        ids = [v.native_id for v in search_views]
        all_ids = [v.native_id for v in all_views]
        texts = {v.native_id: v.text for v in all_views}
        metas = {v.native_id: copy.deepcopy(v.native_metadata) for v in all_views}
        scores = [v.score for v in search_views]

        unknown_fields_clean = all(
            v.source_evidence is None
            and v.history_ref is None
            and v.privacy_permissions is None
            and (a_created_at.get(v.native_id) is not None or v.observed_at is None)
            for v in all_views
        )
        retained_unclassified = {
            txt for txt in present_unclassified_texts if txt in texts.values()
        }
        cross_scope_clean = all(
            "SECRET_OTHER_TENANT_MEMORY" not in v.text for v in all_views
        ) and all(
            "SECRET_OTHER_TENANT_MEMORY" not in v.text for v in search_views
        )
        categories_summary = {
            v.native_id: {"categories": list(v.categories), "status": v.classification_status}
            for v in all_views
        }

        return {
            "stored_record_count": len(all_views),
            "native_ids": ids,
            "all_native_ids": all_ids,
            "original_text_exact_match": texts == a_texts,
            "metadata_preservation": metas == a_metas,
            "search_result_identity": set(ids) == set(a_ids),
            "ranking_order": ids == a_ids,
            "relevance_scores": scores == a_scores,
            "unclassified_retention": retained_unclassified == present_unclassified_texts,
            "extra_model_calls": counters["llm_calls"] - a_counters["llm_calls"],
            "extra_embedding_calls": counters["embedding_calls"] - a_counters["embedding_calls"],
            "extra_storage_ops": counters["storage_writes"] - a_counters["storage_writes"],
            "processing_overhead_ms": round(elapsed_ms - a_ms, 4),
            "context_token_overhead": ctx.token_estimate - a_tokens,
            "context_tokens": ctx.token_estimate,
            "elapsed_ms": round(elapsed_ms, 4),
            "unknown_fields_clean": unknown_fields_clean,
            "cross_scope_clean": cross_scope_clean,
            "categories_summary": categories_summary,
        }

    path_a = {
        "stored_record_count": len(a_all),
        "native_ids": a_ids,
        "all_native_ids": a_all_ids,
        "original_text_exact_match": True,
        "metadata_preservation": True,
        "search_result_identity": True,
        "ranking_order": True,
        "relevance_scores": True,
        "unclassified_retention": len(present_unclassified_texts) == len(unclassified_texts),
        "extra_model_calls": 0,
        "extra_embedding_calls": 0,
        "extra_storage_ops": 0,
        "processing_overhead_ms": 0.0,
        "context_token_overhead": 0,
        "context_tokens": a_tokens,
        "elapsed_ms": round(a_ms, 4),
    }
    path_b = _eval_adapter_path(enable_classification=False)
    path_c = _eval_adapter_path(enable_classification=True)

    invariants = {
        "zero_loss": (
            path_b["stored_record_count"] == path_a["stored_record_count"]
            and path_c["stored_record_count"] == path_a["stored_record_count"]
            and path_b["search_result_identity"]
            and path_c["search_result_identity"]
        ),
        "zero_rewriting": (
            path_b["original_text_exact_match"] and path_c["original_text_exact_match"]
        ),
        "zero_invented_metadata": (
            path_b["metadata_preservation"]
            and path_c["metadata_preservation"]
            and path_b["unknown_fields_clean"]
            and path_c["unknown_fields_clean"]
        ),
        "zero_ranking_change": (
            path_b["ranking_order"]
            and path_c["ranking_order"]
            and path_b["relevance_scores"]
            and path_c["relevance_scores"]
        ),
        "zero_classification_llm_calls": (
            path_b["extra_model_calls"] == 0 and path_c["extra_model_calls"] == 0
        ),
        "zero_extra_embed_calls": (
            path_b["extra_embedding_calls"] == 0 and path_c["extra_embedding_calls"] == 0
        ),
        "zero_missing_category_rejection": (
            path_a["unclassified_retention"]
            and path_b["unclassified_retention"]
            and path_c["unclassified_retention"]
        ),
        "zero_cross_scope_leakage": (
            path_b["cross_scope_clean"] and path_c["cross_scope_clean"]
        ),
    }

    return {
        "path_a_native_baseline": path_a,
        "path_b_adapter_no_classification": path_b,
        "path_c_adapter_deterministic_classification": path_c,
        "invariants": invariants,
        "all_invariants_passed": all(invariants.values()),
    }


def assert_all_invariants(report: Mapping[str, Any]) -> None:
    invariants = report["invariants"]
    failed = [name for name, ok in invariants.items() if not ok]
    if failed:
        raise AssertionError(f"Non-degradation invariants failed: {failed}")


def _build_real_mem0_engine(
    storage_dir: str,
    preloaded: Sequence[tuple[Scope, dict[str, Any]]],
) -> Mem0NativeEngineProtocol:
    import hashlib
    import math

    from app.companion.memory_v3.mem0_native import (
        Mem0NativeEngine,
        NativeEmbedderBridge,
    )
    from app.companion.memory_v3.shared.registry import EMBEDDING_DIMS

    def _hash_embed(text: str, task_type: str = "RETRIEVAL_DOCUMENT") -> list[float]:
        vec = [0.0] * EMBEDDING_DIMS
        tokens = [t.strip(".,!?;:\"'()[]{}").lower() for t in (text or "").split()] or ["__empty__"]
        for tok in tokens:
            if not tok:
                continue
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMS
            vec[idx] += 1.0 if digest[4] % 2 == 0 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    current_text: list[str] = [""]

    def _echo_llm(messages: list[dict[str, Any]], response_format: Any = None, **kwargs: Any) -> str:
        # Return the exact message text via Mem0 2.2.1's native JSON contract (strictly offline).
        return json.dumps({"memory": [{"id": "0", "text": current_text[0]}]})

    engine = Mem0NativeEngine(
        storage_dir=storage_dir,
        embedder=NativeEmbedderBridge(_hash_embed),
        llm_fn=_echo_llm,
        live_mode=False,
    )
    for scope, rec in preloaded:
        current_text[0] = rec["memory"]
        res = engine.add_messages(
            scope,
            [{"role": "user", "content": rec["memory"]}],
            metadata=rec.get("metadata"),
            expiration_date=rec.get("expiration_date"),
        )
        if res.get("native_status") != "ok" or not res.get("results"):
            raise RuntimeError(
                f"Real Mem0 ingest failed for {rec.get('id')}: status={res.get('native_status')} error={res.get('error')}"
            )
    return engine


def _format_summary(report: Mapping[str, Any]) -> str:
    lines = ["=== Mem0 Non-Degradation Comparison (Paths A / B / C) ==="]
    metrics = (
        "stored_record_count",
        "original_text_exact_match",
        "metadata_preservation",
        "search_result_identity",
        "ranking_order",
        "relevance_scores",
        "unclassified_retention",
        "extra_model_calls",
        "extra_embedding_calls",
        "extra_storage_ops",
        "processing_overhead_ms",
        "context_token_overhead",
    )
    a = report["path_a_native_baseline"]
    b = report["path_b_adapter_no_classification"]
    c = report["path_c_adapter_deterministic_classification"]
    lines.append(f"{'Metric':<30} {'Path A':<14} {'Path B':<14} {'Path C':<14}")
    lines.append("-" * 74)
    for m in metrics:
        lines.append(f"{m:<30} {str(a[m]):<14} {str(b[m]):<14} {str(c[m]):<14}")
    lines.append(f"{'native_ids_match_a':<30} {'True':<14} {str(b['native_ids'] == a['native_ids']):<14} {str(c['native_ids'] == a['native_ids']):<14}")
    lines.append("")
    lines.append("Acceptance Invariants:")
    for name, ok in report["invariants"].items():
        lines.append(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    import tempfile

    from evals.companion_memory.v3_harness import block_network

    os.environ["MEM0_TELEMETRY"] = "false"
    parser = argparse.ArgumentParser(description="Offline Mem0 Paths A/B/C non-degradation harness")
    parser.add_argument("--use-real-mem0", action="store_true", help="Use real Mem0NativeEngine instead of offline stub")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    args = parser.parse_args(argv)

    with block_network():
        if args.use_real_mem0:
            _, _, preloaded, _ = build_synthetic_dataset()
            with tempfile.TemporaryDirectory(prefix="mem0_non_deg_") as tmpdir:
                shared = _build_real_mem0_engine(tmpdir, preloaded)
                try:
                    report = run_comparison(shared_engine=shared)
                finally:
                    if hasattr(shared, "close"):
                        shared.close()
        else:
            report = run_comparison()
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(_format_summary(report))
    return 0 if report["all_invariants_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
