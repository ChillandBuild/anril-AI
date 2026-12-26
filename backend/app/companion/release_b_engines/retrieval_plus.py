"""Phase 4 — Better finding: memory categories, hybrid/cross-language retrieval, and memory decay.

All capabilities are:
- Purely deterministic and local (ZERO extra per-chat paid model calls).
- Independently reversible via per-character config flags (all default to off / baseline behaviour).
- Built on top of existing Mem0 OSS + Supabase pgvector storage (no extra database, no SDK forks).
- Strictly separate from hard expiration (`UpkeepStore.expired_ids` / `memory_days`): decay adjusts ranking only.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Mapping, Sequence

# --- 4A. Categories -----------------------------------------------------------------------------------------

DEFAULT_CATEGORIES: tuple[str, ...] = (
    "personal",
    "family",
    "work",
    "location",
    "education",
    "health",
    "preferences",
    "events",
    "goals",
    "boundaries",
    "finance",
    "follow_up",
)

# Multi-language keyword cues (English, Tanglish, Tamil) for zero-cost deterministic classification.
_CATEGORY_CUES: dict[str, tuple[str, ...]] = {
    "personal": (
        "name", "called", "prefer to be called", "married", "single", "wedding", "divorced", "age", "years old",
        "peyar", "peru", "kalyanam", "vayasu", "பெயர்", "திருமணம்", "வயது",
    ),
    "family": (
        "wife", "husband", "son", "daughter", "child", "children", "kid", "sister", "brother",
        "mother", "father", "mom", "dad", "parent", "family", "uncle", "aunt", "cousin", "grandmother",
        "grandfather", "akka", "anna", "thambi", "thangachi", "amma", "appa", "paiyan", "ponnu", "magan",
        "magal", "manaivi", "kanavar", "அம்மா", "அப்பா", "மனைவி", "கணவர்", "மகன்", "மகள்", "அக்கா", "தம்பி",
    ),
    "work": (
        "work", "works", "job", "office", "company", "manager", "boss", "colleague", "business", "shop",
        "bank", "engineer", "doctor", "teacher", "promoted", "promotion", "career", "unemployed", "fired",
        "velai", "office", "business", "kadai", "வேலை", "வியாபாரம்", "கடை", "தொழில்",
    ),
    "location": (
        "lives", "living", "live", "moved", "city", "town", "hometown", "native", "from", "staying", "address",
        "chennai", "madurai", "coimbatore", "salem", "trichy", "erode", "vellore", "bangalore", "delhi",
        "mumbai", "pune", "karaikudi", "thanjavur", "canada", "singapore", "dubai",
        "oor", "oorla", "irukken", "irukkanga", "ஊர்", "சென்னை", "மதுரை", "கோவை", "சேலம்", "திருச்சி",
    ),
    "education": (
        "study", "studies", "studying", "school", "college", "university", "exam", "degree", "class",
        "neet", "jee", "course", "tuition", "grade", "student",
        "padippu", "padikiren", "paritchai", "தேர்வு", "படிப்பு", "பள்ளி", "கல்லூரி",
    ),
    "health": (
        "health", "sick", "ill", "illness", "allergy", "allergic", "sugar", "diabetes", "bp", "surgery",
        "hospital", "medicine", "diet", "vegetarian", "vegan", "sleep", "stress", "pain", "clinic", "fever",
        "udambu", "marundhu", "aappam", "hospital", "உடல்நலம்", "மருந்து", "மருத்துவமனை", "உடல்", "வலி",
    ),
    "preferences": (
        "likes", "like", "loves", "love", "prefers", "prefer", "favourite", "favorite", "enjoys", "hobby",
        "coffee", "tea", "music", "reads", "novels", "short replies", "direct advice", "tamil", "tanglish",
        "english", "morning", "evening", "routine", "gym",
        "pidikkum", "ishta", "விருப்பம்", "பிடிக்கும்", "காபி", "டீ",
    ),
    "events": (
        "wedding", "marriage", "trip", "travel", "visit", "appointment", "meeting", "birthday", "festival",
        "anniversary", "moved", "closed", "opened", "graduating", "started", "bought", "sold",
        "function", "payanam", "திருமணம்", "பயணம்", "விழா", "பிறந்தநாள்",
    ),
    "goals": (
        "goal", "goals", "plans", "plan", "planning", "wants to", "want to", "hoping", "aim", "dream",
        "looking for", "trying to", "saving for", "preparing for",
        "thittam", "kanavu", "திட்டம்", "கனவு", "இலக்கு",
    ),
    "boundaries": (
        "don't", "do not", "never", "avoid", "stop", "no calls", "not interested", "dislikes", "dislike",
        "hates", "hate", "uncomfortable", "privacy", "private", "only text", "whatsapp only",
        "vendaam", "vendam", "pidikkathu", "வேண்டாம்", "பிடிக்காது",
    ),
    "finance": (
        "salary", "income", "budget", "loan", "debt", "emi", "rent", "fees", "investment", "savings",
        "money", "price", "cost", "rupees", "inr", "usd", "bank", "tax",
        "panam", "sambalam", "kadan", "பணம்", "சம்பளம்", "கடன்", "வாடகை",
    ),
    "follow_up": (
        "remind", "reminder", "follow up", "follow-up", "call back", "callback", "pending", "later",
        "next week", "next month", "check back", "waiting for", "promised",
        "nyabagam", "gavanam", "நினைவூட்டல்", "பிறகு", "காத்திருக்கிறேன்",
    ),
}

# Cross-language concept equivalence sets (English ↔ Tanglish ↔ Tamil) for zero-cost retrieval bridging.
_CONCEPT_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"job", "work", "works", "career", "office", "velai", "vela", "வேலை", "தொழில்"}),
    frozenset({"shop", "store", "business", "kadai", "vyabaram", "கடை", "வியாபாரம்"}),
    frozenset({"city", "live", "lives", "living", "stay", "hometown", "native", "oor", "oorla", "ஊர்", "இருக்கிறேன்"}),
    frozenset({"son", "boy", "paiyan", "magan", "மகன்", "பையன்"}),
    frozenset({"daughter", "girl", "ponnu", "magal", "மகள்", "பொண்ணு"}),
    frozenset({"mother", "mom", "mum", "amma", "அம்மா", "தாய்"}),
    frozenset({"father", "dad", "appa", "அப்பா", "தந்தை"}),
    frozenset({"wife", "spouse", "manaivi", "மனைவி"}),
    frozenset({"husband", "kanavar", "கணவர்"}),
    frozenset({"sister", "akka", "thangachi", "அக்கா", "தங்கச்சி", "சகோதரி"}),
    frozenset({"brother", "anna", "annan", "thambi", "அண்ணா", "தம்பி", "சகோதரன்"}),
    frozenset({"marriage", "wedding", "married", "kalyanam", "திருமணம்", "கல்யாணம்"}),
    frozenset({"exam", "test", "studies", "study", "studying", "school", "college", "paritchai", "padippu", "தேர்வு", "படிப்பு"}),
    frozenset({"money", "salary", "income", "loan", "debt", "panam", "sambalam", "kadan", "பணம்", "சம்பளம்", "கடன்"}),
    frozenset({"health", "sick", "ill", "doctor", "hospital", "medicine", "allergy", "allergic", "udambu", "marundhu", "உடல்நலம்", "மருந்து", "மருத்துவமனை"}),
    frozenset({"food", "diet", "vegetarian", "vegan", "coffee", "tea", "saapadu", "உணவு", "காபி", "டீ"}),
    frozenset({"chennai", "சென்னை"}),
    frozenset({"madurai", "மதுரை"}),
    frozenset({"coimbatore", "kovai", "கோவை", "கோயம்புத்தூர்"}),
    frozenset({"salem", "சேலம்"}),
    frozenset({"trichy", "tiruchirappalli", "திருச்சி"}),
    frozenset({"erode", "ஈரோடு"}),
    frozenset({"vellore", "வேலூர்"}),
    frozenset({"thanjavur", "tanjore", "தஞ்சாவூர்"}),
    frozenset({"moved", "shifted", "relocated", "maari", "மாறி", "மாறினேன்"}),
    frozenset({"name", "called", "nickname", "peyar", "peru", "பெயர்"}),
    frozenset({"name_change", "rename"}),
    frozenset({"trip", "travel", "visit", "payanam", "பயணம்"}),
)

_TOKEN_TO_CANON: dict[str, str] = {}
for _idx, _group in enumerate(_CONCEPT_GROUPS):
    _canon = f"__c{_idx}"
    for _tok in _group:
        _TOKEN_TO_CANON[_tok.casefold()] = _canon

_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "am", "to", "of", "in", "on", "at",
    "for", "with", "about", "into", "by", "from", "and", "or", "but", "not", "my", "me", "i", "you", "your",
    "his", "her", "their", "they", "it", "this", "that", "what", "when", "where", "how", "who", "did", "does",
    "do", "have", "has", "had", "will", "would", "can", "could", "should", "may", "might", "user",
})

_WORD_RE = re.compile(r"[\w\u0B80-\u0BFF]+", re.UNICODE)


def normalize_category_name(name: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "_", (name or "").strip().casefold()).strip("_")


def classify_memory(
    text: str,
    *,
    custom_categories: Sequence[str] = (),
    custom_cues: Mapping[str, Sequence[str]] | None = None,
    allowed_categories: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Deterministic multi-category classifier across English, Tanglish, and Tamil (0 LLM calls)."""
    if not text or not text.strip():
        return ()
    low = text.casefold()
    words = set(_WORD_RE.findall(low))
    matched: list[str] = []

    def _matches_cue(cue: str) -> bool:
        c = cue.casefold().strip()
        if not c:
            return False
        if " " in c or any(ord(ch) > 127 for ch in c):
            return c in low
        return c in words

    allowed_set = {normalize_category_name(c) for c in allowed_categories} if allowed_categories else None

    for cat, cues in _CATEGORY_CUES.items():
        if allowed_set is not None and cat not in allowed_set:
            continue
        if any(_matches_cue(c) for c in cues):
            matched.append(cat)

    for raw_cat in custom_categories:
        cat = normalize_category_name(raw_cat)
        if not cat or cat in matched:
            continue
        if allowed_set is not None and cat not in allowed_set:
            continue
        cues = (custom_cues or {}).get(raw_cat) or (custom_cues or {}).get(cat) or (raw_cat.replace("_", " "),)
        if any(_matches_cue(c) for c in cues):
            matched.append(cat)

    return tuple(dict.fromkeys(matched))


def filter_by_categories(records: Sequence[Any], wanted_categories: Sequence[str]) -> list[Any]:
    """Return records matching at least one of the requested categories (supports multi-category records)."""
    wanted = {normalize_category_name(c) for c in wanted_categories if normalize_category_name(c)}
    if not wanted:
        return list(records)
    out = []
    for rec in records:
        cats = {normalize_category_name(c) for c in (getattr(rec, "categories", None) or ())}
        if not cats and hasattr(rec, "text"):
            cats = set(classify_memory(str(rec.text)))
        if cats & wanted:
            out.append(rec)
    return out


def category_analytics(
    records: Sequence[Any],
    *,
    custom_categories: Sequence[str] = (),
    custom_cues: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Compute category counts, shares, multi-category rate, and uncategorized count."""
    counts: Counter[str] = Counter()
    multi = 0
    uncategorized = 0
    total = len(records)
    for rec in records:
        raw_cats = getattr(rec, "categories", None) or ()
        cats = tuple(raw_cats) if raw_cats else classify_memory(
            str(getattr(rec, "text", "") or ""),
            custom_categories=custom_categories,
            custom_cues=custom_cues,
        )
        if not cats:
            uncategorized += 1
        elif len(cats) > 1:
            multi += 1
        for c in cats:
            counts[c] += 1
    breakdown = [
        {"category": cat, "count": cnt, "share": round(cnt / total, 4) if total else 0.0}
        for cat, cnt in counts.most_common()
    ]
    return {
        "total_memories": total,
        "categorized_memories": total - uncategorized,
        "uncategorized_memories": uncategorized,
        "multi_category_memories": multi,
        "categories": breakdown,
    }


# --- 4B. Hybrid, Cross-Language & Filtered Retrieval --------------------------------------------------------

_TAMIL_SUFFIXES = (
    "க்காக", "கிட்ட", "கூட", "க்கு", "களில்", "களிடம்", "களை", "கள்",
    "இல்", "யில்", "ஓடு", "உடன்", "ஆல்", "இன்", "உக்கு", "ஐ",
)


def _canonical_token(tok: str) -> str | None:
    hit = _TOKEN_TO_CANON.get(tok)
    if hit:
        return hit
    # Handle common Tamil agglutinative inflections (e.g. வேலைக்கு -> வேலை, சென்னையில் -> சென்னை).
    if any(ord(ch) >= 0x0B80 and ord(ch) <= 0x0BFF for ch in tok):
        for suf in _TAMIL_SUFFIXES:
            if tok.endswith(suf) and len(tok) > len(suf) + 1:
                stem = tok[: -len(suf)]
                if stem in _TOKEN_TO_CANON:
                    return _TOKEN_TO_CANON[stem]
        for key, canon in _TOKEN_TO_CANON.items():
            if len(key) >= 3 and any(ord(ch) >= 0x0B80 and ord(ch) <= 0x0BFF for ch in key) and tok.startswith(key):
                return canon
    return None


def tokenize_multilingual(text: str, *, cross_language: bool = False) -> list[str]:
    """Extract normalized tokens; optionally map English/Tanglish/Tamil terms to shared concept IDs."""
    if not text:
        return []
    out: list[str] = []
    for tok in _WORD_RE.findall(text.casefold()):
        if len(tok) <= 1 and ord(tok[0]) < 128:
            continue
        if tok in _STOPWORDS:
            continue
        if cross_language:
            canon = _canonical_token(tok)
            if canon:
                out.append(canon)
                continue
        out.append(tok)
    return out


def lexical_score(query: str, doc: str, *, cross_language: bool = False) -> float:
    """Bounded [0.0, 1.0] keyword/BM25-inspired overlap score with exact phrase boost."""
    q_toks = tokenize_multilingual(query, cross_language=cross_language)
    d_toks = tokenize_multilingual(doc, cross_language=cross_language)
    if not q_toks or not d_toks:
        return 0.0
    q_set = set(q_toks)
    d_counts = Counter(d_toks)
    matched = q_set & set(d_counts)
    if not matched:
        return 0.0
    coverage = len(matched) / len(q_set)
    # Saturating TF component prevents long repetitive notes from gaming scores.
    tf_sum = sum(d_counts[t] / (d_counts[t] + 1.2) for t in matched)
    tf_norm = tf_sum / len(q_set)
    phrase_bonus = 0.15 if len(query.strip()) >= 4 and query.casefold().strip() in doc.casefold() else 0.0
    return min(1.0, 0.55 * coverage + 0.35 * tf_norm + phrase_bonus)


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


# --- 4C. Memory Decay & Access Tracking ---------------------------------------------------------------------

@dataclass
class AccessStat:
    last_accessed_at: float
    access_count: int = 1


class AccessTracker:
    """Thread-safe access telemetry for recency/frequency prioritisation (evicted on forget/erase)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stats: dict[tuple[str, str, str, str], AccessStat] = {}

    def record_access(
        self,
        tenant_id: str,
        agent_id: str,
        user_id: str,
        record_ids: Sequence[str],
        *,
        at: float | None = None,
    ) -> None:
        now = time.time() if at is None else at
        with self._lock:
            for rid in record_ids:
                key = (tenant_id, agent_id, user_id, str(rid))
                prev = self._stats.get(key)
                if prev is None:
                    self._stats[key] = AccessStat(last_accessed_at=now, access_count=1)
                else:
                    prev.last_accessed_at = max(prev.last_accessed_at, now)
                    prev.access_count += 1

    def get_map(self, tenant_id: str, agent_id: str, user_id: str) -> dict[str, AccessStat]:
        prefix = (tenant_id, agent_id, user_id)
        with self._lock:
            return {
                k[3]: AccessStat(v.last_accessed_at, v.access_count)
                for k, v in self._stats.items()
                if k[:3] == prefix
            }

    def forget(self, tenant_id: str, agent_id: str | None = None, user_id: str | None = None,
               record_id: str | None = None) -> None:
        with self._lock:
            drop = [
                k for k in self._stats
                if k[0] == tenant_id
                and (agent_id is None or k[1] == agent_id)
                and (user_id is None or k[2] == user_id)
                and (record_id is None or k[3] == str(record_id))
            ]
            for k in drop:
                self._stats.pop(k, None)


def compute_decay_multiplier(
    *,
    created_at: str | None,
    categories: Sequence[str],
    now: datetime,
    half_life_days: float = 90.0,
    recency_boost: float = 0.15,
    frequency_boost: float = 0.10,
    permanent_categories: Sequence[str] = ("personal", "family", "boundaries", "health"),
    min_decay_floor: float = 0.25,
    access_stat: AccessStat | None = None,
) -> tuple[float, float, bool]:
    """Return `(decay_multiplier, access_boost, is_permanent)`.

    Strictly ranking-only — NEVER deletes or expires a memory!
    """
    perm_set = {normalize_category_name(c) for c in permanent_categories}
    is_permanent = bool(set(normalize_category_name(c) for c in categories) & perm_set)
    if is_permanent:
        base_decay = 1.0
    else:
        dt = _parse_iso_dt(created_at)
        if dt is None:
            base_decay = max(min_decay_floor, 0.5)
        else:
            age_days = max(0.0, (now - dt).total_seconds() / 86400.0)
            hl = max(1.0, float(half_life_days))
            base_decay = max(float(min_decay_floor), math.pow(0.5, age_days / hl))

    boost = 0.0
    if access_stat is not None:
        since_access_days = max(0.0, (now.timestamp() - access_stat.last_accessed_at) / 86400.0)
        boost += float(recency_boost) * math.exp(-since_access_days / 14.0)
        boost += float(frequency_boost) * min(1.0, math.log1p(max(0, access_stat.access_count - 1)) / math.log(11))
    return round(base_decay, 6), round(boost, 6), is_permanent


# --- Unified Phase 4 Rerank & Diagnostics Pipeline ----------------------------------------------------------

@dataclass(frozen=True)
class RankedItem:
    item: Any
    semantic_score: float
    lexical_score: float
    rerank_boost: float
    decay_multiplier: float
    access_boost: float
    final_score: float
    categories: tuple[str, ...]
    is_permanent: bool

    def diagnostic(self) -> dict[str, Any]:
        return {
            "record_id": str(getattr(self.item, "record_id", "")),
            "semantic_score": round(self.semantic_score, 4),
            "lexical_score": round(self.lexical_score, 4),
            "rerank_boost": round(self.rerank_boost, 4),
            "decay_multiplier": round(self.decay_multiplier, 4),
            "access_boost": round(self.access_boost, 4),
            "final_score": round(self.final_score, 4),
            "categories": list(self.categories),
            "is_permanent": self.is_permanent,
        }


def rerank_items(
    query: str,
    items: Sequence[Any],
    *,
    now: datetime,
    hybrid_enabled: bool = False,
    hybrid_semantic_weight: float = 0.7,
    rerank_enabled: bool = False,
    cross_language_enabled: bool = False,
    min_relevance: float = 0.0,
    max_results: int = 8,
    latest_valid_only: bool = False,
    date_from: str | None = None,
    date_to: str | None = None,
    filter_categories: Sequence[str] = (),
    custom_categories: Sequence[str] = (),
    custom_cues: Mapping[str, Sequence[str]] | None = None,
    decay_enabled: bool = False,
    half_life_days: float = 90.0,
    recency_boost: float = 0.15,
    frequency_boost: float = 0.10,
    permanent_categories: Sequence[str] = ("personal", "family", "boundaries", "health"),
    min_decay_floor: float = 0.25,
    partially_outdated_ids: set[str] | None = None,
    access_stats: Mapping[str, AccessStat] | None = None,
) -> tuple[list[RankedItem], dict[str, Any]]:
    """Apply Phase 4 filtering, hybrid scoring, optional reranking, and decay with full diagnostics."""
    t0 = time.perf_counter()
    d_from = _parse_iso_date(date_from)
    d_to = _parse_iso_date(date_to)
    wanted_cats = {normalize_category_name(c) for c in filter_categories if normalize_category_name(c)}
    outdated_ids = partially_outdated_ids or set()
    sem_w = max(0.0, min(1.0, float(hybrid_semantic_weight)))
    lex_w = 1.0 - sem_w
    filtered_out: Counter[str] = Counter()
    scored: list[RankedItem] = []

    for item in items:
        rid = str(getattr(item, "record_id", ""))
        text = str(getattr(item, "text", "") or "")
        created_at = getattr(item, "created_at", None)
        if latest_valid_only and rid in outdated_ids:
            filtered_out["partially_outdated"] += 1
            continue
        if d_from is not None or d_to is not None:
            item_dt = _parse_iso_dt(created_at)
            if item_dt is None:
                filtered_out["undated"] += 1
                continue
            item_day = item_dt.date()
            if d_from is not None and item_day < d_from:
                filtered_out["before_date_from"] += 1
                continue
            if d_to is not None and item_day > d_to:
                filtered_out["after_date_to"] += 1
                continue
        raw_cats = getattr(item, "categories", None) or ()
        cats = tuple(raw_cats) if raw_cats else classify_memory(
            text, custom_categories=custom_categories, custom_cues=custom_cues
        )
        if wanted_cats and not ({normalize_category_name(c) for c in cats} & wanted_cats):
            filtered_out["category_mismatch"] += 1
            continue

        raw_sem = getattr(item, "score", None)
        sem = max(0.0, min(1.0, float(raw_sem))) if raw_sem is not None else 0.0
        lex = lexical_score(query, text, cross_language=cross_language_enabled) if (hybrid_enabled or rerank_enabled or cross_language_enabled) else 0.0
        base = (sem_w * sem + lex_w * lex) if hybrid_enabled else sem

        # Optional deterministic cross-signal rerank boost (exact/concept overlap + conciseness tie-break).
        rboost = 0.0
        if rerank_enabled:
            q_toks = set(tokenize_multilingual(query, cross_language=cross_language_enabled))
            d_toks = set(tokenize_multilingual(text, cross_language=cross_language_enabled))
            if q_toks and d_toks:
                overlap = len(q_toks & d_toks) / len(q_toks)
                rboost = round(0.20 * overlap + (0.05 if query.casefold().strip() in text.casefold() else 0.0), 6)

        if decay_enabled:
            dmul, aboost, is_perm = compute_decay_multiplier(
                created_at=created_at,
                categories=cats,
                now=now,
                half_life_days=half_life_days,
                recency_boost=recency_boost,
                frequency_boost=frequency_boost,
                permanent_categories=permanent_categories,
                min_decay_floor=min_decay_floor,
                access_stat=(access_stats or {}).get(rid),
            )
            final = max(0.0, (base + rboost) * dmul + aboost)
        else:
            dmul, aboost, is_perm = 1.0, 0.0, False
            final = max(0.0, base + rboost)

        if final < float(min_relevance):
            filtered_out["below_min_relevance"] += 1
            continue

        scored.append(RankedItem(
            item=item,
            semantic_score=sem,
            lexical_score=lex,
            rerank_boost=rboost,
            decay_multiplier=dmul,
            access_boost=aboost,
            final_score=round(final, 6),
            categories=cats,
            is_permanent=is_perm,
        ))

    scored.sort(key=lambda r: (r.final_score, r.semantic_score, r.lexical_score), reverse=True)
    kept = scored[:max(1, int(max_results))]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    diagnostics = {
        "input_count": len(items),
        "returned_count": len(kept),
        "filtered_out": dict(filtered_out),
        "hybrid_enabled": hybrid_enabled,
        "rerank_enabled": rerank_enabled,
        "cross_language_enabled": cross_language_enabled,
        "decay_enabled": decay_enabled,
        "latest_valid_only": latest_valid_only,
        "latency_ms": elapsed_ms,
        "items": [r.diagnostic() for r in kept],
    }
    return kept, diagnostics
