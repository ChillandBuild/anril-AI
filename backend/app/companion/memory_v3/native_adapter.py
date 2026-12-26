"""Non-destructive common adapter over a native Mem0 engine (Workstream B).

Design goals (strictly zero extra LLM/embedding calls, zero rewriting):
  1. Three explicit frozen layers:
       - NativeMemoryView  (raw native engine record, verbatim)
       - CommonMemoryView  (common app view; unknown optional fields stay None)
       - ReplyContextBlock (reply-ready text + always-on active preferences)
  2. Optional deterministic classification (`enable_classification=False` by
     default). Never calls an LLM, never rejects an unclassified memory, and
     never alters native ranking, scores, or text.
  3. SharedPreferenceLayer (zero extra LLM calls, EN/TA/Tanglish) so explicit
     user communication rules and boundaries (e.g. "Inimey enna sir nu
     koopidadha", "don't call me sir", "reply in Tamil", "bullet points only",
     "don't send voice notes at office") are ALWAYS surfaced in
     `ReplyContextBlock.active_preferences` even when vector search returns `[]`.
  4. Future plans NEVER automatically create outgoing reminders
     (`outgoing_reminder_created=False` enforced everywhere).
  5. Companion metadata is stored separately from native metadata and is
     immediately invalidated whenever `update_memory(text=...)` edits text or
     `delete_memory` / `forget_profile` / `forget_user` removes a record.
"""

from __future__ import annotations

from app.companion import memory_lab as lab

import copy
import re
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from .contracts import Scope, ScopeError

SCHEMA_VERSION = "mem0-native-common-1"
VALID_CATEGORIES: tuple[str, ...] = ("semantic", "episodic", "procedural")
VALID_CLASSIFICATION_STATUSES = frozenset(
    {"classified", "unclassified", "unknown", "disabled"}
)
VALID_PRIVACY_MODES = frozenset({"A", "B"})


# ---------------------------------------------------------------------------
# Duck-typed engine protocol (matches Mem0NativeEngine)
# ---------------------------------------------------------------------------


@runtime_checkable
class Mem0NativeEngineProtocol(Protocol):
    def add_messages(
        self,
        scope: Scope,
        messages: Sequence[Mapping[str, Any]],
        *,
        metadata: Mapping[str, Any] | None = None,
        expiration_date: str | None = None,
    ) -> dict[str, Any]: ...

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
    ) -> list[dict[str, Any]]: ...

    def get(self, scope: Scope, memory_id: str) -> dict[str, Any] | None: ...

    def get_all(self, scope: Scope, *, limit: int | None = None) -> list[dict[str, Any]]: ...

    def update(
        self,
        scope: Scope,
        memory_id: str,
        *,
        text: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def delete(self, scope: Scope, memory_id: str) -> dict[str, Any]: ...

    def delete_scope(
        self, scope: Scope, *, user_level: bool = False
    ) -> dict[str, Any]: ...

    def history(self, scope: Scope, memory_id: str) -> list[dict[str, Any]]: ...

    def get_capabilities(self) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_scope(scope: Scope) -> Scope:
    if not isinstance(scope, Scope):
        raise ScopeError(f"Expected Scope instance, got {type(scope).__name__}")
    return scope


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _deepcopy_dict(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    return copy.deepcopy(dict(value))


def _coerce_score(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _extract_native_id(raw: Mapping[str, Any]) -> str:
    for key in ("id", "memory_id", "native_id"):
        val = raw.get(key)
        if isinstance(val, str) and val != "":
            return val
    return ""


def _extract_native_text(raw: Mapping[str, Any]) -> str:
    """Return the exact stored text with zero rewriting or stripping."""
    if "memory" in raw and isinstance(raw["memory"], str):
        return raw["memory"]
    if "text" in raw and isinstance(raw["text"], str):
        return raw["text"]
    return ""


def privacy_permissions_for_mode(mode: str | None) -> dict[str, Any] | None:
    """Map Anril companion privacy mode ('A' or 'B') to explicit permissions.

    Mode 'A': owner-visible companion (shared with business owner / dashboard).
    Mode 'B': private end-user companion (not owner-visible).
    Returns None when no mode is configured (never manufactures a default).
    """
    if mode is None:
        return None
    if mode not in VALID_PRIVACY_MODES:
        raise ValueError(f"Invalid privacy_mode {mode!r}; expected 'A' or 'B'")
    return {
        "privacy_mode": mode,
        "owner_visible": mode == "A",
        "user_visible": True,
        "cross_scope_share": False,
        "external_export": False,
    }


def _resolve_privacy_permissions(
    native_meta: Mapping[str, Any],
    adapter_privacy_mode: str | None,
) -> dict[str, Any] | None:
    raw_perms = native_meta.get("privacy_permissions")
    if isinstance(raw_perms, Mapping):
        return copy.deepcopy(dict(raw_perms))
    meta_mode = native_meta.get("privacy_mode")
    if isinstance(meta_mode, str) and meta_mode in VALID_PRIVACY_MODES:
        return privacy_permissions_for_mode(meta_mode)
    return privacy_permissions_for_mode(adapter_privacy_mode)


# ---------------------------------------------------------------------------
# Three explicit frozen layers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NativeMemoryView:
    """Layer 1: exact native engine representation without modification."""

    native_id: str
    text: str
    score: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None
    expiration_date: str | None = None
    score_details: dict[str, Any] | None = None
    rank: int | None = None

    @classmethod
    def from_raw(
        cls,
        raw: Mapping[str, Any],
        *,
        rank: int | None = None,
    ) -> "NativeMemoryView":
        native_meta = _deepcopy_dict(raw.get("metadata"))
        raw_exp = raw.get("expiration_date")
        if raw_exp is None:
            raw_exp = native_meta.get("expiration_date")
        raw_details = raw.get("score_details")
        score_details = (
            copy.deepcopy(dict(raw_details))
            if isinstance(raw_details, Mapping)
            else None
        )
        return cls(
            native_id=_extract_native_id(raw),
            text=_extract_native_text(raw),
            score=_coerce_score(raw.get("score")),
            metadata=native_meta,
            created_at=raw.get("created_at") if raw.get("created_at") is not None else None,
            updated_at=raw.get("updated_at") if raw.get("updated_at") is not None else None,
            expiration_date=raw_exp if raw_exp is not None else None,
            score_details=score_details,
            rank=rank,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "native_id": self.native_id,
            "text": self.text,
            "score": self.score,
            "metadata": copy.deepcopy(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "expiration_date": self.expiration_date,
            "score_details": copy.deepcopy(self.score_details)
            if self.score_details is not None
            else None,
            "rank": self.rank,
        }


@dataclass(frozen=True)
class CommonMemoryView:
    """Layer 2: common application view. Unknown optional fields stay None."""

    native_id: str
    scope: Scope
    text: str
    categories: tuple[str, ...] = ()
    classification_status: str = "disabled"
    score: float | None = None
    rank: int | None = None
    source_evidence: Any | None = None
    observed_at: str | None = None
    expires_at: str | None = None
    privacy_permissions: dict[str, Any] | None = None
    history_ref: str | None = None
    companion_metadata: dict[str, Any] | None = None
    native_metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.classification_status not in VALID_CLASSIFICATION_STATUSES:
            raise ValueError(
                f"Invalid classification_status {self.classification_status!r}"
            )
        for cat in self.categories:
            if cat not in VALID_CATEGORIES:
                raise ValueError(f"Invalid memory category {cat!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "native_id": self.native_id,
            "scope": self.scope.to_safe_dict(),
            "text": self.text,
            "categories": list(self.categories),
            "classification_status": self.classification_status,
            "score": self.score,
            "rank": self.rank,
            "source_evidence": copy.deepcopy(self.source_evidence),
            "observed_at": self.observed_at,
            "expires_at": self.expires_at,
            "privacy_permissions": copy.deepcopy(self.privacy_permissions)
            if self.privacy_permissions is not None
            else None,
            "history_ref": self.history_ref,
            "companion_metadata": copy.deepcopy(self.companion_metadata)
            if self.companion_metadata is not None
            else None,
            "native_metadata": copy.deepcopy(self.native_metadata),
        }


@dataclass(frozen=True)
class ReplyContextBlock:
    """Layer 3: reply-ready context with always-on active preferences."""

    memory_lines: tuple[str, ...]
    active_preferences: tuple[str, ...]
    context_text: str
    token_estimate: int
    native_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_lines": list(self.memory_lines),
            "active_preferences": list(self.active_preferences),
            "context_text": self.context_text,
            "token_estimate": self.token_estimate,
            "native_ids": list(self.native_ids),
        }


# ---------------------------------------------------------------------------
# Deterministic zero-LLM classifier
# ---------------------------------------------------------------------------

_PROCEDURAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:don['’]?t|do\s+not|never|stop)\s+(?:call(?:ing)?\s+me|address\s+me\s+as)\b", re.I),
    re.compile(r"\b(?:call\s+me|address\s+me\s+as|prefer\s+to\s+be\s+called)\b", re.I),
    re.compile(r"\b(?:reply|respond|answer|speak|talk|write|chat)\s+(?:only\s+)?in\b", re.I),
    re.compile(r"\b(?:bullet\s+points?(?:\s+only)?|short\s+repl(?:y|ies)|keep\s+it\s+(?:short|brief)|concise\s+(?:repl(?:y|ies)|answers?))\b", re.I),
    re.compile(r"\b(?:no\s+voice\s+notes?|don['’]?t\s+send\s+voice\s+notes?|do\s+not\s+send\s+voice\s+notes?|text\s+only|no\s+emojis?)\b", re.I),
    re.compile(r"\b(?:don['’]?t|do\s+not|never)\s+(?:send|ping|message|text)\b", re.I),
    re.compile(r"\b(?:from\s+now\s+on|always\s+use|never\s+use|always\s+reply|always\s+respond)\b", re.I),
    re.compile(r"\b(?:inimey|inime|inimel)\b", re.I),
    re.compile(r"\b(?:koopidadha|koopidathe|koopidathinga|koopidathingal|koodidadha|solladha|pesadha|anupadha|anupadhe)\b", re.I),
    re.compile(r"\b(?:tamil|english|tanglish)\s+la\s+(?:pesu|sollu|reply|respond|msg|message)\b", re.I),
    re.compile(r"கூப்பிடாத|பேசாத|அனுப்பாத|தமிழில்\s*பதில்|தமிழ்ல\s*பதில்|தமிழில்\s*பேசு|சுருக்கமா", re.I),
)

_EPISODIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:yesterday|today|tonight|tomorrow|last\s+night|last\s+week|next\s+week|last\s+month|next\s+month)\b", re.I),
    re.compile(r"\bon\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I),
    re.compile(r"\b(?:appointment|meeting|interview|exam|wedding|birthday|flight|trip\s+to|dentist|hospital|clinic)\b", re.I),
    re.compile(r"\b(?:visited|went\s+to|attended|booked|scheduled|planning\s+to|will\s+go|going\s+to|travel(?:l)?ing|bought|celebrated|happened|got\s+promoted|moved\s+to)\b", re.I),
    re.compile(r"\b(?:naalaiku|nalai|naalaikki|nethu|inikki|innaiku|pona\s+varam|adutha\s+varam|ponen|vandhen|poven|varuven|paathen|nadandhuchu)\b", re.I),
    re.compile(r"நாளை|நேற்று|இன்று|இன்னிக்கு|திருமணம்|பயணம்|சந்திப்பு|பிறந்தநாள்|மருத்துவமனை", re.I),
)

_SEMANTIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:my\s+name\s+is|i\s+am\s+a\b|i['’]?m\s+a\b|i\s+work\b|works?\s+(?:at|as)|live(?:s|d)?\s+in|living\s+in|located\s+in|born\s+in|native\s+language)\b", re.I),
    re.compile(r"\bmy\s+(?:wife|husband|mother|mom|father|dad|sister|brother|son|daughter|friend|boss|colleague|pet|dog|cat)\b", re.I),
    re.compile(r"\b(?:i\s+(?:like|love|hate|dislike|prefer)|favo(?:u)?rite|allergic\s+to|vegetarian|vegan|non-veg|blood\s+group|married|single|owns?\s+a)\b", re.I),
    re.compile(r"\b(?:en\s+peru|velai\s+seiren|irukken|en\s+(?:amma|appa|manaivi|kanavar|akka|thangachi|anna|thambi|paiyan|ponnu)|pudikkum|pidikkum|pudikkadhu|pidikkadhu|viruppam)\b", re.I),
    re.compile(r"என்\s*பெயர்|என்\s*பேர்|வேலை\s*செய்|பிடிக்கும்|பிடிக்காது|அம்மா|அப்பா|மனைவி|கணவர்|மகன்|மகள்", re.I),
)


def classify_deterministic(text: str) -> tuple[tuple[str, ...], str]:
    """Classify memory text using zero-LLM deterministic keyword matching.

    Returns ``(categories, status)`` where:
      - ``categories`` is a canonical-order tuple drawn from
        ``("semantic", "episodic", "procedural")`` (multi-label supported).
      - ``status`` is ``"classified"``, ``"unclassified"``, or ``"unknown"``.

    Never calls an LLM and never raises on unusual text.
    """
    if not isinstance(text, str):
        return ((), "unknown")
    stripped = text.strip()
    if not stripped:
        return ((), "unknown")
    alnum_count = sum(1 for ch in stripped if ch.isalnum())
    if alnum_count < 2:
        return ((), "unknown")

    matched: list[str] = []
    if any(p.search(stripped) for p in _SEMANTIC_PATTERNS):
        matched.append("semantic")
    if any(p.search(stripped) for p in _EPISODIC_PATTERNS):
        matched.append("episodic")
    if any(p.search(stripped) for p in _PROCEDURAL_PATTERNS):
        matched.append("procedural")

    if matched:
        return (tuple(matched), "classified")
    return ((), "unclassified")


# ---------------------------------------------------------------------------
# Future-plan detector (explicitly NO automatic reminders)
# ---------------------------------------------------------------------------

_FUTURE_PLAN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:tomorrow|next\s+week|next\s+month|later\s+today|tonight)\b", re.I),
    re.compile(r"\b(?:appointment|scheduled|planning\s+to|plan\s+to|will\s+(?:go|visit|meet|attend|call)|remind\s+me\s+maybe)\b", re.I),
    re.compile(r"\b(?:naalaiku|nalai|adutha\s+varam|poven|varuven)\b", re.I),
    re.compile(r"நாளை|அடுத்த\s*வாரம்", re.I),
)


def detect_future_plan(text: str) -> dict[str, Any]:
    """Detect whether text mentions a future plan.

    Strictly guarantees ``outgoing_reminder_created`` is always ``False``.
    """
    if not isinstance(text, str) or not text.strip():
        return {
            "is_future_plan": False,
            "outgoing_reminder_created": False,
            "matched_cue": None,
        }
    for pattern in _FUTURE_PLAN_PATTERNS:
        m = pattern.search(text)
        if m:
            return {
                "is_future_plan": True,
                "outgoing_reminder_created": False,
                "matched_cue": m.group(0),
            }
    return {
        "is_future_plan": False,
        "outgoing_reminder_created": False,
        "matched_cue": None,
    }


# ---------------------------------------------------------------------------
# SharedPreferenceLayer (zero extra LLM calls, EN/TA/Tanglish)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PreferenceRecord:
    pref_id: str
    scope_prefix: str
    tenant_id: str
    user_id: str
    profile_id: str
    agent_id: str
    namespace: str
    native_id: str | None
    rule_type: str  # "boundary" | "preference"
    field: str  # "address" | "language" | "format" | "channel" | "style" | "boundary"
    value: str
    directive: str
    raw_text: str
    created_at: str
    outgoing_reminder_created: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "pref_id": self.pref_id,
            "scope_prefix": self.scope_prefix,
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "profile_id": self.profile_id,
            "agent_id": self.agent_id,
            "namespace": self.namespace,
            "native_id": self.native_id,
            "rule_type": self.rule_type,
            "field": self.field,
            "value": self.value,
            "directive": self.directive,
            "raw_text": self.raw_text,
            "created_at": self.created_at,
            "outgoing_reminder_created": False,
        }


# Tanglish/Tamil/English extraction patterns.
# Ordering matters: negated address rules run BEFORE positive "call me X".
_TANGLISH_NO_CALL_RE = re.compile(
    r"(?:inimey?\s+|inimel\s+|enna\s+)?([A-Za-z][A-Za-z\s]{0,20}?)\s+nu\s+"
    r"(?:koopidadh\w*|koopidath\w*|koopidathinga\w*|solladh\w*)",
    re.I,
)
_TAMIL_NO_CALL_RE = re.compile(
    r"([\u0b80-\u0bffA-Za-z]+?)\s*(?:னு|என்று)\s*(?:கூப்பிடாத\S*|சொல்லாத\S*)"
)
_EN_NO_CALL_RE = re.compile(
    r"\b(?:don['’]?t|do\s+not|never|stop)\s+(?:call(?:ing)?\s+me|address(?:ing)?\s+me\s+as)\s+"
    r"([\"']?)([A-Za-z][A-Za-z0-9\s\-]{0,24}?)\1(?=[.,!?;:\n]|$|\s+(?:anymore|again|please|plz|bro|now)\b)",
    re.I,
)
_EN_CALL_ME_RE = re.compile(
    r"\b(?:call\s+me|address\s+me\s+as|prefer\s+to\s+be\s+called)\s+"
    r"([\"']?)([A-Za-z][A-Za-z0-9\s\-]{0,24}?)\1(?=[.,!?;:\n]|$|\s+(?:instead|please|plz|from\s+now)\b)",
    re.I,
)
_EN_REPLY_LANG_RE = re.compile(
    r"\b(?:reply|respond|answer|speak|talk|write)\s+(?:to\s+me\s+)?(?:only\s+)?in\s+"
    r"(tamil|english|tanglish|hindi|telugu|malayalam|kannada)\b",
    re.I,
)
_TANGLISH_REPLY_LANG_RE = re.compile(
    r"\b(tamil|english|tanglish)\s+la\s+(?:pesu\w*|sollu\w*|reply\s*pannu\w*|respond\s*pannu\w*|msg\s*pannu\w*)",
    re.I,
)
_TAMIL_REPLY_LANG_RE = re.compile(
    r"(தமிழில்|தமிழ்ல)\s*(?:பதில்|பேசு|சொல்)\S*"
)
_BULLET_POINTS_RE = re.compile(
    r"\b(?:bullet\s+points?\s+only|only\s+bullet\s+points?|use\s+bullet\s+points?|in\s+bullet\s+points?)\b",
    re.I,
)
_SHORT_REPLIES_RE = re.compile(
    r"\b(?:short\s+repl(?:y|ies)(?:\s+only)?|keep\s+it\s+(?:short|brief)|concise\s+(?:answers?|repl(?:y|ies)))\b",
    re.I,
)
_NO_VOICE_NOTES_OFFICE_RE = re.compile(
    r"\b(?:don['’]?t|do\s+not|never|no)\s+(?:send\s+)?voice\s+notes?\s+(?:at|in|during)\s+(?:the\s+)?(office|work|meetings?)\b",
    re.I,
)
_NO_VOICE_NOTES_RE = re.compile(
    r"\b(?:don['’]?t|do\s+not|never|no)\s+(?:send\s+)?voice\s+notes?\b|\bvoice\s+notes?\s+anup(?:adh|ath)\w*",
    re.I,
)
_NO_EMOJIS_RE = re.compile(r"\b(?:no\s+emojis?|don['’]?t\s+use\s+emojis?|do\s+not\s+use\s+emojis?)\b", re.I)
_TEXT_ONLY_RE = re.compile(r"\b(?:text\s+only|only\s+text\s+messages?)\b", re.I)


def extract_preferences(text: str) -> list[dict[str, str]]:
    """Deterministically detect explicit user preferences/boundaries (EN/TA/Tanglish).

    Zero LLM calls. Returns list of dicts with ``rule_type``, ``field``,
    ``value``, and ``directive``.
    """
    if not isinstance(text, str):
        return []
    raw = text.strip()
    if not raw:
        return []

    found: list[dict[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()

    def _add(rule_type: str, pref_field: str, value: str, directive: str) -> None:
        key = (pref_field, value.lower())
        if key in seen_keys:
            return
        seen_keys.add(key)
        found.append(
            {
                "rule_type": rule_type,
                "field": pref_field,
                "value": value,
                "directive": directive,
            }
        )

    # 1. Negated forms of address (EN / Tanglish / Tamil)
    has_no_call = False
    for m in _EN_NO_CALL_RE.finditer(raw):
        term = m.group(2).strip()
        if term:
            has_no_call = True
            _add(
                "boundary",
                "address",
                f"no:{term.lower()}",
                f"Do not call the user '{term}' (user: \"{raw}\")",
            )
    for m in _TANGLISH_NO_CALL_RE.finditer(raw):
        term = m.group(1).strip()
        # Drop leading filler words like "inimey enna"
        tokens = [t for t in term.split() if t.lower() not in {"inimey", "inime", "inimel", "enna", "ennai", "en"}]
        cleaned = " ".join(tokens).strip()
        if cleaned:
            has_no_call = True
            _add(
                "boundary",
                "address",
                f"no:{cleaned.lower()}",
                f"Do not call the user '{cleaned}' (user: \"{raw}\")",
            )
    for m in _TAMIL_NO_CALL_RE.finditer(raw):
        term = m.group(1).strip()
        if term:
            has_no_call = True
            _add(
                "boundary",
                "address",
                f"no:{term}",
                f"Do not call the user '{term}' (user: \"{raw}\")",
            )

    # 2. Positive form of address (skip if negated in same sentence)
    if not has_no_call:
        for m in _EN_CALL_ME_RE.finditer(raw):
            term = m.group(2).strip()
            if term:
                _add(
                    "preference",
                    "address",
                    f"use:{term.lower()}",
                    f"Call the user '{term}' (user: \"{raw}\")",
                )

    # 3. Language preference (EN / Tanglish / Tamil)
    for pattern in (_EN_REPLY_LANG_RE, _TANGLISH_REPLY_LANG_RE):
        for m in pattern.finditer(raw):
            lang = m.group(1).strip().title()
            _add(
                "preference",
                "language",
                lang.lower(),
                f"Reply in {lang} (user: \"{raw}\")",
            )
    if _TAMIL_REPLY_LANG_RE.search(raw):
        _add(
            "preference",
            "language",
            "tamil",
            f"Reply in Tamil (user: \"{raw}\")",
        )

    # 4. Format / length preferences
    if _BULLET_POINTS_RE.search(raw):
        _add(
            "preference",
            "format",
            "bullet_points_only",
            f"Use bullet points only (user: \"{raw}\")",
        )
    if _SHORT_REPLIES_RE.search(raw):
        _add(
            "preference",
            "style",
            "short_replies",
            f"Keep replies short and concise (user: \"{raw}\")",
        )

    # 5. Channel / media boundaries
    office_voice = _NO_VOICE_NOTES_OFFICE_RE.search(raw)
    if office_voice:
        ctx = office_voice.group(1).strip().lower()
        _add(
            "boundary",
            "channel",
            f"no_voice_notes_at_{ctx}",
            f"Do not send voice notes at {ctx} (user: \"{raw}\")",
        )
    elif _NO_VOICE_NOTES_RE.search(raw):
        _add(
            "boundary",
            "channel",
            "no_voice_notes",
            f"Do not send voice notes (user: \"{raw}\")",
        )
    if _NO_EMOJIS_RE.search(raw):
        _add(
            "boundary",
            "style",
            "no_emojis",
            f"Do not use emojis (user: \"{raw}\")",
        )
    if _TEXT_ONLY_RE.search(raw):
        _add(
            "boundary",
            "channel",
            "text_only",
            f"Use text messages only (user: \"{raw}\")",
        )

    return found


class SharedPreferenceLayer:
    """Engine-agnostic, zero-LLM scoped store for explicit user preferences.

    Backed by an in-memory dict keyed by ``scope.cache_prefix()`` and optionally
    mirrored to SQLite when ``sqlite_path`` is provided.
    """

    def __init__(self, *, sqlite_path: str | Path | None = None) -> None:
        self._by_scope: dict[str, list[PreferenceRecord]] = {}
        self._linked_ids: dict[str, set[str]] = {}
        self._sqlite_path: str | None = str(sqlite_path) if sqlite_path is not None else None
        if self._sqlite_path is not None:
            self._init_db()
            self._load_from_db()

    def _connect(self) -> sqlite3.Connection:
        assert self._sqlite_path is not None
        conn = sqlite3.connect(self._sqlite_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA secure_delete = ON")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shared_preferences (
                    pref_id TEXT PRIMARY KEY,
                    scope_prefix TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    profile_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    native_id TEXT,
                    rule_type TEXT NOT NULL,
                    field TEXT NOT NULL,
                    value TEXT NOT NULL,
                    directive TEXT NOT NULL,
                    raw_text TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    outgoing_reminder_created INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_shared_pref_scope ON shared_preferences(scope_prefix)"
            )
            conn.commit()

    def _load_from_db(self) -> None:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM shared_preferences ORDER BY rowid ASC").fetchall()
        self._by_scope.clear()
        for row in rows:
            rec = PreferenceRecord(
                pref_id=row["pref_id"],
                scope_prefix=row["scope_prefix"],
                tenant_id=row["tenant_id"],
                user_id=row["user_id"],
                profile_id=row["profile_id"],
                agent_id=row["agent_id"],
                namespace=row["namespace"],
                native_id=row["native_id"],
                rule_type=row["rule_type"],
                field=row["field"],
                value=row["value"],
                directive=row["directive"],
                raw_text=row["raw_text"],
                created_at=row["created_at"],
                outgoing_reminder_created=False,
            )
            self._by_scope.setdefault(rec.scope_prefix, []).append(rec)

    def capture_from_text(
        self,
        scope: Scope,
        text: str,
        *,
        native_id: str | None = None,
        native_ids: Sequence[str] | None = None,
    ) -> list[PreferenceRecord]:
        scope = _require_scope(scope)
        detected = extract_preferences(text)
        if not detected:
            return []
        ids_to_link: set[str] = set()
        if native_id is not None:
            ids_to_link.add(native_id)
        if native_ids:
            ids_to_link.update(str(i) for i in native_ids if i)
        prefix = scope.cache_prefix()
        bucket = self._by_scope.setdefault(prefix, [])
        now_iso = datetime.now(timezone.utc).isoformat()
        added: list[PreferenceRecord] = []

        for item in detected:
            existing_idx = next(
                (
                    i
                    for i, r in enumerate(bucket)
                    if r.field == item["field"] and r.value == item["value"]
                ),
                None,
            )
            if existing_idx is not None:
                prev = bucket[existing_idx]
                if ids_to_link:
                    # Preserve ALL linked native IDs so deleting one copy never orphans/drops the preference.
                    self._linked_ids.setdefault(prev.pref_id, set()).update(ids_to_link)
                added.append(prev)
                continue

            pref_id = f"pref_{uuid.uuid4().hex[:12]}"
            stored_nid = native_id if native_id is not None else (next(iter(sorted(ids_to_link))) if len(ids_to_link) == 1 else None)
            if ids_to_link:
                self._linked_ids[pref_id] = set(ids_to_link)
            rec = PreferenceRecord(
                pref_id=pref_id,
                scope_prefix=prefix,
                tenant_id=scope.tenant_id,
                user_id=scope.user_id,
                profile_id=scope.profile_id,
                agent_id=scope.agent_id,
                namespace=scope.namespace,
                native_id=native_id,
                rule_type=item["rule_type"],
                field=item["field"],
                value=item["value"],
                directive=item["directive"],
                raw_text=text.strip(),
                created_at=now_iso,
                outgoing_reminder_created=False,
            )
            bucket.append(rec)
            self._upsert_db(rec)
            added.append(rec)
        return added

    def _upsert_db(self, rec: PreferenceRecord) -> None:
        if self._sqlite_path is None:
            return
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO shared_preferences (
                    pref_id, scope_prefix, tenant_id, user_id, profile_id,
                    agent_id, namespace, native_id, rule_type, field, value,
                    directive, raw_text, created_at, outgoing_reminder_created
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    rec.pref_id,
                    rec.scope_prefix,
                    rec.tenant_id,
                    rec.user_id,
                    rec.profile_id,
                    rec.agent_id,
                    rec.namespace,
                    rec.native_id,
                    rec.rule_type,
                    rec.field,
                    rec.value,
                    rec.directive,
                    rec.raw_text,
                    rec.created_at,
                ),
            )
            conn.commit()

    def get_entries(self, scope: Scope) -> list[PreferenceRecord]:
        scope = _require_scope(scope)
        return list(self._by_scope.get(scope.cache_prefix(), ()))

    def get_active_directives(self, scope: Scope) -> tuple[str, ...]:
        return tuple(rec.directive for rec in self.get_entries(scope))

    def delete_for_memory(self, scope: Scope, native_id: str) -> int:
        scope = _require_scope(scope)
        prefix = scope.cache_prefix()
        bucket = self._by_scope.get(prefix)
        if not bucket:
            return 0
        kept: list[PreferenceRecord] = []
        removed_ids: list[str] = []
        for r in bucket:
            links = self._linked_ids.get(r.pref_id)
            if links is not None:
                if native_id in links:
                    links.discard(native_id)
                    if not links:
                        self._linked_ids.pop(r.pref_id, None)
                        removed_ids.append(r.pref_id)
                        continue
                kept.append(r)
            elif r.native_id == native_id:
                removed_ids.append(r.pref_id)
            else:
                kept.append(r)
        removed = len(removed_ids)
        if removed:
            if kept:
                self._by_scope[prefix] = kept
            else:
                self._by_scope.pop(prefix, None)
            if self._sqlite_path is not None:
                with closing(self._connect()) as conn:
                    for pid in removed_ids:
                        conn.execute(
                            "DELETE FROM shared_preferences WHERE scope_prefix = ? AND pref_id = ?",
                            (prefix, pid),
                        )
                    conn.commit()
                    conn.execute("VACUUM")
        return removed

    def forget_profile(self, scope: Scope) -> int:
        scope = _require_scope(scope)
        prefix = scope.cache_prefix()
        removed = len(self._by_scope.pop(prefix, ()))
        if self._sqlite_path is not None:
            with closing(self._connect()) as conn:
                conn.execute(
                    "DELETE FROM shared_preferences WHERE scope_prefix = ?",
                    (prefix,),
                )
                conn.commit()
        return removed

    def forget_user(self, scope: Scope) -> int:
        scope = _require_scope(scope)
        to_delete = [
            prefix
            for prefix, recs in self._by_scope.items()
            if recs
            and recs[0].tenant_id == scope.tenant_id
            and recs[0].user_id == scope.user_id
            and recs[0].namespace == scope.namespace
        ]
        removed = 0
        for prefix in to_delete:
            removed += len(self._by_scope.pop(prefix, ()))
        if self._sqlite_path is not None:
            with closing(self._connect()) as conn:
                conn.execute(
                    "DELETE FROM shared_preferences WHERE tenant_id = ? AND user_id = ? AND namespace = ?",
                    (scope.tenant_id, scope.user_id, scope.namespace),
                )
                conn.commit()
        return removed


# ---------------------------------------------------------------------------
# Companion metadata store (invalidated on update/delete)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _CompanionEntry:
    tenant_id: str
    user_id: str
    profile_id: str
    agent_id: str
    namespace: str
    data: dict[str, Any]


# ---------------------------------------------------------------------------
# Mem0NativeCommonAdapter
# ---------------------------------------------------------------------------


class Mem0NativeCommonAdapter:
    """Non-destructive common adapter wrapping any Mem0NativeEngine."""

    def __init__(
        self,
        engine: Mem0NativeEngineProtocol,
        *,
        enable_classification: bool = False,
        preference_layer: SharedPreferenceLayer | None = None,
        privacy_mode: str | None = None,
    ) -> None:
        if privacy_mode is not None and privacy_mode not in VALID_PRIVACY_MODES:
            raise ValueError(
                f"Invalid privacy_mode {privacy_mode!r}; expected 'A', 'B', or None"
            )
        self._engine = engine
        self.enable_classification = bool(enable_classification)
        self.preferences = (
            preference_layer
            if preference_layer is not None
            else SharedPreferenceLayer()
        )
        self.privacy_mode = privacy_mode
        # Keyed by (scope.cache_prefix(), native_id)
        self._companion_metadata: dict[tuple[str, str], _CompanionEntry] = {}

    # -- Companion metadata helpers --

    def set_companion_metadata(
        self, scope: Scope, memory_id: str, data: Mapping[str, Any]
    ) -> None:
        scope = _require_scope(scope)
        self._companion_metadata[(scope.cache_prefix(), memory_id)] = _CompanionEntry(
            tenant_id=scope.tenant_id,
            user_id=scope.user_id,
            profile_id=scope.profile_id,
            agent_id=scope.agent_id,
            namespace=scope.namespace,
            data=_deepcopy_dict(data),
        )

    def get_companion_metadata(
        self, scope: Scope, memory_id: str
    ) -> dict[str, Any] | None:
        scope = _require_scope(scope)
        entry = self._companion_metadata.get((scope.cache_prefix(), memory_id))
        if entry is None:
            return None
        return copy.deepcopy(entry.data)

    def _invalidate_companion_metadata(self, scope: Scope, memory_id: str) -> bool:
        return self._companion_metadata.pop((scope.cache_prefix(), memory_id), None) is not None

    # -- Conversion helpers --

    def _to_native_view(
        self, raw: Mapping[str, Any], *, rank: int | None = None
    ) -> NativeMemoryView:
        return NativeMemoryView.from_raw(raw, rank=rank)

    def _to_common_view(
        self,
        scope: Scope,
        native_view: NativeMemoryView,
    ) -> CommonMemoryView:
        if self.enable_classification:
            categories, status = classify_deterministic(native_view.text)
            lab.emit(scope, "mem0_oss", "advisory_classification", "passed", memory=native_view.native_id)
        else:
            categories, status = (), "disabled"

        nmeta = native_view.metadata
        source_evidence = None
        observed_at = (
            nmeta.get("observed_at")
            if nmeta.get("observed_at") is not None
            else native_view.created_at
        )
        expires_at = (
            native_view.expiration_date
            if native_view.expiration_date is not None
            else nmeta.get("expires_at")
        )
        history_ref = nmeta.get("history_ref") if nmeta.get("history_ref") is not None else None
        # Trusted adapter privacy_mode always wins over caller-supplied native metadata.
        privacy_perms = (
            privacy_permissions_for_mode(self.privacy_mode)
            if self.privacy_mode is not None
            else _resolve_privacy_permissions(nmeta, None)
        )
        comp_entry = self._companion_metadata.get(
            (scope.cache_prefix(), native_view.native_id)
        )
        companion_meta = copy.deepcopy(comp_entry.data) if comp_entry is not None else None

        return CommonMemoryView(
            native_id=native_view.native_id,
            scope=scope,
            text=native_view.text,
            categories=categories,
            classification_status=status,
            score=native_view.score,
            rank=native_view.rank,
            source_evidence=source_evidence,
            observed_at=observed_at,
            expires_at=expires_at,
            privacy_permissions=privacy_perms,
            history_ref=history_ref,
            companion_metadata=companion_meta,
            native_metadata=copy.deepcopy(nmeta),
        )

    def _extract_result_rows(self, native_result: Any) -> list[dict[str, Any]]:
        if isinstance(native_result, Mapping):
            rows = native_result.get("results")
            if isinstance(rows, list):
                return [dict(r) for r in rows if isinstance(r, Mapping)]
            if "id" in native_result or "memory" in native_result or "text" in native_result:
                return [dict(native_result)]
        elif isinstance(native_result, list):
            return [dict(r) for r in native_result if isinstance(r, Mapping)]
        return []

    # -- Context builder (shared preferences ALWAYS included) --

    def build_reply_context(
        self,
        scope: Scope,
        memories: Sequence[CommonMemoryView | NativeMemoryView],
    ) -> ReplyContextBlock:
        scope = _require_scope(scope)
        memory_lines: list[str] = []
        native_ids: list[str] = []
        for item in memories:
            memory_lines.append(item.text)
            native_ids.append(item.native_id)

        active_prefs = self.preferences.get_active_directives(scope)
        sections: list[str] = []
        if active_prefs:
            pref_block = "\n".join(f"- {p}" for p in active_prefs)
            sections.append(f"Active Preferences:\n{pref_block}")
        if memory_lines:
            mem_block = "\n".join(f"- {line}" for line in memory_lines)
            sections.append(f"Memories:\n{mem_block}")
        context_text = "\n\n".join(sections)

        return ReplyContextBlock(
            memory_lines=tuple(memory_lines),
            active_preferences=active_prefs,
            context_text=context_text,
            token_estimate=_estimate_tokens(context_text),
            native_ids=tuple(native_ids),
        )

    def retrieve_context(
        self,
        scope: Scope,
        query: str,
        *,
        top_k: int = 20,
        threshold: float = 0.0,
        filters: Mapping[str, Any] | None = None,
        explain: bool = True,
        show_expired: bool = False,
    ) -> ReplyContextBlock:
        """Search and build ReplyContextBlock with active preferences always included."""
        views = self.search(
            scope,
            query,
            top_k=top_k,
            threshold=threshold,
            filters=filters,
            explain=explain,
            show_expired=show_expired,
        )
        return self.build_reply_context(scope, views)

    # -- 11 Core Adapter Operations --

    def ingest_messages(
        self,
        scope: Scope,
        messages: Sequence[Mapping[str, Any]],
        *,
        metadata: Mapping[str, Any] | None = None,
        expiration_date: str | None = None,
        companion_metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """1. Ingest messages into native engine and capture explicit preferences.

        Zero extra LLM calls. Future plans never auto-create outgoing reminders.
        """
        scope = _require_scope(scope)
        native_result = self._engine.add_messages(
            scope,
            messages,
            metadata=metadata,
            expiration_date=expiration_date,
        )
        rows = self._extract_result_rows(native_result)
        native_ids = [_extract_native_id(r) for r in rows if _extract_native_id(r)]

        # Attach optional companion metadata separately (never mutates native metadata)
        if companion_metadata is not None:
            for nid in native_ids:
                self.set_companion_metadata(scope, nid, companion_metadata)

        # Capture explicit preferences from user-role messages (even if Mem0 returned []).
        # Link to ALL extracted native_ids so preferences persist until all linked records are deleted.
        captured: list[PreferenceRecord] = []
        future_plans: list[dict[str, Any]] = []
        for msg in messages:
            if not isinstance(msg, Mapping):
                continue
            role = str(msg.get("role", "user")).lower()
            if role != "user":
                continue
            content = msg.get("content")
            if not isinstance(content, str):
                continue
            captured.extend(
                self.preferences.capture_from_text(
                    scope,
                    content,
                    native_id=(native_ids[0] if len(native_ids) == 1 else None),
                    native_ids=native_ids if native_ids else None,
                )
            )
            plan_info = detect_future_plan(content)
            if plan_info["is_future_plan"]:
                future_plans.append(plan_info)

        views = [
            self._to_common_view(scope, self._to_native_view(r, rank=idx))
            for idx, r in enumerate(rows)
        ]

        return {
            "native_result": native_result,
            "native_ids": native_ids,
            "views": views,
            "preferences_captured": [p.to_dict() for p in captured],
            "future_plan_detected": bool(future_plans),
            "future_plans": future_plans,
            "outgoing_reminder_created": False,
        }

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
    ) -> list[CommonMemoryView]:
        """2. Search native engine preserving exact ordering, scores, and text.

        Zero extra LLM calls, zero extra embedding calls, zero extra storage writes.
        """
        scope = _require_scope(scope)
        raw_results = self._engine.search(
            scope,
            query,
            top_k=top_k,
            threshold=threshold,
            filters=filters,
            explain=explain,
            show_expired=show_expired,
        )
        return [
            self._to_common_view(scope, self._to_native_view(raw, rank=idx))
            for idx, raw in enumerate(raw_results)
        ]

    def get_memory(self, scope: Scope, memory_id: str) -> CommonMemoryView | None:
        """3. Fetch a single memory by native ID without inventing unknown fields."""
        scope = _require_scope(scope)
        raw = self._engine.get(scope, memory_id)
        if raw is None:
            return None
        return self._to_common_view(scope, self._to_native_view(raw))

    def list_memories(self, scope: Scope, *, limit: int | None = None) -> list[CommonMemoryView]:
        """4. List all memories in scope preserving order and unclassified items."""
        scope = _require_scope(scope)
        raw_list = self._engine.get_all(scope, limit=limit)
        return [
            self._to_common_view(scope, self._to_native_view(raw, rank=idx))
            for idx, raw in enumerate(raw_list)
        ]

    def update_memory(
        self,
        scope: Scope,
        memory_id: str,
        *,
        text: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        companion_metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """5. Update a memory and invalidate stale companion metadata when text edits."""
        scope = _require_scope(scope)
        if text is not None and not str(text).strip():
            raise ValueError("Updated memory text must not be empty.")
        invalidated = False
        preferences_removed = 0
        preferences_captured: list[PreferenceRecord] = []

        # Run engine update FIRST so companion metadata and preferences are never destroyed on failure.
        native_result = self._engine.update(
            scope,
            memory_id,
            text=text,
            metadata=metadata,
        )

        if text is not None:
            invalidated = self._invalidate_companion_metadata(scope, memory_id)
            preferences_removed = self.preferences.delete_for_memory(scope, memory_id)
            preferences_captured = self.preferences.capture_from_text(
                scope, text, native_id=memory_id
            )

        if companion_metadata is not None:
            self.set_companion_metadata(scope, memory_id, companion_metadata)

        rows = self._extract_result_rows(native_result)
        updated_view: CommonMemoryView | None = None
        if rows:
            first = rows[0]
            if _extract_native_id(first) or "memory" in first or "text" in first:
                updated_view = self._to_common_view(scope, self._to_native_view(first))

        return {
            "native_result": native_result,
            "native_id": memory_id,
            "memory": updated_view,
            "companion_metadata_invalidated": invalidated,
            "preferences_removed": preferences_removed,
            "preferences_captured": [p.to_dict() for p in preferences_captured],
            "outgoing_reminder_created": False,
        }

    def delete_memory(self, scope: Scope, memory_id: str) -> dict[str, Any]:
        """6. Delete a memory and immediately invalidate companion metadata & linked prefs."""
        scope = _require_scope(scope)
        native_result = self._engine.delete(scope, memory_id)
        invalidated = self._invalidate_companion_metadata(scope, memory_id)
        prefs_removed = self.preferences.delete_for_memory(scope, memory_id)
        return {
            "native_result": native_result,
            "native_id": memory_id,
            "companion_metadata_invalidated": invalidated,
            "preferences_removed": prefs_removed,
        }

    def forget_user(self, scope: Scope) -> dict[str, Any]:
        """7. Delete all memories, companion metadata, and preferences for this user.

        Strictly scoped to ``(tenant_id, user_id, namespace)``.
        """
        scope = _require_scope(scope)
        native_result = self._engine.delete_scope(scope, user_level=True)
        stale_keys = [
            key
            for key, entry in self._companion_metadata.items()
            if entry.tenant_id == scope.tenant_id
            and entry.user_id == scope.user_id
            and entry.namespace == scope.namespace
        ]
        for key in stale_keys:
            self._companion_metadata.pop(key, None)
        prefs_removed = self.preferences.forget_user(scope)
        return {
            "native_result": native_result,
            "scope_level": "user",
            "companion_metadata_removed": len(stale_keys),
            "preferences_removed": prefs_removed,
        }

    def forget_profile(self, scope: Scope) -> dict[str, Any]:
        """8. Delete memories, companion metadata, and preferences for this profile only."""
        scope = _require_scope(scope)
        prefix = scope.cache_prefix()
        native_result = self._engine.delete_scope(scope, user_level=False)
        stale_keys = [key for key in self._companion_metadata if key[0] == prefix]
        for key in stale_keys:
            self._companion_metadata.pop(key, None)
        prefs_removed = self.preferences.forget_profile(scope)
        return {
            "native_result": native_result,
            "scope_level": "profile",
            "companion_metadata_removed": len(stale_keys),
            "preferences_removed": prefs_removed,
        }

    def export_memories(self, scope: Scope, *, limit: int | None = None) -> dict[str, Any]:
        """9. Export scoped memories and active preferences without mutation."""
        scope = _require_scope(scope)
        views = self.list_memories(scope, limit=limit)
        prefs = self.preferences.get_entries(scope)
        return {
            "schema_version": SCHEMA_VERSION,
            "scope": scope.to_safe_dict(),
            "count": len(views),
            "memories": [v.to_dict() for v in views],
            "active_preferences": [p.to_dict() for p in prefs],
            "privacy_mode": self.privacy_mode,
            "privacy_permissions": privacy_permissions_for_mode(self.privacy_mode),
        }

    def inspect_memory(self, scope: Scope, memory_id: str) -> dict[str, Any] | None:
        """10. Inspect native view, common view, history, and companion metadata."""
        scope = _require_scope(scope)
        raw = self._engine.get(scope, memory_id)
        if raw is None:
            return None
        native_view = self._to_native_view(raw)
        common_view = self._to_common_view(scope, native_view)
        hist = self._engine.history(scope, memory_id)
        return {
            "native": native_view.to_dict(),
            "common": common_view.to_dict(),
            "history": copy.deepcopy(hist),
            "history_ref": common_view.history_ref,
            "companion_metadata": copy.deepcopy(common_view.companion_metadata),
            "classification_enabled": self.enable_classification,
        }

    def get_capabilities(self) -> dict[str, Any]:
        """11. Report merged native + common adapter capabilities."""
        native_caps = _deepcopy_dict(self._engine.get_capabilities())
        return {
            "adapter": "mem0_native_common_adapter",
            "schema_version": SCHEMA_VERSION,
            "native_capabilities": native_caps,
            "classification_enabled": self.enable_classification,
            "classification_mode": "deterministic_zero_llm",
            "shared_preference_layer": True,
            "auto_reminders_from_future_plans": False,
            "preserves_native_ranking": True,
            "preserves_native_scores": True,
            "preserves_native_text": True,
            "preserves_unclassified": True,
            "privacy_mode": self.privacy_mode,
            "extra_llm_calls": 0,
            "extra_embedding_calls": 0,
        }
