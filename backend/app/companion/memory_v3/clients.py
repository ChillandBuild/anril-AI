"""Generic client configuration, permission enforcement, and synthetic client factories for memory_v3.

All client-specific behavior (default language, persona rules, memory permissions, sensitivity
policy, TTLs, app-data mapping, and scoped domain tools) lives inside `ClientConfig` data objects
or explicit scoped tools in this module — never inside the shared store, search, or reply engine.

Offline only (₹0 spend): zero live provider calls, zero network access, zero real customer data.
NOTE: Native Tamil and Tanglish speaker quality review is deferred to live evaluation.
"""
from __future__ import annotations

import copy
import hashlib
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from app.companion.languages import LANGUAGES, OTHER_LANGUAGES, read_language
from app.companion.memory_v3.contracts import (
    AmbiguityState,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    MemoryV3Error,
    Provenance,
    ReplyDecision,
    RetrievalResult,
    Scope,
    ScopeError,
    Sensitivity,
    StageStatus,
    TraceCollector,
    ValidationFailureError,
    WriterOp,
    WriterOpType,
    utcnow,
)
from app.companion.memory_v3.memory_search import HybridMemorySearch
from app.companion.memory_v3.memory_store import LocalMemoryStore, ensure_utc, require_scope
from app.companion.memory_v3.reply_policy import (
    ProviderCallable,
    detect_mixed_script,
    has_tamil_script,
    needs_safety_followup,
    resolve_reply_language,
    run_reply_with_recovery,
)

# ---------------------------------------------------------------------------
# Errors & Type Aliases
# ---------------------------------------------------------------------------

AppDataMapper = Callable[[Scope, dict[str, Any], str, datetime, str], Sequence[MemoryRecord]]

_LANG_NAME_TO_CODE = {v.lower(): k for k, v in LANGUAGES.items()} | {
    v.lower(): k for k, v in OTHER_LANGUAGES.items()
}


class PermissionDeniedError(MemoryV3Error):
    """Raised when a client configuration blocks a memory kind or tool."""


class UnknownClientError(MemoryV3Error):
    """Raised when a client key or tenant ID is not registered in `ClientRegistry`."""


# ---------------------------------------------------------------------------
# Validation & Language Helpers
# ---------------------------------------------------------------------------


def _require_non_empty(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationFailureError(f"{name!r} must be a non-empty string, got {value!r}")
    return value.strip()


def _normalize_lang_code(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValidationFailureError(f"Language code must be non-empty string or None, got {value!r}")
    raw = value.strip()
    lowered = raw.lower()
    if lowered in LANGUAGES or lowered in OTHER_LANGUAGES:
        return lowered
    try:
        code, name = read_language(raw)
    except ValueError as exc:
        raise ValidationFailureError(f"Unsupported language code/name: {value!r}") from exc
    if code:
        return code
    resolved = _LANG_NAME_TO_CODE.get(name.lower())
    if not resolved:
        raise ValidationFailureError(f"Unsupported language code/name: {value!r}")
    return resolved


# Explicit user language request patterns — deliberately strict so casual script switching
# (e.g., typing a Tamil-script message to a Tanglish companion) does NOT flip the preference.
_EXPLICIT_LANG_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(?:reply|respond|talk|speak|write|chat|message|answer|switch|use)\s+"
            r"(?:to\s+me\s+)?(?:only\s+)?in\s+tanglish\b"
            r"|\btanglish\s+(?:la|le|il)\s+(?:pesu|pesunga|reply|sollu|sollunga|anuppu)\b"
            r"|\btamil\s+in\s+(?:english|roman|latin)\s+letters\b",
            re.IGNORECASE,
        ),
        "ta-en",
    ),
    (
        re.compile(
            r"\b(?:reply|respond|talk|speak|write|chat|message|answer|switch|use)\s+"
            r"(?:to\s+me\s+)?(?:only\s+)?in\s+tamil(?:\s+script)?\b"
            r"|\btamil\s+script\s+(?:la|le|il)\s+(?:pesu|pesunga|reply|sollu|sollunga|anuppu|ezhuthu)\b"
            r"|\btamil\s+(?:la|le|il)\s+(?:pesu|pesunga|reply|sollu|sollunga|anuppu)\b"
            r"|தமிழில்\s+(?:பேசு|பேசுங்கள்|பதில்\s*(?:அளி|சொல்லு|அனுப்பு))",
            re.IGNORECASE,
        ),
        "ta",
    ),
    (
        re.compile(
            r"\b(?:reply|respond|talk|speak|write|chat|message|answer|switch|use)\s+"
            r"(?:to\s+me\s+)?(?:only\s+)?in\s+english\b"
            r"|\benglish\s+(?:la|le|il|mein)\s+(?:pesu|pesunga|reply|sollu|sollunga|baat\s+karo|bolo)\b",
            re.IGNORECASE,
        ),
        "en",
    ),
    (
        re.compile(
            r"\b(?:reply|respond|talk|speak|write|chat|message|answer|switch|use)\s+"
            r"(?:to\s+me\s+)?(?:only\s+)?in\s+hindi\b"
            r"|\bhindi\s+mein\s+(?:baat\s+karo|bolo|reply\s+karo|jawab\s+do)\b"
            r"|हिंदी\s+में\s+(?:बात|जवाब|बोलो|लिखो)",
            re.IGNORECASE,
        ),
        "hi",
    ),
)

_EMOTIONAL_DISTRESS_RE = re.compile(
    r"\b(?:scared|afraid|alone|lonely|hopeless|overwhelmed|crying|panick?(?:ing|ed)?|"
    r"can'?t\s+cope|exhausted|hurt(?:ing)?|heartbroken|stressed|depressed|anxious|"
    r"bayam(?:a|aa)?|kashtam(?:a|aa)?|azhudh?en|valikkudhu|mudiyala|romba\s+stress|"
    r"thaniya\s+irukk|mana\s+kashtam)\b|"
    r"பயம்|கஷ்டம்|அழுதேன்|வலிக்குது|தனியா|மன\s*கஷ்டம்",
    re.IGNORECASE,
)


def detect_explicit_language_request(message: str | None) -> str | None:
    """Return a language code ONLY on an explicit user request to switch reply language.

    Merely writing in Tamil script or mixing English/Tamil returns `None`.
    """
    text = (message or "").strip()
    if not text:
        return None
    for pattern, code in _EXPLICIT_LANG_PATTERNS:
        if pattern.search(text):
            return code
    return None


def detect_emotional_followup_trigger(
    message: str | None,
    *,
    active_safety_records: Sequence[MemoryRecord] = (),
    resolved: bool = False,
) -> bool:
    """Return True when an emotional/safety follow-up should be flagged for a client."""
    if resolved:
        return False
    if active_safety_records:
        return True
    if needs_safety_followup(message, unresolved_safety_active=False, resolved=resolved):
        return True
    return bool(_EMOTIONAL_DISTRESS_RE.search(message or ""))


# ---------------------------------------------------------------------------
# Immutable Client Configuration Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MemoryPermissions:
    """Per-client memory capability boundaries enforced on every read and write."""

    allowed_kinds: frozenset[MemoryKind]
    allow_cross_agent_share: bool = False
    allow_predictions: bool = False
    allow_birth_data: bool = False
    allow_safety_state: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.allowed_kinds, frozenset):
            object.__setattr__(self, "allowed_kinds", frozenset(self.allowed_kinds))
        if not self.allowed_kinds:
            raise ValidationFailureError("MemoryPermissions.allowed_kinds cannot be empty")
        for kind in self.allowed_kinds:
            if not isinstance(kind, MemoryKind):
                raise ValidationFailureError(f"Invalid MemoryKind in allowed_kinds: {kind!r}")
        if MemoryKind.PREDICTION in self.allowed_kinds and not self.allow_predictions:
            raise ValidationFailureError(
                "MemoryKind.PREDICTION in allowed_kinds requires allow_predictions=True"
            )
        if MemoryKind.BIRTH_DATA in self.allowed_kinds and not self.allow_birth_data:
            raise ValidationFailureError(
                "MemoryKind.BIRTH_DATA in allowed_kinds requires allow_birth_data=True"
            )
        if MemoryKind.SAFETY_STATE in self.allowed_kinds and not self.allow_safety_state:
            raise ValidationFailureError(
                "MemoryKind.SAFETY_STATE in allowed_kinds requires allow_safety_state=True"
            )

    def allows_kind(self, kind: MemoryKind) -> bool:
        if kind not in self.allowed_kinds:
            return False
        if kind == MemoryKind.PREDICTION and not self.allow_predictions:
            return False
        if kind == MemoryKind.BIRTH_DATA and not self.allow_birth_data:
            return False
        if kind == MemoryKind.SAFETY_STATE and not self.allow_safety_state:
            return False
        return True

    def assert_kind_allowed(self, kind: MemoryKind, *, client_key: str) -> None:
        if not self.allows_kind(kind):
            raise PermissionDeniedError(
                f"Client {client_key!r} is not permitted to store or retrieve {kind.value!r}"
            )


@dataclass(frozen=True)
class SensitivityPolicy:
    """Per-client data classification and safety TTL policy."""

    default_sensitivity: Sensitivity = Sensitivity.NORMAL
    restricted_kinds: frozenset[MemoryKind] = frozenset()
    safety_ttl_hours: int | None = 24
    birth_data_protected: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.default_sensitivity, Sensitivity):
            raise ValidationFailureError(
                f"default_sensitivity must be Sensitivity, got {self.default_sensitivity!r}"
            )
        if not isinstance(self.restricted_kinds, frozenset):
            object.__setattr__(self, "restricted_kinds", frozenset(self.restricted_kinds))
        for kind in self.restricted_kinds:
            if not isinstance(kind, MemoryKind):
                raise ValidationFailureError(f"Invalid MemoryKind in restricted_kinds: {kind!r}")
        if self.safety_ttl_hours is not None and (
            not isinstance(self.safety_ttl_hours, int) or self.safety_ttl_hours <= 0
        ):
            raise ValidationFailureError(
                f"safety_ttl_hours must be a positive int or None, got {self.safety_ttl_hours!r}"
            )

    def resolve_sensitivity(
        self,
        kind: MemoryKind,
        requested: Sensitivity | None = None,
    ) -> Sensitivity:
        if kind == MemoryKind.BIRTH_DATA and self.birth_data_protected:
            return Sensitivity.PROTECTED_BIRTH
        if kind == MemoryKind.SAFETY_STATE:
            return Sensitivity.RESTRICTED_SAFETY
        if requested in (Sensitivity.RESTRICTED_SAFETY, Sensitivity.PROTECTED_BIRTH):
            return requested
        if kind in self.restricted_kinds:
            if requested is None or requested == Sensitivity.NORMAL:
                return Sensitivity.PERSONAL
            return requested
        return requested if requested is not None else self.default_sensitivity


@dataclass(frozen=True)
class WriterConfig:
    """Per-client background writer configuration."""

    enabled: bool = True
    model_id: str = "gemini-3.1-flash-lite"
    batch_size: int = 20
    max_tokens: int = 1024
    allow_auto_extract: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "model_id", _require_non_empty("writer_config.model_id", self.model_id))
        if not isinstance(self.batch_size, int) or self.batch_size < 1:
            raise ValidationFailureError("writer_config.batch_size must be >= 1")
        if not isinstance(self.max_tokens, int) or self.max_tokens < 1:
            raise ValidationFailureError("writer_config.max_tokens must be >= 1")


@dataclass(frozen=True)
class ClientConfig:
    """Immutable, validated per-client configuration for the shared memory_v3 runtime."""

    client_key: str
    tenant_id: str
    business_name: str
    agent_id: str
    agent_name: str
    use_case: str
    default_language: str
    persona_summary: str
    memory_permissions: MemoryPermissions
    sensitivity_policy: SensitivityPolicy
    app_language_override: str | None = None
    persona_rules: tuple[str, ...] = ()
    retention_days: int = 365
    memory_engine: str = "card"
    writer_config: WriterConfig = field(default_factory=WriterConfig)
    reply_model_id: str = "gemini-3.1-flash-lite"
    allowed_tools: frozenset[str] = frozenset()
    app_data_mapper: AppDataMapper | None = None
    emotional_followup_enabled: bool = False
    listening_only_default: bool = False
    no_closing_questions_default: bool = False
    disagree_respectfully: bool = False
    token_budget: int = 800

    def __post_init__(self) -> None:
        object.__setattr__(self, "client_key", _require_non_empty("client_key", self.client_key))
        object.__setattr__(self, "tenant_id", _require_non_empty("tenant_id", self.tenant_id))
        object.__setattr__(self, "business_name", _require_non_empty("business_name", self.business_name))
        object.__setattr__(self, "agent_id", _require_non_empty("agent_id", self.agent_id))
        object.__setattr__(self, "agent_name", _require_non_empty("agent_name", self.agent_name))
        object.__setattr__(self, "use_case", _require_non_empty("use_case", self.use_case))
        object.__setattr__(self, "persona_summary", _require_non_empty("persona_summary", self.persona_summary))
        object.__setattr__(self, "memory_engine", _require_non_empty("memory_engine", self.memory_engine))
        object.__setattr__(self, "reply_model_id", _require_non_empty("reply_model_id", self.reply_model_id))

        norm_default = _normalize_lang_code(self.default_language)
        assert norm_default is not None
        object.__setattr__(self, "default_language", norm_default)
        if self.app_language_override is not None:
            object.__setattr__(
                self, "app_language_override", _normalize_lang_code(self.app_language_override)
            )

        if not isinstance(self.persona_rules, tuple):
            object.__setattr__(self, "persona_rules", tuple(self.persona_rules))
        if not isinstance(self.allowed_tools, frozenset):
            object.__setattr__(self, "allowed_tools", frozenset(self.allowed_tools))
        if not isinstance(self.memory_permissions, MemoryPermissions):
            raise ValidationFailureError("memory_permissions must be a MemoryPermissions instance")
        if not isinstance(self.sensitivity_policy, SensitivityPolicy):
            raise ValidationFailureError("sensitivity_policy must be a SensitivityPolicy instance")
        if not isinstance(self.writer_config, WriterConfig):
            raise ValidationFailureError("writer_config must be a WriterConfig instance")
        if not isinstance(self.retention_days, int) or self.retention_days <= 0:
            raise ValidationFailureError("retention_days must be a positive integer")
        if not isinstance(self.token_budget, int) or self.token_budget < 64:
            raise ValidationFailureError("token_budget must be >= 64")
        if self.app_data_mapper is not None and not callable(self.app_data_mapper):
            raise ValidationFailureError("app_data_mapper must be callable or None")

    def validate_scope(self, scope: Scope) -> Scope:
        """Verify that trusted `Scope` belongs to this client's tenant and agent."""
        require_scope(scope)
        if scope.tenant_id != self.tenant_id:
            raise ScopeError(
                f"Tenant mismatch for client {self.client_key!r}: "
                f"expected {self.tenant_id!r}, got {scope.tenant_id!r}"
            )
        if scope.agent_id != self.agent_id:
            raise ScopeError(
                f"Agent mismatch for client {self.client_key!r}: "
                f"expected {self.agent_id!r}, got {scope.agent_id!r}"
            )
        return scope

    def assert_tool_allowed(self, tool_name: str) -> None:
        if tool_name not in self.allowed_tools:
            raise PermissionDeniedError(
                f"Tool {tool_name!r} is not allowed for client {self.client_key!r}"
            )

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "client_key": self.client_key,
            "tenant_id": self.tenant_id,
            "business_name": self.business_name,
            "agent_id": self.agent_id,
            "agent_name": self.agent_name,
            "use_case": self.use_case,
            "default_language": self.default_language,
            "app_language_override": self.app_language_override,
            "memory_engine": self.memory_engine,
            "reply_model_id": self.reply_model_id,
            "retention_days": self.retention_days,
            "allowed_kinds": sorted(k.value for k in self.memory_permissions.allowed_kinds),
            "allow_cross_agent_share": self.memory_permissions.allow_cross_agent_share,
            "allow_predictions": self.memory_permissions.allow_predictions,
            "allow_birth_data": self.memory_permissions.allow_birth_data,
            "allow_safety_state": self.memory_permissions.allow_safety_state,
            "safety_ttl_hours": self.sensitivity_policy.safety_ttl_hours,
            "birth_data_protected": self.sensitivity_policy.birth_data_protected,
            "allowed_tools": sorted(self.allowed_tools),
            "emotional_followup_enabled": self.emotional_followup_enabled,
        }


# ---------------------------------------------------------------------------
# Client Registry
# ---------------------------------------------------------------------------


class ClientRegistry:
    """Explicit registry mapping `client_key` and `tenant_id` to `ClientConfig`."""

    def __init__(self, configs: Sequence[ClientConfig] = ()) -> None:
        self._by_key: dict[str, ClientConfig] = {}
        self._by_tenant: dict[str, ClientConfig] = {}
        for config in configs:
            self.register(config)

    def register(self, config: ClientConfig) -> None:
        if not isinstance(config, ClientConfig):
            raise ValidationFailureError(f"Expected ClientConfig, got {type(config).__name__}")
        existing_key = self._by_key.get(config.client_key)
        if existing_key is not None and existing_key != config:
            raise ValidationFailureError(f"Duplicate client_key registration: {config.client_key!r}")
        existing_tenant = self._by_tenant.get(config.tenant_id)
        if existing_tenant is not None and existing_tenant != config:
            raise ValidationFailureError(f"Duplicate tenant_id registration: {config.tenant_id!r}")
        self._by_key[config.client_key] = config
        self._by_tenant[config.tenant_id] = config

    def get_by_key(self, client_key: str) -> ClientConfig:
        cfg = self._by_key.get(client_key)
        if cfg is None:
            raise UnknownClientError(f"Unknown client_key: {client_key!r}")
        return cfg

    def get_by_tenant(self, tenant_id: str) -> ClientConfig:
        cfg = self._by_tenant.get(tenant_id)
        if cfg is None:
            raise UnknownClientError(f"Unknown tenant_id: {tenant_id!r}")
        return cfg

    def resolve(self, identifier: str) -> ClientConfig:
        cfg = self._by_key.get(identifier) or self._by_tenant.get(identifier)
        if cfg is None:
            raise UnknownClientError(f"Unknown client identifier: {identifier!r}")
        return cfg

    def list_clients(self) -> tuple[ClientConfig, ...]:
        return tuple(self._by_key.values())


# ---------------------------------------------------------------------------
# Context & Turn Output Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ClientContext:
    """Strictly scoped, permission-filtered, provenance-separated context for one turn."""

    config: ClientConfig
    scope: Scope
    language: str
    language_source: str  # "app_override" | "user_preference" | "agent_default"
    prompt_sections: dict[str, str]
    assembled_prompt: str
    retrieval: RetrievalResult
    personal_fact_records: tuple[MemoryRecord, ...]
    prediction_records: tuple[MemoryRecord, ...]
    app_data_records: tuple[MemoryRecord, ...]
    birth_data_records: tuple[MemoryRecord, ...]
    safety_records: tuple[MemoryRecord, ...]
    safety_followup_required: bool
    emotional_followup_triggered: bool
    detected_input_script: dict[str, int]
    casual_script_switch_detected: bool
    explicit_language_preference: str | None
    as_of: datetime


@dataclass(frozen=True)
class TurnResult:
    """Result of executing one turn through the single shared `handle_client_turn` path."""

    config: ClientConfig
    scope: Scope
    context: ClientContext
    reply: ReplyDecision
    language_used: str
    language_source: str
    stored_records: tuple[MemoryRecord, ...]
    app_data_ingested: tuple[MemoryRecord, ...]
    safety_followup_required: bool
    emotional_followup_triggered: bool
    trace: TraceCollector


# ---------------------------------------------------------------------------
# Permission-Enforced Storage Helpers
# ---------------------------------------------------------------------------


def _apply_policy_to_record(
    config: ClientConfig,
    scope: Scope,
    record: MemoryRecord,
    ts: datetime,
) -> MemoryRecord:
    config.validate_scope(scope)
    scope.assert_matches(record.scope)
    config.memory_permissions.assert_kind_allowed(record.kind, client_key=config.client_key)

    resolved_sens = config.sensitivity_policy.resolve_sensitivity(record.kind, record.sensitivity)
    expires_at = record.expires_at
    if (
        (record.kind == MemoryKind.SAFETY_STATE or resolved_sens == Sensitivity.RESTRICTED_SAFETY)
        and expires_at is None
        and config.sensitivity_policy.safety_ttl_hours is not None
    ):
        expires_at = ts + timedelta(hours=config.sensitivity_policy.safety_ttl_hours)

    # AI predictions must never masquerade as verified user facts.
    provenance = record.provenance
    if record.kind == MemoryKind.PREDICTION:
        provenance = Provenance.AI_PREDICTION

    return replace(
        record,
        scope=scope,
        sensitivity=resolved_sens,
        expires_at=expires_at,
        provenance=provenance,
    )


def write_record_for_client(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    record: MemoryRecord,
    *,
    now: datetime | None = None,
) -> MemoryRecord:
    """Persist a single `MemoryRecord` after enforcing client scope, permissions, and sensitivity."""
    ts = ensure_utc(now or utcnow())
    normalized = _apply_policy_to_record(config, scope, record, ts)
    return store.save_record(scope, normalized, now=ts)


def _apply_policy_to_writer_op(
    config: ClientConfig,
    op: WriterOp,
    ts: datetime,
) -> WriterOp:
    if op.op == WriterOpType.NOOP:
        return op
    config.memory_permissions.assert_kind_allowed(op.kind, client_key=config.client_key)
    resolved_sens = config.sensitivity_policy.resolve_sensitivity(op.kind, op.sensitivity)
    expires_at = op.expires_at
    if (
        (op.kind == MemoryKind.SAFETY_STATE or resolved_sens == Sensitivity.RESTRICTED_SAFETY)
        and expires_at is None
        and config.sensitivity_policy.safety_ttl_hours is not None
    ):
        expires_at = ts + timedelta(hours=config.sensitivity_policy.safety_ttl_hours)
    provenance = Provenance.AI_PREDICTION if op.kind == MemoryKind.PREDICTION else op.provenance
    return replace(op, sensitivity=resolved_sens, expires_at=expires_at, provenance=provenance)


def _read_stored_language_preference(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    ts: datetime,
) -> str | None:
    if not config.memory_permissions.allows_kind(MemoryKind.COMMUNICATION_RULE):
        return None
    rules = store.list_records(
        scope,
        now=ts,
        include_deleted=False,
        include_expired=False,
        include_superseded=False,
        include_tentative=False,
        kinds={MemoryKind.COMMUNICATION_RULE},
    )
    pref_records = [r for r in rules if r.slot == "preferred_reply_language" and r.value.strip()]
    if not pref_records:
        return None
    pref_records.sort(key=lambda r: (r.observed_at, r.version, r.id), reverse=True)
    return pref_records[0].value.strip()


def _resolve_language_with_source(
    config: ClientConfig,
    *,
    latest_user_preference: str | None,
) -> tuple[str, str]:
    resolved = resolve_reply_language(
        app_override=config.app_language_override,
        latest_user_preference=latest_user_preference,
        agent_default=config.default_language,
    )
    if config.app_language_override is not None:
        return resolved, "app_override"
    if latest_user_preference is not None:
        return resolved, "user_preference"
    return resolved, "agent_default"


def _ingest_app_data(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    app_data: dict[str, Any] | None,
    *,
    source_message_id: str,
    now: datetime,
    language: str,
    persist: bool,
) -> list[MemoryRecord]:
    if not app_data or config.app_data_mapper is None:
        return []
    mapped = list(config.app_data_mapper(scope, app_data, source_message_id, now, language))
    ingested: list[MemoryRecord] = []
    for rec in mapped:
        scope.assert_matches(rec.scope)
        if rec.provenance != Provenance.APP_DATA:
            raise ValidationFailureError(
                f"app_data_mapper for {config.client_key!r} must emit Provenance.APP_DATA, "
                f"got {rec.provenance.value!r}"
            )
        normalized = _apply_policy_to_record(config, scope, rec, now)
        if persist:
            saved = store.save_record(scope, normalized, now=now)
            ingested.append(saved)
        else:
            ingested.append(normalized)
    return ingested


def _format_record_lines(records: Sequence[MemoryRecord], *, label_prefix: str = "") -> str:
    lines: list[str] = []
    for rec in records:
        prefix = f"{label_prefix} " if label_prefix else ""
        date_str = (rec.effective_at or rec.observed_at).strftime("%Y-%m-%d")
        subj = f" subject={rec.subject}" if rec.subject else ""
        lines.append(
            f"- {prefix}[{date_str}] ({rec.kind.value}, prov={rec.provenance.value},"
            f" src={rec.source_message_id}{subj}) {rec.value}"
        )
    return "\n".join(lines)


def _offline_default_reply(context: ClientContext) -> str:
    """Deterministic zero-network stub reply used when no custom provider is supplied."""
    lang = context.language
    if context.safety_followup_required:
        if lang == "ta":
            return "நீங்க இப்போ பாதுகாப்பாக இருக்கீங்களா?"
        if lang == "ta-en":
            return "Neenga ippo safe-ah irukkeengala?"
        if lang == "hi":
            return "Kya aap abhi surakshit hain?"
        return "Are you safe right now?"
    if lang == "ta":
        return "உங்கள் தகவல் பெறப்பட்டது. தொடரலாமா?"
    if lang == "ta-en":
        return "Puriyudhu, naan ketta vishayathai note pannikitten."
    if lang == "hi":
        return "Aapka sandesh mil gaya hai."
    return "Got it. I have noted that for this conversation."


def _dedupe_records(records: Sequence[MemoryRecord]) -> tuple[MemoryRecord, ...]:
    seen: dict[str, MemoryRecord] = {}
    for rec in records:
        seen[rec.id] = rec
    ordered = sorted(seen.values(), key=lambda r: (r.observed_at, r.version, r.id))
    return tuple(ordered)


# ---------------------------------------------------------------------------
# Shared Generic Application Path
# ---------------------------------------------------------------------------


def build_context_for_client(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    search: HybridMemorySearch,
    message: str,
    *,
    app_data: dict[str, Any] | None = None,
    explicit_language_preference: str | None = None,
    recent_unsaved: list[dict[str, Any]] | None = None,
    source_message_id: str | None = None,
    now: datetime | None = None,
    token_budget: int | None = None,
    include_tentative: bool = False,
    safety_resolved: bool = False,
    persist_app_data: bool = True,
) -> ClientContext:
    """Build strictly scoped, permission-checked context for ANY `ClientConfig`."""
    config.validate_scope(scope)
    ts = ensure_utc(now or utcnow())
    msg_id = source_message_id or f"msg_{uuid.uuid4().hex[:12]}"
    budget = token_budget if token_budget is not None else config.token_budget

    # Always expire overdue records (including safety TTL) before reading.
    store.expire_due(scope, ts)

    norm_explicit = (
        _normalize_lang_code(explicit_language_preference)
        if explicit_language_preference is not None
        else None
    )
    stored_pref = _read_stored_language_preference(config, scope, store, ts)
    effective_pref = norm_explicit if norm_explicit is not None else stored_pref

    language, language_source = _resolve_language_with_source(
        config, latest_user_preference=effective_pref
    )

    script_counts = detect_mixed_script(message)
    casual_switch = (
        language == "ta-en"
        and has_tamil_script(message)
        and detect_explicit_language_request(message) is None
        and norm_explicit is None
    )

    # Ingest trusted app payload records (strictly APP_DATA + permission checked).
    mapped_app_records = _ingest_app_data(
        config,
        scope,
        store,
        app_data,
        source_message_id=msg_id,
        now=ts,
        language=language,
        persist=persist_app_data,
    )

    # Build permission-scoped retrieval filters.
    allowed_retrieval_kinds = {
        k for k in config.memory_permissions.allowed_kinds if k != MemoryKind.SAFETY_STATE
    }
    allowed_sensitivities = {Sensitivity.NORMAL, Sensitivity.PERSONAL}
    if config.memory_permissions.allow_birth_data:
        allowed_sensitivities.add(Sensitivity.PROTECTED_BIRTH)

    retrieval = search.search(
        scope,
        message,
        now=ts,
        token_budget=budget,
        kinds=allowed_retrieval_kinds,
        allowed_sensitivities=allowed_sensitivities,
        include_tentative=include_tentative,
        include_safety=False,  # safety always bypasses similarity search
        recent_unsaved=recent_unsaved,
    )

    # Direct scoped reads for strict provenance separation (still strictly inside `scope`).
    retrieved_records = [cand.record for cand in retrieval.candidates]

    birth_data_records: tuple[MemoryRecord, ...] = ()
    if config.memory_permissions.allow_birth_data:
        birth_data_records = tuple(
            store.list_records(
                scope,
                now=ts,
                include_deleted=False,
                include_expired=False,
                include_superseded=False,
                include_tentative=False,
                kinds={MemoryKind.BIRTH_DATA},
            )
        )

    prediction_records: tuple[MemoryRecord, ...] = ()
    if config.memory_permissions.allow_predictions:
        preds = store.list_records(
            scope,
            now=ts,
            include_deleted=False,
            include_expired=False,
            include_superseded=False,
            include_tentative=False,
            kinds={MemoryKind.PREDICTION},
        )
        # Merge retrieved and active predictions, strictly tagged AI_PREDICTION.
        prediction_records = _dedupe_records(
            [
                r
                for r in (*preds, *retrieved_records)
                if r.kind == MemoryKind.PREDICTION or r.provenance == Provenance.AI_PREDICTION
            ]
        )

    # Verified personal facts strictly exclude predictions, birth data, app data, and safety state.
    personal_fact_records = _dedupe_records(
        [
            r
            for r in retrieved_records
            if r.provenance == Provenance.USER_STATEMENT
            and r.kind
            not in (
                MemoryKind.PREDICTION,
                MemoryKind.BIRTH_DATA,
                MemoryKind.APP_DATA,
                MemoryKind.SAFETY_STATE,
            )
        ]
    )

    # App data records strictly carry Provenance.APP_DATA.
    app_data_records = _dedupe_records(
        [
            *mapped_app_records,
            *[
                r
                for r in retrieved_records
                if r.provenance == Provenance.APP_DATA or r.kind == MemoryKind.APP_DATA
            ],
        ]
    )

    # Urgent safety context ONLY if permitted by client config.
    safety_records: tuple[MemoryRecord, ...] = ()
    safety_followup_required = False
    emotional_followup_triggered = False
    if config.memory_permissions.allow_safety_state:
        safety_cands = search.get_urgent_safety_context(scope, now=ts)
        safety_records = tuple(c.record for c in safety_cands)
        safety_followup_required = needs_safety_followup(
            message,
            unresolved_safety_active=bool(safety_records),
            resolved=safety_resolved,
        )
    if config.emotional_followup_enabled:
        emotional_followup_triggered = detect_emotional_followup_trigger(
            message,
            active_safety_records=safety_records,
            resolved=safety_resolved,
        )

    # Assemble clearly segregated prompt sections.
    rules_text = "\n".join(f"- {rule}" for rule in config.persona_rules)
    sections: dict[str, str] = {
        "agent": f"{config.agent_name} ({config.business_name} / {config.use_case}): {config.persona_summary}"
        + (f"\n{rules_text}" if rules_text else ""),
        "language": f"reply_language={language} (source={language_source})",
    }
    if personal_fact_records:
        sections["personal_facts"] = _format_record_lines(personal_fact_records)
    if birth_data_records:
        sections["protected_birth_data"] = _format_record_lines(
            birth_data_records, label_prefix="[PROTECTED]"
        )
    if prediction_records:
        sections["ai_predictions"] = _format_record_lines(
            prediction_records, label_prefix="[AI_PREDICTION]"
        )
    if app_data_records:
        sections["app_data"] = _format_record_lines(app_data_records)
    if safety_records:
        sections["safety_state"] = _format_record_lines(
            safety_records, label_prefix="[SAFETY_TTL]"
        )
    if recent_unsaved:
        unsaved_lines = [
            f"- {t.get('role', 'user')}: {str(t.get('content', '')).strip()}"
            for t in recent_unsaved
            if str(t.get("content", "")).strip()
        ]
        if unsaved_lines:
            sections["recent_unsaved"] = "\n".join(unsaved_lines)

    assembled_prompt = "\n\n".join(f"[{name.upper()}]\n{body}" for name, body in sections.items())

    return ClientContext(
        config=config,
        scope=scope,
        language=language,
        language_source=language_source,
        prompt_sections=sections,
        assembled_prompt=assembled_prompt,
        retrieval=retrieval,
        personal_fact_records=personal_fact_records,
        prediction_records=prediction_records,
        app_data_records=app_data_records,
        birth_data_records=birth_data_records,
        safety_records=safety_records,
        safety_followup_required=safety_followup_required,
        emotional_followup_triggered=emotional_followup_triggered,
        detected_input_script=script_counts,
        casual_script_switch_detected=casual_switch,
        explicit_language_preference=effective_pref,
        as_of=ts,
    )


async def handle_client_turn(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    search: HybridMemorySearch,
    message: str,
    *,
    app_data: dict[str, Any] | None = None,
    explicit_language_preference: str | None = None,
    provider: ProviderCallable | None = None,
    writer_ops: Sequence[WriterOp] = (),
    records_to_store: Sequence[MemoryRecord] = (),
    recent_unsaved: list[dict[str, Any]] | None = None,
    source_message_id: str | None = None,
    idempotency_key: str | None = None,
    now: datetime | None = None,
    safety_resolved: bool = False,
    request_id: str | None = None,
    trace: TraceCollector | None = None,
    max_recoveries: int = 2,
) -> TurnResult:
    """Single shared generic application path handling a turn for ANY `ClientConfig`."""
    # 1. Strict trusted scope validation FIRST.
    config.validate_scope(scope)
    ts = ensure_utc(now or utcnow())
    req_id = request_id or f"req_{uuid.uuid4().hex[:12]}"
    msg_id = source_message_id or f"msg_{uuid.uuid4().hex[:12]}"
    idem_key = idempotency_key or f"{scope.cache_prefix()}:{msg_id}"
    collector = trace if trace is not None else TraceCollector(req_id, scope)

    collector.record(
        "scope_validated",
        StageStatus.OK,
        details={"client_key": config.client_key, "memory_engine": config.memory_engine},
    )

    # 2. Enforce permissions on ALL incoming writes atomically before mutating store.
    checked_ops = tuple(_apply_policy_to_writer_op(config, op, ts) for op in writer_ops)
    checked_records = tuple(_apply_policy_to_record(config, scope, rec, ts) for rec in records_to_store)

    # 3. Determine explicit language switch (never triggered by casual script switching).
    detected_pref = (
        _normalize_lang_code(explicit_language_preference)
        if explicit_language_preference is not None
        else detect_explicit_language_request(message)
    )
    stored_records: list[MemoryRecord] = []
    if detected_pref is not None and config.memory_permissions.allows_kind(MemoryKind.COMMUNICATION_RULE):
        lang_op = WriterOp(
            op=WriterOpType.UPDATE,
            kind=MemoryKind.COMMUNICATION_RULE,
            slot="preferred_reply_language",
            value=detected_pref,
            subject="self",
            source_message_id=msg_id,
            original_language=detected_pref,
            provenance=Provenance.USER_STATEMENT,
            sensitivity=Sensitivity.NORMAL,
            importance=0.9,
            reason="explicit_language_request",
        )
        stored_records.extend(store.apply_writer_ops(scope, [lang_op], now=ts))

    # 4. Append incoming message to scoped inbox and apply validated writes.
    store.append_message(
        scope,
        message,
        role="user",
        message_id=msg_id,
        created_at=ts,
        language=detected_pref or config.default_language,
    )
    if checked_ops:
        stored_records.extend(store.apply_writer_ops(scope, checked_ops, now=ts))
    for rec in checked_records:
        stored_records.append(store.save_record(scope, rec, now=ts))

    collector.record(
        "writes_applied",
        StageStatus.OK if (checked_ops or checked_records or detected_pref) else StageStatus.SKIPPED,
        details={"stored_count": len(stored_records)},
    )

    # 5. Build scoped, permission-checked, provenance-separated context.
    context = build_context_for_client(
        config,
        scope,
        store,
        search,
        message,
        app_data=app_data,
        explicit_language_preference=detected_pref,
        recent_unsaved=recent_unsaved,
        source_message_id=msg_id,
        now=ts,
        safety_resolved=safety_resolved,
        persist_app_data=True,
    )

    collector.record(
        "context_built",
        StageStatus.OK,
        details={
            "language": context.language,
            "language_source": context.language_source,
            "casual_script_switch": context.casual_script_switch_detected,
            "personal_fact_count": len(context.personal_fact_records),
            "prediction_count": len(context.prediction_records),
            "app_data_count": len(context.app_data_records),
            "birth_data_count": len(context.birth_data_records),
            "safety_count": len(context.safety_records),
            "safety_followup_required": context.safety_followup_required,
            "emotional_followup_triggered": context.emotional_followup_triggered,
        },
    )

    # 6. Screen and recover reply through reply_policy (strict language priority).
    async def _default_provider(_attempt_no: int, _issues: tuple[str, ...]) -> str:
        return _offline_default_reply(context)

    active_provider = provider if provider is not None else _default_provider
    evidence_items = [
        *[r.value for r in context.app_data_records],
        *[r.value for r in context.personal_fact_records],
    ]
    safety_param: bool | None = (
        context.safety_followup_required if config.memory_permissions.allow_safety_state else None
    )
    decision = await run_reply_with_recovery(
        active_provider,
        idempotency_key=idem_key,
        max_recoveries=max_recoveries,
        app_override=config.app_language_override,
        latest_user_preference=context.explicit_language_preference,
        agent_default=config.default_language,
        message=message,
        safety_required=safety_param,
        evidence_items=evidence_items,
        listening_only=config.listening_only_default,
        no_closing_questions=config.no_closing_questions_default,
        disagree_respectfully=config.disagree_respectfully,
    )

    collector.record(
        "reply_screened",
        StageStatus.OK if not decision.used_fallback else StageStatus.BLOCKED,
        details={
            "status": decision.status.value,
            "language_used": decision.language_used,
            "repaired": decision.repaired,
            "used_fallback": decision.used_fallback,
            "attempt_count": len(decision.attempts),
        },
    )

    return TurnResult(
        config=config,
        scope=scope,
        context=context,
        reply=decision,
        language_used=decision.language_used,
        language_source=context.language_source,
        stored_records=tuple(stored_records),
        app_data_ingested=tuple(r for r in context.app_data_records if r.source_message_id == msg_id),
        safety_followup_required=context.safety_followup_required,
        emotional_followup_triggered=context.emotional_followup_triggered,
        trace=collector,
    )


# ---------------------------------------------------------------------------
# Scoped Domain Tools (kept outside shared store/search/engine modules)
# ---------------------------------------------------------------------------

_SYNTHETIC_RASIS = (
    "Mesham",
    "Rishabam",
    "Mithunam",
    "Katagam",
    "Simmam",
    "Kanni",
    "Thulam",
    "Viruchigam",
    "Dhanusu",
    "Magaram",
    "Kumbam",
    "Meenam",
)
_SYNTHETIC_NAKSHATRAS = (
    "Ashwini",
    "Bharani",
    "Krittika",
    "Rohini",
    "Mrigashira",
    "Ardra",
    "Punarvasu",
    "Pushya",
)


def record_birth_profile(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    *,
    birth_details: str,
    profile_label: str,
    source_message_id: str,
    original_language: str = "ta",
    now: datetime | None = None,
) -> MemoryRecord:
    """Save protected birth data strictly scoped to one family `profile_id`."""
    config.validate_scope(scope)
    config.memory_permissions.assert_kind_allowed(MemoryKind.BIRTH_DATA, client_key=config.client_key)
    ts = ensure_utc(now or utcnow())
    record = MemoryRecord(
        scope=scope,
        kind=MemoryKind.BIRTH_DATA,
        value=birth_details.strip(),
        source_message_id=source_message_id,
        original_language=original_language,
        observed_at=ts,
        entity_id=f"profile:{scope.profile_id}",
        subject=f"profile:{scope.profile_id}",
        relationship=profile_label,
        slot="birth_details",
        provenance=Provenance.USER_STATEMENT,
        sensitivity=Sensitivity.PROTECTED_BIRTH,
        importance=0.95,
        metadata={"profile_label": profile_label, "synthetic": True},
    )
    return write_record_for_client(config, scope, store, record, now=ts)


def select_synthetic_chart(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Deterministic offline chart selection tool strictly scoped to `scope.profile_id`."""
    config.validate_scope(scope)
    config.assert_tool_allowed("select_synthetic_chart")
    config.memory_permissions.assert_kind_allowed(MemoryKind.BIRTH_DATA, client_key=config.client_key)
    ts = ensure_utc(now or utcnow())
    records = store.list_records(
        scope,
        now=ts,
        include_deleted=False,
        include_expired=False,
        include_superseded=False,
        include_tentative=False,
        kinds={MemoryKind.BIRTH_DATA},
    )
    birth_records = [r for r in records if r.slot == "birth_details"]
    if not birth_records:
        return None
    birth_records.sort(key=lambda r: (r.observed_at, r.version, r.id), reverse=True)
    current = birth_records[0]
    digest = hashlib.sha256(f"{scope.profile_id}|{current.value}".encode("utf-8")).digest()
    chart_id = f"chart_{digest.hex()[:10]}"
    return {
        "chart_id": chart_id,
        "profile_id": scope.profile_id,
        "birth_record_id": current.id,
        "birth_version": current.version,
        "birth_details": current.value,
        "rasi": _SYNTHETIC_RASIS[digest[0] % len(_SYNTHETIC_RASIS)],
        "nakshatra": _SYNTHETIC_NAKSHATRAS[digest[1] % len(_SYNTHETIC_NAKSHATRAS)],
        "provenance": Provenance.AI_PREDICTION.value,
        "synthetic": True,
    }


def record_astro_prediction(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    *,
    prediction_text: str,
    birth_record_id: str,
    source_message_id: str,
    original_language: str = "ta",
    now: datetime | None = None,
) -> MemoryRecord:
    """Persist an astrology prediction strictly tagged `AI_PREDICTION` and tied to a scoped birth record."""
    config.validate_scope(scope)
    config.memory_permissions.assert_kind_allowed(MemoryKind.PREDICTION, client_key=config.client_key)
    birth_rec = store.get_record(scope, birth_record_id)
    if birth_rec is None or birth_rec.kind != MemoryKind.BIRTH_DATA:
        raise ValidationFailureError(
            f"birth_record_id {birth_record_id!r} not found as BIRTH_DATA in scope {scope.profile_id!r}"
        )
    ts = ensure_utc(now or utcnow())
    record = MemoryRecord(
        scope=scope,
        kind=MemoryKind.PREDICTION,
        value=prediction_text.strip(),
        source_message_id=source_message_id,
        original_language=original_language,
        observed_at=ts,
        entity_id=f"profile:{scope.profile_id}",
        subject=f"profile:{scope.profile_id}",
        slot=f"prediction:{birth_rec.id}",
        provenance=Provenance.AI_PREDICTION,
        sensitivity=Sensitivity.PERSONAL,
        importance=0.7,
        metadata={
            "based_on_birth_record_id": birth_rec.id,
            "birth_version": birth_rec.version,
            "synthetic": True,
        },
    )
    return write_record_for_client(config, scope, store, record, now=ts)


def invalidate_birth_chart(
    config: ClientConfig,
    scope: Scope,
    store: LocalMemoryStore,
    *,
    new_birth_details: str,
    source_message_id: str,
    original_language: str = "ta",
    now: datetime | None = None,
    invalidate_prediction_status: MemoryStatus = MemoryStatus.SUPERSEDED,
) -> dict[str, Any]:
    """Update birth details inside `scope.profile_id` and invalidate old chart & dependent predictions."""
    config.validate_scope(scope)
    config.assert_tool_allowed("invalidate_birth_chart")
    config.memory_permissions.assert_kind_allowed(MemoryKind.BIRTH_DATA, client_key=config.client_key)
    if invalidate_prediction_status not in (MemoryStatus.SUPERSEDED, MemoryStatus.EXPIRED):
        raise ValidationFailureError(
            f"invalidate_prediction_status must be SUPERSEDED or EXPIRED, got {invalidate_prediction_status!r}"
        )
    ts = ensure_utc(now or utcnow())

    old_births = store.list_records(
        scope,
        now=ts,
        include_deleted=False,
        include_expired=False,
        include_superseded=False,
        include_tentative=False,
        kinds={MemoryKind.BIRTH_DATA},
    )
    old_birth_ids = tuple(r.id for r in old_births if r.slot == "birth_details")

    update_op = WriterOp(
        op=WriterOpType.UPDATE,
        kind=MemoryKind.BIRTH_DATA,
        slot="birth_details",
        value=new_birth_details.strip(),
        subject=f"profile:{scope.profile_id}",
        entity_id=f"profile:{scope.profile_id}",
        source_message_id=source_message_id,
        original_language=original_language,
        provenance=Provenance.USER_STATEMENT,
        sensitivity=Sensitivity.PROTECTED_BIRTH,
        importance=0.95,
        reason="birth_details_updated",
    )
    new_birth_rec = store.apply_writer_ops(scope, [update_op], now=ts)[0]

    # Mark any active predictions in this profile derived from the old chart as SUPERSEDED/EXPIRED.
    active_preds = store.list_records(
        scope,
        now=ts,
        include_deleted=False,
        include_expired=False,
        include_superseded=False,
        include_tentative=False,
        kinds={MemoryKind.PREDICTION},
    )
    invalidated_pred_ids: list[str] = []
    old_birth_id_set = set(old_birth_ids)
    for pred in active_preds:
        based_on = pred.metadata.get("based_on_birth_record_id")
        if based_on is None or based_on in old_birth_id_set:
            meta = copy.deepcopy(pred.metadata)
            meta["invalidated_by_birth_record_id"] = new_birth_rec.id
            meta["invalidation_reason"] = "birth_details_updated"
            updated_pred = replace(
                pred,
                status=invalidate_prediction_status,
                superseded_by=(
                    new_birth_rec.id
                    if invalidate_prediction_status == MemoryStatus.SUPERSEDED
                    else pred.superseded_by
                ),
                expires_at=(
                    ts
                    if invalidate_prediction_status == MemoryStatus.EXPIRED
                    else pred.expires_at
                ),
                metadata=meta,
            )
            store.save_record(scope, updated_pred, now=ts)
            invalidated_pred_ids.append(pred.id)

    new_chart = select_synthetic_chart(config, scope, store, now=ts)
    return {
        "new_birth_record": new_birth_rec,
        "superseded_birth_ids": old_birth_ids,
        "invalidated_prediction_ids": tuple(invalidated_pred_ids),
        "prediction_status": invalidate_prediction_status.value,
        "new_chart": new_chart,
    }


def map_meridian_app_data(
    scope: Scope,
    payload: dict[str, Any],
    source_message_id: str,
    now: datetime,
    language: str,
) -> list[MemoryRecord]:
    """Map trusted Meridian Retail Support payloads into scoped `APP_DATA` records."""
    records: list[MemoryRecord] = []
    ts = ensure_utc(now)

    for order in payload.get("orders", ()):
        if not isinstance(order, dict) or not order.get("order_id"):
            continue
        oid = str(order["order_id"]).strip()
        status = str(order.get("status", "unknown")).strip()
        item = str(order.get("item", "item")).strip()
        records.append(
            MemoryRecord(
                scope=scope,
                kind=MemoryKind.APP_DATA,
                value=f"Order {oid}: {item} status={status}",
                source_message_id=source_message_id,
                original_language=language,
                observed_at=ts,
                slot=f"order:{oid}",
                provenance=Provenance.APP_DATA,
                sensitivity=Sensitivity.NORMAL,
                importance=0.85,
                metadata={"app_type": "order", "order_id": oid, "synthetic": True},
            )
        )

    for appt in payload.get("appointments", ()):
        if not isinstance(appt, dict) or not appt.get("appointment_id"):
            continue
        aid = str(appt["appointment_id"]).strip()
        when = str(appt.get("date", "TBD")).strip()
        dept = str(appt.get("department", "Support")).strip()
        records.append(
            MemoryRecord(
                scope=scope,
                kind=MemoryKind.APP_DATA,
                value=f"Appointment {aid}: {dept} on {when}",
                source_message_id=source_message_id,
                original_language=language,
                observed_at=ts,
                slot=f"appointment:{aid}",
                provenance=Provenance.APP_DATA,
                sensitivity=Sensitivity.NORMAL,
                importance=0.8,
                metadata={"app_type": "appointment", "appointment_id": aid, "synthetic": True},
            )
        )

    for policy_key, policy_text in payload.get("policies", {}).items():
        pkey = str(policy_key).strip()
        ptext = str(policy_text).strip()
        if not pkey or not ptext:
            continue
        records.append(
            MemoryRecord(
                scope=scope,
                kind=MemoryKind.APP_DATA,
                value=f"Policy {pkey}: {ptext}",
                source_message_id=source_message_id,
                original_language=language,
                observed_at=ts,
                slot=f"policy:{pkey}",
                provenance=Provenance.APP_DATA,
                sensitivity=Sensitivity.NORMAL,
                importance=0.9,
                metadata={"app_type": "policy", "policy_key": pkey, "synthetic": True},
            )
        )

    return records


# ---------------------------------------------------------------------------
# Three Concrete Synthetic Client Factories (ZERO real customer data)
# ---------------------------------------------------------------------------


def kelir_client_config(
    *,
    app_language_override: str | None = None,
    memory_engine: str = "card",
    reply_model_id: str = "gemini-3.1-flash-lite",
) -> ClientConfig:
    """Synthetic Kelir AI companion config (Roman Tanglish default, 24h safety TTL)."""
    return ClientConfig(
        client_key="kelir",
        tenant_id="tenant_kelir_synthetic",
        business_name="Kelir Companion (Synthetic)",
        agent_id="agent_kelir_companion",
        agent_name="Nila",
        use_case="ai_companion",
        default_language="ta-en",
        app_language_override=app_language_override,
        persona_summary=(
            "Warm AI companion maintaining relationship continuity, conversational preferences, "
            "changed plans, and sensitive recall boundaries."
        ),
        persona_rules=(
            "Default to Roman Tanglish unless overridden or explicitly requested by the user.",
            "Keep casual Tamil-script input inside Roman Tanglish replies.",
            "Honor changed plans and never revive superseded plans.",
            "Respect 24-hour TTL boundaries for sensitive safety recall.",
        ),
        memory_permissions=MemoryPermissions(
            allowed_kinds=frozenset(
                {
                    MemoryKind.FACT,
                    MemoryKind.RELATIONSHIP,
                    MemoryKind.PREFERENCE,
                    MemoryKind.COMMUNICATION_RULE,
                    MemoryKind.EVENT,
                    MemoryKind.FUTURE_PLAN,
                    MemoryKind.SUMMARY,
                    MemoryKind.SAFETY_STATE,
                }
            ),
            allow_cross_agent_share=False,
            allow_predictions=False,
            allow_birth_data=False,
            allow_safety_state=True,
        ),
        sensitivity_policy=SensitivityPolicy(
            default_sensitivity=Sensitivity.PERSONAL,
            restricted_kinds=frozenset({MemoryKind.RELATIONSHIP, MemoryKind.SAFETY_STATE}),
            safety_ttl_hours=24,
            birth_data_protected=False,
        ),
        retention_days=365,
        memory_engine=memory_engine,
        writer_config=WriterConfig(model_id=reply_model_id),
        reply_model_id=reply_model_id,
        allowed_tools=frozenset({"emotional_followup_check"}),
        app_data_mapper=None,
        emotional_followup_enabled=True,
        disagree_respectfully=True,
    )


def astrotamil_client_config(
    *,
    app_language_override: str | None = None,
    memory_engine: str = "card",
    reply_model_id: str = "gemini-3.1-flash-lite",
) -> ClientConfig:
    """Synthetic AstroTamil Jothidar config (Tamil script default, protected birth & family profiles)."""
    return ClientConfig(
        client_key="astrotamil_jothidar",
        tenant_id="tenant_astrotamil_synthetic",
        business_name="AstroTamil Jothidar (Synthetic)",
        agent_id="agent_astrotamil_jothidar",
        agent_name="Guruji AI",
        use_case="vedic_astrology_guidance",
        default_language="ta",
        app_language_override=app_language_override,
        persona_summary=(
            "Tamil-first Jothidar AI with protected birth details, isolated family profiles, "
            "and strict separation between verified user facts and AI predictions."
        ),
        persona_rules=(
            "Default to Tamil script unless overridden or explicitly requested.",
            "Keep birth details strictly isolated per family profile_id.",
            "Invalidate old charts and predictions whenever birth details change.",
            "Always keep AI_PREDICTION records separate from USER_STATEMENT facts.",
        ),
        memory_permissions=MemoryPermissions(
            allowed_kinds=frozenset(
                {
                    MemoryKind.FACT,
                    MemoryKind.RELATIONSHIP,
                    MemoryKind.PREFERENCE,
                    MemoryKind.COMMUNICATION_RULE,
                    MemoryKind.EVENT,
                    MemoryKind.FUTURE_PLAN,
                    MemoryKind.SUMMARY,
                    MemoryKind.BIRTH_DATA,
                    MemoryKind.PREDICTION,
                }
            ),
            allow_cross_agent_share=False,
            allow_predictions=True,
            allow_birth_data=True,
            allow_safety_state=False,
        ),
        sensitivity_policy=SensitivityPolicy(
            default_sensitivity=Sensitivity.PERSONAL,
            restricted_kinds=frozenset({MemoryKind.BIRTH_DATA, MemoryKind.PREDICTION}),
            safety_ttl_hours=24,
            birth_data_protected=True,
        ),
        retention_days=730,
        memory_engine=memory_engine,
        writer_config=WriterConfig(model_id=reply_model_id),
        reply_model_id=reply_model_id,
        allowed_tools=frozenset({"select_synthetic_chart", "invalidate_birth_chart"}),
        app_data_mapper=None,
        emotional_followup_enabled=False,
    )


def generic_client_config(
    *,
    default_language: str = "en",
    app_language_override: str | None = None,
    memory_engine: str = "card",
    reply_model_id: str = "gemini-3.1-flash-lite",
) -> ClientConfig:
    """Synthetic third unrelated business: Meridian Retail Support (no companion/astrology/safety)."""
    return ClientConfig(
        client_key="meridian_retail",
        tenant_id="tenant_meridian_retail_synthetic",
        business_name="Meridian Retail Support (Synthetic)",
        agent_id="agent_meridian_support",
        agent_name="Meridian Desk",
        use_case="retail_order_support",
        default_language=default_language,
        app_language_override=app_language_override,
        persona_summary=(
            "Retail support assistant grounded strictly in verified order, appointment, "
            "and store return policy APP_DATA payloads."
        ),
        persona_rules=(
            "Answer using verified store policies and order payloads only.",
            "Do not store relationship, astrology, birth data, or safety state memories.",
        ),
        memory_permissions=MemoryPermissions(
            allowed_kinds=frozenset(
                {
                    MemoryKind.FACT,
                    MemoryKind.PREFERENCE,
                    MemoryKind.COMMUNICATION_RULE,
                    MemoryKind.APP_DATA,
                    MemoryKind.EVENT,
                    MemoryKind.SUMMARY,
                }
            ),
            allow_cross_agent_share=False,
            allow_predictions=False,
            allow_birth_data=False,
            allow_safety_state=False,
        ),
        sensitivity_policy=SensitivityPolicy(
            default_sensitivity=Sensitivity.NORMAL,
            restricted_kinds=frozenset(),
            safety_ttl_hours=None,
            birth_data_protected=False,
        ),
        retention_days=180,
        memory_engine=memory_engine,
        writer_config=WriterConfig(model_id=reply_model_id),
        reply_model_id=reply_model_id,
        allowed_tools=frozenset({"lookup_order_policy"}),
        app_data_mapper=map_meridian_app_data,
        emotional_followup_enabled=False,
    )


def default_client_registry() -> ClientRegistry:
    """Build a `ClientRegistry` preloaded with the three synthetic client configurations."""
    return ClientRegistry(
        (
            kelir_client_config(),
            astrotamil_client_config(),
            generic_client_config(),
        )
    )
