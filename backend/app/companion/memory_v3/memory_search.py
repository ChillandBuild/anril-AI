"""Scoped hybrid keyword + vector search for Anril Agents (memory_v3).

Offline only (₹0 spend):
- Uses a deterministic hash-bag `LocalFakeEmbedder` handling English, Tamil (including
  Unicode combining vowel marks), and Tanglish tokens + character 3-grams.
- Combines keyword overlap and cosine similarity, filters strictly by `Scope`,
  `subject`, `entity_id`, `kinds`, time/expiry, `sensitivity`, and `status`.
- Excludes `DELETED`, `EXPIRED`, `SUPERSEDED` always; excludes `TENTATIVE` unless
  explicitly requested; excludes `RESTRICTED_SAFETY` from normal similarity search.
- Urgent safety retrieval (`get_urgent_safety_context`) bypasses similarity completely.
- Assembles selected candidates in CHRONOLOGICAL order within `token_budget`, preserves
  `recent_unsaved` turns, and attaches `source_message_id` + `reason` to every candidate.
- Registers directly with `LocalMemoryStore` so writes/updates/forgets/rebuilds immediately
  purge vectors, keyword docs, and scoped query cache entries.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from app.companion.memory_v3.contracts import (
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    RetrievalCandidate,
    RetrievalResult,
    Scope,
    Sensitivity,
    utcnow,
)
from app.companion.memory_v3.memory_store import (
    IndexSyncReport,
    LocalMemoryStore,
    ensure_utc,
    require_scope,
)

# Small deterministic offline synonym/transliteration bridge (Tamil / Tanglish / English).
_BRIDGE_GROUPS: tuple[tuple[str, ...], ...] = (
    ("home", "house", "veedu", "veetla", "வீடு", "வீட்டில்"),
    ("city", "town", "oor", "ooru", "ஊர்", "ஊரில்"),
    ("daughter", "magal", "ponnu", "மகள்", "பொண்ணு"),
    ("son", "magan", "paiyan", "மகன்", "பையன்"),
    ("mother", "mom", "amma", "அம்மா", "தாய்"),
    ("father", "dad", "appa", "அப்பா", "தந்தை"),
    ("work", "job", "office", "velai", "வேலை", "அலுவலகம்"),
    ("name", "peyar", "peru", "பெயர்", "பேர்"),
    ("marriage", "wedding", "kalyanam", "திருமணம்", "கல்யாணம்"),
    ("like", "love", "prefer", "pidikkum", "பிடிக்கும்"),
    ("dislike", "hate", "pidikkathu", "பிடிக்காது"),
    ("birthday", "piranthanal", "பிறந்தநாள்"),
    ("exam", "test", "paritchai", "தேர்வு"),
    ("doctor", "hospital", "maruthuvar", "மருத்துவர்", "மருத்துவமனை"),
    ("allergy", "allergic", "ovvamai", "ஒவ்வாமை"),
)

_TOKEN_TO_CONCEPT: dict[str, str] = {}
for _idx, _group in enumerate(_BRIDGE_GROUPS):
    _concept = f"__c{_idx}"
    for _tok in _group:
        _TOKEN_TO_CONCEPT[unicodedata.normalize("NFC", _tok).casefold()] = _concept


def _normalize_unicode(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def tokenize_multilingual(text: str) -> list[str]:
    """Tokenize English, Tamil (preserving combining vowel marks), and Tanglish cleanly."""
    norm = _normalize_unicode(text)
    tokens: list[str] = []
    buf: list[str] = []
    for ch in norm:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "M", "N"):
            buf.append(ch)
        elif ch == "'" and buf:
            buf.append(ch)
        else:
            if buf:
                tok = "".join(buf).strip("'")
                if tok:
                    tokens.append(tok)
                buf.clear()
    if buf:
        tok = "".join(buf).strip("'")
        if tok:
            tokens.append(tok)
    return tokens


def _expand_concepts(tokens: list[str]) -> set[str]:
    out = set(tokens)
    for tok in tokens:
        concept = _TOKEN_TO_CONCEPT.get(tok)
        if concept is not None:
            out.add(concept)
    return out


def _char_ngrams(text: str, n: int = 3) -> set[str]:
    cleaned = "".join(ch for ch in _normalize_unicode(text) if unicodedata.category(ch)[0] in ("L", "M", "N", "Z"))
    collapsed = " ".join(cleaned.split())
    if len(collapsed) < n:
        return {collapsed} if collapsed else set()
    return {collapsed[i : i + n] for i in range(len(collapsed) - n + 1)}


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


# ---------------------------------------------------------------------------
# Embedder Protocol & Local Deterministic Fake Embedder
# ---------------------------------------------------------------------------


@runtime_checkable
class Embedder(Protocol):
    dimensions: int

    def embed(self, text: str) -> list[float]: ...

    def embed_batch(self, texts: list[str]) -> list[list[float]]: ...


class LocalFakeEmbedder:
    """Deterministic zero-network hash-bag embedder for English, Tamil, and Tanglish."""

    def __init__(self, dimensions: int = 128) -> None:
        if dimensions < 8:
            raise ValueError("dimensions must be >= 8")
        self.dimensions = dimensions

    def _add_feature(self, vec: list[float], feature: str, weight: float) -> None:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % self.dimensions
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        tokens = tokenize_multilingual(text)
        if not tokens:
            return vec

        for tok in tokens:
            self._add_feature(vec, f"t:{tok}", 2.0)
            concept = _TOKEN_TO_CONCEPT.get(tok)
            if concept is not None:
                self._add_feature(vec, f"c:{concept}", 2.5)
        for gram in _char_ngrams(" ".join(tokens), 3):
            self._add_feature(vec, f"g:{gram}", 0.5)

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [v / norm for v in vec]
        return vec

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


# ---------------------------------------------------------------------------
# HybridMemorySearch
# ---------------------------------------------------------------------------


@dataclass
class _KeywordDoc:
    record_id: str
    norm_text: str
    tokens: set[str]
    concepts: set[str]
    ngrams: set[str]


def _make_doc(record: MemoryRecord) -> _KeywordDoc:
    parts = [record.value]
    if record.subject:
        parts.append(record.subject)
    if record.relationship:
        parts.append(record.relationship)
    if record.slot:
        parts.append(record.slot.replace("_", " "))
    combined = " ".join(parts)
    tokens = tokenize_multilingual(combined)
    return _KeywordDoc(
        record_id=record.id,
        norm_text=_normalize_unicode(combined),
        tokens=set(tokens),
        concepts=_expand_concepts(tokens),
        ngrams=_char_ngrams(combined, 3),
    )


class HybridMemorySearch:
    """Scoped hybrid keyword + vector memory retriever attached to `LocalMemoryStore`."""

    def __init__(
        self,
        store: LocalMemoryStore,
        embedder: Embedder | None = None,
        *,
        keyword_weight: float = 0.55,
        vector_weight: float = 0.45,
        importance_weight: float = 0.2,
        freshness_weight: float = 0.1,
        freshness_half_life_days: float = 30.0,
        min_relevance: float = 0.08,
    ) -> None:
        self.store = store
        self.embedder: Embedder = embedder or LocalFakeEmbedder()
        self.keyword_weight = keyword_weight
        self.vector_weight = vector_weight
        self.importance_weight = importance_weight
        self.freshness_weight = freshness_weight
        self.freshness_half_life_days = max(1.0, freshness_half_life_days)
        self.min_relevance = min_relevance

        self._lock = threading.RLock()
        self._vectors: dict[str, dict[str, list[float]]] = {}
        self._docs: dict[str, dict[str, _KeywordDoc]] = {}
        self._cache: dict[str, dict[str, RetrievalResult]] = {}

        # Attach observer hook so store writes/forgets/rebuilds stay synced
        self.store.register_index_hook(self)

    def _index_record_locked(self, prefix: str, record: MemoryRecord) -> None:
        if record.status in (MemoryStatus.DELETED, MemoryStatus.EXPIRED, MemoryStatus.SUPERSEDED):
            self._vectors.get(prefix, {}).pop(record.id, None)
            self._docs.get(prefix, {}).pop(record.id, None)
            return
        doc = _make_doc(record)
        vec = self.embedder.embed(doc.norm_text)
        self._docs.setdefault(prefix, {})[record.id] = doc
        self._vectors.setdefault(prefix, {})[record.id] = vec

    def _invalidate_cache_locked(self, prefix: str) -> int:
        bucket = self._cache.pop(prefix, None)
        return len(bucket) if bucket else 0

    # -- StoreIndexHook implementation --

    def on_upsert(self, scope: Scope, record: MemoryRecord, tombstone_token: int) -> None:
        prefix = require_scope(scope).cache_prefix()
        with self._lock:
            self._index_record_locked(prefix, record)
            self._invalidate_cache_locked(prefix)

    def on_remove(self, scope: Scope, record_ids: tuple[str, ...], tombstone_token: int) -> IndexSyncReport:
        prefix = require_scope(scope).cache_prefix()
        purged_v = 0
        purged_k = 0
        with self._lock:
            vecs = self._vectors.get(prefix, {})
            docs = self._docs.get(prefix, {})
            for rid in record_ids:
                if vecs.pop(rid, None) is not None:
                    purged_v += 1
                if docs.pop(rid, None) is not None:
                    purged_k += 1
            purged_c = self._invalidate_cache_locked(prefix)
        return IndexSyncReport(purged_vectors=purged_v, purged_keyword_docs=purged_k, purged_cache_keys=purged_c)

    def on_forget(
        self,
        scope: Scope,
        record_ids: tuple[str, ...],
        *,
        all_for_scope: bool,
        tombstone_token: int,
    ) -> IndexSyncReport:
        prefix = require_scope(scope).cache_prefix()
        with self._lock:
            if all_for_scope:
                purged_v = len(self._vectors.pop(prefix, {}))
                purged_k = len(self._docs.pop(prefix, {}))
            else:
                vecs = self._vectors.get(prefix, {})
                docs = self._docs.get(prefix, {})
                purged_v = 0
                purged_k = 0
                for rid in record_ids:
                    if vecs.pop(rid, None) is not None:
                        purged_v += 1
                    if docs.pop(rid, None) is not None:
                        purged_k += 1
            purged_c = self._invalidate_cache_locked(prefix)
        return IndexSyncReport(purged_vectors=purged_v, purged_keyword_docs=purged_k, purged_cache_keys=purged_c)

    def on_rebuild(
        self,
        scope: Scope,
        eligible_records: list[MemoryRecord],
        tombstone_token: int,
    ) -> IndexSyncReport:
        prefix = require_scope(scope).cache_prefix()
        with self._lock:
            self._vectors[prefix] = {}
            self._docs[prefix] = {}
            for rec in eligible_records:
                self._index_record_locked(prefix, rec)
            purged_c = self._invalidate_cache_locked(prefix)
        return IndexSyncReport(purged_cache_keys=purged_c)

    # -- inspection helpers --

    def index_stats(self, scope: Scope) -> dict[str, int]:
        prefix = require_scope(scope).cache_prefix()
        with self._lock:
            return {
                "vectors": len(self._vectors.get(prefix, {})),
                "keyword_docs": len(self._docs.get(prefix, {})),
                "cached_queries": len(self._cache.get(prefix, {})),
            }

    def clear_cache(self, scope: Scope) -> int:
        prefix = require_scope(scope).cache_prefix()
        with self._lock:
            return self._invalidate_cache_locked(prefix)

    # -- urgent safety bypass --

    def get_urgent_safety_context(
        self,
        scope: Scope,
        *,
        now: datetime | None = None,
    ) -> tuple[RetrievalCandidate, ...]:
        """Always bypass similarity search and query cache for urgent safety records."""
        require_scope(scope)
        records = self.store.get_urgent_safety_context(scope, now=now)
        return tuple(
            RetrievalCandidate(
                record=r,
                score=1.0,
                reason="urgent_safety_bypass",
                source_message_id=r.source_message_id,
                method="urgent_safety",
            )
            for r in records
        )

    # -- hybrid search --

    def _keyword_score(
        self,
        q_norm: str,
        q_tokens: set[str],
        q_concepts: set[str],
        q_ngrams: set[str],
        doc: _KeywordDoc,
    ) -> tuple[float, list[str]]:
        if not q_tokens and not q_norm:
            return 0.0, []
        matched_tokens = sorted(q_tokens & doc.tokens)
        matched_concepts = sorted((q_concepts & doc.concepts) - set(matched_tokens))

        tok_ratio = (len(matched_tokens) / len(q_tokens)) if q_tokens else 0.0
        concept_ratio = (len(matched_concepts) / len(q_tokens)) if (q_tokens and matched_concepts) else 0.0
        substr_boost = 0.25 if (len(q_norm) >= 3 and q_norm in doc.norm_text) else 0.0

        ngram_score = 0.0
        if q_ngrams and doc.ngrams:
            inter = len(q_ngrams & doc.ngrams)
            ngram_score = inter / len(q_ngrams)

        score = min(1.0, 0.55 * tok_ratio + 0.30 * concept_ratio + 0.25 * ngram_score + substr_boost)
        reasons: list[str] = []
        if matched_tokens:
            reasons.append(f"kw:{','.join(matched_tokens[:4])}")
        if matched_concepts:
            reasons.append("multilingual_bridge")
        if substr_boost > 0:
            reasons.append("substring")
        if not reasons and ngram_score >= 0.25:
            reasons.append("ngram")
        return score, reasons

    def search(
        self,
        scope: Scope,
        query: str,
        *,
        now: datetime | None = None,
        token_budget: int = 800,
        subject: str | None = None,
        entity_id: str | None = None,
        kinds: set[MemoryKind] | None = None,
        allowed_sensitivities: set[Sensitivity] | None = None,
        include_tentative: bool = False,
        include_safety: bool = False,
        recent_unsaved: list[dict[str, Any]] | None = None,
        max_results: int = 20,
        min_relevance: float | None = None,
        as_of: datetime | None = None,
    ) -> RetrievalResult:
        """Retrieve scoped, filtered, ranked, chronologically assembled memory context."""
        prefix = require_scope(scope).cache_prefix()
        ts = ensure_utc(now or utcnow())
        as_of_ts = ensure_utc(as_of) if as_of is not None else None
        threshold = self.min_relevance if min_relevance is None else min_relevance

        # Sweep newly expired records before reading cache or candidates
        self.store.expire_due(scope, ts)
        token = self.store.get_tombstone_token(scope)

        cache_payload = {
            "tok": token,
            "q": _normalize_unicode(query),
            "budget": token_budget,
            "subject": subject,
            "entity_id": entity_id,
            "kinds": sorted(k.value for k in kinds) if kinds else None,
            "sens": sorted(s.value for s in allowed_sensitivities) if allowed_sensitivities else None,
            "tent": include_tentative,
            "safety": include_safety,
            "max": max_results,
            "min": threshold,
            "as_of": as_of_ts.isoformat() if as_of_ts else None,
            "unsaved": recent_unsaved or [],
            "day": ts.strftime("%Y-%m-%dT%H"),
        }
        cache_key = hashlib.sha256(json.dumps(cache_payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]

        with self._lock:
            cached = self._cache.get(prefix, {}).get(cache_key)
            if cached is not None:
                return cached

        # Prepare recent unsaved turns block first so it is ALWAYS preserved in budget
        unsaved_lines: list[str] = []
        if recent_unsaved:
            for turn in recent_unsaved:
                role = str(turn.get("role", "user"))
                content = str(turn.get("content", "")).strip()
                msg_id = turn.get("message_id")
                if content:
                    suffix = f" [msg:{msg_id}]" if msg_id else ""
                    unsaved_lines.append(f"- {role}{suffix}: {content}")
        unsaved_block = "[Recent unsaved turns]\n" + "\n".join(unsaved_lines) if unsaved_lines else ""
        unsaved_tokens = _estimate_tokens(unsaved_block)

        q_norm = _normalize_unicode(query).strip()
        q_tokens_list = tokenize_multilingual(query)
        q_tokens = set(q_tokens_list)
        q_concepts = _expand_concepts(q_tokens_list)
        q_ngrams = _char_ngrams(" ".join(q_tokens_list), 3) if q_tokens_list else set()
        if q_norm:
            eq = getattr(self.embedder, "embed_query", None)
            q_vec = eq(q_norm) if callable(eq) else self.embedder.embed(q_norm)
        else:
            q_vec = []

        all_records = self.store.list_records(
            scope,
            now=ts,
            include_deleted=False,
            include_expired=False,
            include_superseded=False,
            include_tentative=include_tentative,
            kinds=kinds,
            subject=subject,
            entity_id=entity_id,
        )

        eligible: list[MemoryRecord] = []
        for rec in all_records:
            if not rec.is_retrievable(ts, include_tentative=include_tentative):
                continue
            if as_of_ts is not None and rec.effective_at is not None and rec.effective_at > as_of_ts:
                continue
            if allowed_sensitivities is not None:
                if rec.sensitivity not in allowed_sensitivities:
                    continue
            elif not include_safety and (
                rec.sensitivity == Sensitivity.RESTRICTED_SAFETY or rec.kind == MemoryKind.SAFETY_STATE
            ):
                continue
            eligible.append(rec)

        scored: list[RetrievalCandidate] = []
        with self._lock:
            vecs = self._vectors.get(prefix, {})
            docs = self._docs.get(prefix, {})
            for rec in eligible:
                doc = docs.get(rec.id)
                if doc is None:
                    doc = _make_doc(rec)
                    docs[rec.id] = doc
                vec = vecs.get(rec.id)
                if vec is None:
                    vec = self.embedder.embed(doc.norm_text)
                    vecs[rec.id] = vec

                kw_score, kw_reasons = self._keyword_score(q_norm, q_tokens, q_concepts, q_ngrams, doc)
                vec_score = max(0.0, _cosine(q_vec, vec)) if q_vec else 0.0

                relevance = self.keyword_weight * kw_score + self.vector_weight * vec_score
                if relevance < threshold or (kw_score <= 0.0 and vec_score <= 0.0):
                    continue

                ref_time = rec.effective_at or rec.observed_at
                age_days = max(0.0, (ts - ref_time).total_seconds() / 86400.0)
                freshness = 0.5 ** (age_days / self.freshness_half_life_days)
                final_score = relevance + self.importance_weight * rec.importance + self.freshness_weight * freshness

                if kw_score > 0.0 and vec_score > 0.0:
                    method = "hybrid"
                elif kw_score > 0.0:
                    method = "keyword"
                else:
                    method = "vector"

                reason_parts = list(kw_reasons)
                if vec_score > 0.0:
                    reason_parts.append(f"vec:{vec_score:.2f}")
                reason_parts.append(f"imp:{rec.importance:.2f}")
                reason_parts.append(f"fresh:{freshness:.2f}")
                if rec.status == MemoryStatus.CONFLICTED:
                    reason_parts.append("conflicted")
                if rec.status == MemoryStatus.TENTATIVE:
                    reason_parts.append("tentative")

                scored.append(
                    RetrievalCandidate(
                        record=rec,
                        score=round(final_score, 6),
                        reason="; ".join(reason_parts),
                        source_message_id=rec.source_message_id,
                        method=method,
                    )
                )

        # Rank by relevance+importance+freshness descending
        scored.sort(key=lambda c: (c.score, c.record.observed_at, c.record.id), reverse=True)
        total_available = len(scored)
        ranked = scored[:max_results]

        # Enforce token budget while reserving space for recent_unsaved turns
        memory_budget = max(0, token_budget - unsaved_tokens)
        header_cost = _estimate_tokens("[Memory context]\n") if ranked else 0
        used_mem_tokens = header_cost
        selected: list[RetrievalCandidate] = []
        truncated = total_available > len(ranked)

        for cand in ranked:
            line = self._format_candidate_line(cand)
            cost = _estimate_tokens(line + "\n")
            if selected and (used_mem_tokens + cost > memory_budget):
                truncated = True
                continue
            if not selected and memory_budget > 0 and (header_cost + cost > memory_budget):
                truncated = True
                continue
            if memory_budget == 0 and unsaved_block:
                truncated = True
                continue
            selected.append(cand)
            used_mem_tokens += cost

        # Assemble selected facts in CHRONOLOGICAL order
        selected.sort(
            key=lambda c: (
                c.record.effective_at or c.record.observed_at,
                c.record.observed_at,
                c.record.id,
            )
        )

        sections: list[str] = []
        if selected:
            mem_lines = [self._format_candidate_line(c) for c in selected]
            sections.append("[Memory context]\n" + "\n".join(mem_lines))
        if unsaved_block:
            sections.append(unsaved_block)

        context_text = "\n\n".join(sections)
        token_estimate = _estimate_tokens(context_text)

        empty_reason: str | None = None
        if not selected:
            if not all_records:
                empty_reason = "no_records"
            elif not eligible:
                empty_reason = "all_filtered_or_expired"
            elif total_available == 0:
                empty_reason = "no_matching_candidates"
            else:
                empty_reason = "budget_exhausted"

        result = RetrievalResult(
            candidates=tuple(selected),
            context_text=context_text,
            token_estimate=token_estimate,
            total_available=total_available,
            truncated_for_budget=truncated,
            had_hits=bool(selected),
            empty_reason=empty_reason,
        )

        with self._lock:
            # Re-verify token hasn't changed while computing before caching
            if self.store.get_tombstone_token(scope) == token:
                self._cache.setdefault(prefix, {})[cache_key] = result
        return result

    @staticmethod
    def _format_candidate_line(cand: RetrievalCandidate) -> str:
        r = cand.record
        date_str = (r.effective_at or r.observed_at).strftime("%Y-%m-%d")
        subj = f" subject={r.subject}" if r.subject else ""
        ent = f" entity={r.entity_id}" if r.entity_id else ""
        return (
            f"- [{date_str}] ({r.kind.value}, status={r.status.value}, prov={r.provenance.value},"
            f" src={r.source_message_id}{subj}{ent}) {r.value}"
        )
