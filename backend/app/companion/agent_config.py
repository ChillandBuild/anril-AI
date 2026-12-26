"""Phase 1 shared configuration, client policy, credential references, and effective resolver.

Enforces Decisions 01–18 (excluding Release C commercial billing):
- Decision 01: New-agent defaults apply ONLY at creation (behind rollout flag). Missing config
               for an existing agent resolves to legacy_pinned — never auto-migrated.
- Decision 02: Client-configured credentials prioritized; credit fallback OFF by default.
- Decision 03: Default funding source is anril_managed; customer_byok supported per client/provider.
- Decision 04: Admin-only policy/credential edits; customers edit only their own tenant's agents
               within admin-permitted boundaries. Enforced in backend and workers.
- Decision 05: Separate saved config per agent. NO live inheritance from a client default.
- Decision 06: Single writer only.
- Decision 07: Mem0 defaults to per_exchange.
- Decision 08: Spending controls configured per client (hard stop default, optional emergency allowance).
- Decision 09: Google/Anthropic default to OpenRouter BYOK; direct API is admin-selectable.
- Decision 10: Memory sharing isolated (OFF) by default.
- Decision 12: Separate retention settings for memories and chats within admin limits.
- Decision 14: Long-term memory switch ON for new agents (subject to privacy rules).
- Decision 15: Small talk OFF by default; no extra classifier model call.
- Decision 16: Independent ordered reply & writer fallback chains, OFF (empty) by default.
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from . import config_catalog as catalog
from .release_b_pg import PgTarget, open_db, require_local_allowed

CATEGORIES: tuple[str, ...] = ("semantic", "episodic", "procedural")
UNITS_PER_USD = 10**12  # picodollars — matches shared/spend_ledger.py

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{12,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE),
)
_FORBIDDEN_CONFIG_KEYS = frozenset({
    "api_key", "apikey", "secret", "token", "password", "authorization",
    "openrouter_api_key", "gemini_api_key", "anthropic_api_key", "openai_api_key",
    "raw_key", "plaintext_key", "private_key",
})


class ConfigError(ValueError):
    """Invalid configuration or policy violation."""


class PermissionDeniedError(PermissionError):
    """Actor lacks permission for this operation."""


class ConflictError(RuntimeError):
    """Optimistic concurrency conflict (stale config_version or policy_version)."""


class MigrationRequiredError(RuntimeError):
    """Switching engines on an existing agent requires the verified migration flow."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def should_initialize_release_b_for_new_agent(policy: ClientPolicy | None) -> bool:
    return policy is not None and policy.release_b_rollout_enabled is True


def _assert_no_secrets(obj: Any, path: str = "") -> None:
    """Hard guard: never allow plaintext API keys or secret-named fields in agent settings or audits."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_lower = str(k).strip().lower()
            if key_lower in _FORBIDDEN_CONFIG_KEYS:
                raise ConfigError(f"Secret field {k!r} is forbidden in configuration data")
            _assert_no_secrets(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _assert_no_secrets(item, f"{path}[{idx}]")
    elif isinstance(obj, str):
        for pat in _SECRET_PATTERNS:
            if pat.search(obj):
                raise ConfigError(f"Plaintext credential pattern detected at {path or 'root'}")


def _redact_dict(data: dict | None) -> dict | None:
    if data is None:
        return None
    out: dict[str, Any] = {}
    for k, v in data.items():
        if str(k).strip().lower() in _FORBIDDEN_CONFIG_KEYS:
            out[k] = "[REDACTED]"
        elif isinstance(v, dict):
            out[k] = _redact_dict(v)
        elif isinstance(v, str) and any(p.search(v) for p in _SECRET_PATTERNS):
            out[k] = "[REDACTED]"
        else:
            out[k] = v
    return out


# Where a saved change came from -> its name in the audit trail.
CHANGE_ACTIONS = {
    "settings": "agent.config_updated",
    "playground": "agent.config_applied_from_playground",
    "restore": "agent.config_restored",
}


def _mask_tail(raw_hint: str) -> str:
    cleaned = re.sub(r"\s+", "", raw_hint or "")
    if not cleaned:
        return "****"
    return f"...{cleaned[-4:]}" if len(cleaned) >= 4 else "****"


@dataclass(frozen=True)
class Actor:
    """Authenticated caller passed into resolver and store mutators."""

    user_id: str
    role: Literal["system_admin", "tenant_owner", "tenant_member", "worker", "developer"]
    tenant_id: str | None = None  # None allowed only for system_admin / global worker

    def is_admin(self) -> bool:
        return self.role == "system_admin"

    def can_access_tenant(self, tenant_id: str) -> bool:
        if self.is_admin():
            return True
        return bool(self.tenant_id) and self.tenant_id == tenant_id

    def can_edit_agent(self, tenant_id: str) -> bool:
        if self.is_admin():
            return True
        return self.role == "tenant_owner" and self.tenant_id == tenant_id


@dataclass(frozen=True)
class ExtractionTiming:
    mode: Literal["per_exchange", "batch", "hybrid_batch"] = "per_exchange"
    batch_size: int | None = None
    inactivity_seconds: int | None = None
    max_delay_seconds: int | None = None

    def validate(self) -> None:
        if self.mode not in ("per_exchange", "batch", "hybrid_batch"):
            raise ConfigError(f"Invalid extraction timing mode: {self.mode!r}")
        for field_name in ("batch_size", "inactivity_seconds", "max_delay_seconds"):
            val = getattr(self, field_name)
            if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val <= 0):
                raise ConfigError(f"{field_name} must be a positive integer or null")


EXTRACTION_MODES: tuple[str, ...] = ("guided", "manual")
EXTRACTION_DETAIL_LEVELS: tuple[str, ...] = ("concise", "balanced", "detailed")
MAX_EXTRACTION_INSTRUCTION_CHARS = 2000
MAX_MANUAL_EXTRACTION_CHARS = 4000
MAX_EXTRACTION_RULES = 20
MAX_EXTRACTION_RULE_CHARS = 200
MAX_EXTRACTION_LANGUAGES = 10
MAX_EXTRACTION_LANGUAGE_CHARS = 40
MAX_EXTRACTION_EXAMPLES = 10
MAX_EXAMPLE_INPUT_CHARS = 1000
MAX_EXAMPLE_CLAUSE_CHARS = 500
_LANGUAGE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _()/-]{0,39}$")
_EXTRACTION_KEYS = frozenset({
    "mode",
    "customer_instructions",
    "assistant_instructions",
    "remember_rules",
    "ignore_rules",
    "languages",
    "preserve_original_language",
    "detail_level",
    "examples",
    "manual_instructions",
})
_EXAMPLE_KEYS = frozenset({"input", "remember", "ignore"})
_LANGUAGE_LABELS: dict[str, str] = {
    "ta": "Tamil (ta)",
    "ta-en": "Tanglish (ta-en)",
    "en": "English (en)",
}
_DETAIL_LEVEL_GUIDANCE: dict[str, str] = {
    "concise": "Keep extracted memories concise: short, atomic facts without extra commentary.",
    "balanced": "Keep extracted memories balanced: clear, self-contained facts with essential context.",
    "detailed": "Extract detailed memories: include relevant nuances, qualifiers, dates, and context.",
}


@dataclass(frozen=True)
class ExtractionExample:
    """One input/remember/ignore example guiding memory extraction."""

    input: str
    remember: str = ""
    ignore: str = ""

    def validate(self) -> None:
        if not isinstance(self.input, str) or not self.input.strip():
            raise ConfigError("Extraction example input must be a non-empty string")
        if len(self.input) > MAX_EXAMPLE_INPUT_CHARS:
            raise ConfigError(f"Extraction example input exceeds {MAX_EXAMPLE_INPUT_CHARS} characters")
        if not isinstance(self.remember, str):
            raise ConfigError("Extraction example remember must be a string")
        if len(self.remember) > MAX_EXAMPLE_CLAUSE_CHARS:
            raise ConfigError(f"Extraction example remember exceeds {MAX_EXAMPLE_CLAUSE_CHARS} characters")
        if not isinstance(self.ignore, str):
            raise ConfigError("Extraction example ignore must be a string")
        if len(self.ignore) > MAX_EXAMPLE_CLAUSE_CHARS:
            raise ConfigError(f"Extraction example ignore exceeds {MAX_EXAMPLE_CLAUSE_CHARS} characters")
        if not self.remember.strip() and not self.ignore.strip():
            raise ConfigError("Extraction example must specify remember or ignore guidance")

    def to_dict(self) -> dict[str, str]:
        return {
            "input": self.input,
            "remember": self.remember,
            "ignore": self.ignore,
        }


@dataclass(frozen=True)
class MemoryExtractionConfig:
    """Per-agent memory extraction controls (guided rules/examples or manual prompt)."""

    mode: Literal["guided", "manual"] = "guided"
    customer_instructions: str = ""
    assistant_instructions: str = ""
    remember_rules: tuple[str, ...] = ()
    ignore_rules: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    preserve_original_language: bool = True
    detail_level: Literal["concise", "balanced", "detailed"] = "balanced"
    examples: tuple[ExtractionExample, ...] = ()
    manual_instructions: str = ""

    def validate(self) -> None:
        if self.mode not in EXTRACTION_MODES:
            raise ConfigError(f"Invalid memory extraction mode: {self.mode!r}")
        if self.detail_level not in EXTRACTION_DETAIL_LEVELS:
            raise ConfigError(f"Invalid memory extraction detail_level: {self.detail_level!r}")
        if not isinstance(self.preserve_original_language, bool):
            raise ConfigError("preserve_original_language must be a boolean")
        if not isinstance(self.customer_instructions, str):
            raise ConfigError("customer_instructions must be a string")
        if len(self.customer_instructions) > MAX_EXTRACTION_INSTRUCTION_CHARS:
            raise ConfigError(
                f"customer_instructions exceeds {MAX_EXTRACTION_INSTRUCTION_CHARS} characters"
            )
        if not isinstance(self.assistant_instructions, str):
            raise ConfigError("assistant_instructions must be a string")
        if len(self.assistant_instructions) > MAX_EXTRACTION_INSTRUCTION_CHARS:
            raise ConfigError(
                f"assistant_instructions exceeds {MAX_EXTRACTION_INSTRUCTION_CHARS} characters"
            )
        if not isinstance(self.manual_instructions, str):
            raise ConfigError("manual_instructions must be a string")
        if len(self.manual_instructions) > MAX_MANUAL_EXTRACTION_CHARS:
            raise ConfigError(
                f"manual_instructions exceeds {MAX_MANUAL_EXTRACTION_CHARS} characters"
            )
        for field_name, items in (
            ("remember_rules", self.remember_rules),
            ("ignore_rules", self.ignore_rules),
        ):
            if len(items) > MAX_EXTRACTION_RULES:
                raise ConfigError(f"{field_name} cannot have more than {MAX_EXTRACTION_RULES} items")
            for item in items:
                if not isinstance(item, str) or not item.strip():
                    raise ConfigError(f"{field_name} items must be non-empty strings")
                if len(item) > MAX_EXTRACTION_RULE_CHARS:
                    raise ConfigError(
                        f"{field_name} items cannot exceed {MAX_EXTRACTION_RULE_CHARS} characters"
                    )
        if len(self.languages) > MAX_EXTRACTION_LANGUAGES:
            raise ConfigError(f"languages cannot have more than {MAX_EXTRACTION_LANGUAGES} items")
        for lang in self.languages:
            if not isinstance(lang, str) or not lang.strip():
                raise ConfigError("languages items must be non-empty strings")
            if len(lang) > MAX_EXTRACTION_LANGUAGE_CHARS or not _LANGUAGE_TOKEN_RE.match(lang.strip()):
                raise ConfigError(f"Invalid language code or label: {lang!r}")
        if len(self.examples) > MAX_EXTRACTION_EXAMPLES:
            raise ConfigError(f"examples cannot have more than {MAX_EXTRACTION_EXAMPLES} items")
        for ex in self.examples:
            if not isinstance(ex, ExtractionExample):
                raise ConfigError("examples items must be ExtractionExample objects")
            ex.validate()

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "customer_instructions": self.customer_instructions,
            "assistant_instructions": self.assistant_instructions,
            "remember_rules": list(self.remember_rules),
            "ignore_rules": list(self.ignore_rules),
            "languages": list(self.languages),
            "preserve_original_language": self.preserve_original_language,
            "detail_level": self.detail_level,
            "examples": [ex.to_dict() for ex in self.examples],
            "manual_instructions": self.manual_instructions,
        }


def _extraction_from_dict(data: Any) -> MemoryExtractionConfig:
    if data is None:
        return MemoryExtractionConfig()
    if isinstance(data, MemoryExtractionConfig):
        return data
    if not isinstance(data, dict):
        raise ConfigError("memory_extraction must be an object")
    unknown = sorted(set(data) - _EXTRACTION_KEYS)
    if unknown:
        raise ConfigError(f"Unknown memory_extraction field(s): {', '.join(unknown)}")

    def _str_tuple(key: str) -> tuple[str, ...]:
        raw = data.get(key, ())
        if raw is None:
            return ()
        if not isinstance(raw, (list, tuple)):
            raise ConfigError(f"{key} must be a list of strings")
        for item in raw:
            if not isinstance(item, str):
                raise ConfigError(f"{key} items must be strings")
        return tuple(raw)

    raw_examples = data.get("examples", ())
    if raw_examples is None:
        examples: tuple[ExtractionExample, ...] = ()
    else:
        if not isinstance(raw_examples, (list, tuple)):
            raise ConfigError("examples must be a list of example objects")
        parsed_examples: list[ExtractionExample] = []
        for ex in raw_examples:
            if isinstance(ex, ExtractionExample):
                parsed_examples.append(ex)
                continue
            if not isinstance(ex, dict):
                raise ConfigError("examples items must be objects")
            ex_unknown = sorted(set(ex) - _EXAMPLE_KEYS)
            if ex_unknown:
                raise ConfigError(f"Unknown example field(s): {', '.join(ex_unknown)}")
            parsed_examples.append(
                ExtractionExample(
                    input=ex.get("input", ""),
                    remember=ex.get("remember", "") if ex.get("remember") is not None else "",
                    ignore=ex.get("ignore", "") if ex.get("ignore") is not None else "",
                )
            )
        examples = tuple(parsed_examples)

    preserve = data.get("preserve_original_language", True)
    if not isinstance(preserve, bool):
        raise ConfigError("preserve_original_language must be a boolean")

    return MemoryExtractionConfig(
        mode=data.get("mode", "guided"),
        customer_instructions=data.get("customer_instructions", "") if data.get("customer_instructions") is not None else "",
        assistant_instructions=data.get("assistant_instructions", "") if data.get("assistant_instructions") is not None else "",
        remember_rules=_str_tuple("remember_rules"),
        ignore_rules=_str_tuple("ignore_rules"),
        languages=_str_tuple("languages"),
        preserve_original_language=preserve,
        detail_level=data.get("detail_level", "balanced"),
        examples=examples,
        manual_instructions=data.get("manual_instructions", "") if data.get("manual_instructions") is not None else "",
    )


def _format_language_guidance(languages: tuple[str, ...], preserve_original_language: bool) -> str:
    lines: list[str] = []
    if languages:
        formatted = ", ".join(_LANGUAGE_LABELS.get(lang.strip().lower(), lang.strip()) for lang in languages)
        lines.append(f"Languages: {formatted}")
    if languages or not preserve_original_language:
        if preserve_original_language:
            lines.append("Preserve the original language and key native terms when storing memories.")
        else:
            lines.append("Normalize memories into clear, consistent phrasing rather than keeping original-language wording.")
    return "\n".join(lines)


def build_effective_extraction_instructions(
    cfg: "AgentConfig | EffectiveConfig | MemoryExtractionConfig | None",
) -> str:
    """Build deterministic plain-text extraction instructions from config (empty when at defaults)."""
    if cfg is None:
        return ""
    if isinstance(cfg, MemoryExtractionConfig):
        mc = cfg
    elif isinstance(cfg, EffectiveConfig):
        mc = _extraction_from_dict(cfg.memory_extraction)
    else:
        mc = cfg.memory_extraction
    if mc is None:
        return ""

    if mc.mode == "manual":
        parts: list[str] = []
        manual = mc.manual_instructions.strip()
        if manual:
            parts.append(manual)
        lang_section = _format_language_guidance(mc.languages, mc.preserve_original_language)
        if lang_section:
            parts.append(lang_section)
        return "\n\n".join(parts)

    has_custom = bool(
        mc.customer_instructions.strip()
        or mc.assistant_instructions.strip()
        or mc.remember_rules
        or mc.ignore_rules
        or mc.languages
        or not mc.preserve_original_language
        or mc.detail_level != "balanced"
        or mc.examples
    )
    if not has_custom:
        return ""

    parts = [f"Detail level ({mc.detail_level}): {_DETAIL_LEVEL_GUIDANCE[mc.detail_level]}"]
    lang_section = _format_language_guidance(mc.languages, mc.preserve_original_language)
    if lang_section:
        parts.append(lang_section)
    if mc.customer_instructions.strip():
        parts.append(f"Customer message instructions:\n{mc.customer_instructions.strip()}")
    if mc.assistant_instructions.strip():
        parts.append(f"Assistant message instructions:\n{mc.assistant_instructions.strip()}")
    if mc.remember_rules:
        parts.append("Always remember:\n" + "\n".join(f"- {r.strip()}" for r in mc.remember_rules))
    if mc.ignore_rules:
        parts.append("Ignore and do not store:\n" + "\n".join(f"- {r.strip()}" for r in mc.ignore_rules))
    if mc.examples:
        ex_blocks: list[str] = []
        for idx, ex in enumerate(mc.examples, 1):
            lines = [f"Example {idx}:", f"Input: {ex.input.strip()}"]
            if ex.remember.strip():
                lines.append(f"Remember: {ex.remember.strip()}")
            if ex.ignore.strip():
                lines.append(f"Ignore: {ex.ignore.strip()}")
            ex_blocks.append("\n".join(lines))
        parts.append("Examples:\n" + "\n\n".join(ex_blocks))
    return "\n\n".join(parts)


@dataclass(frozen=True)
class CredentialRef:
    """Masked reference to a server-stored credential. NEVER holds plaintext keys."""

    id: str
    tenant_id: str
    owner_type: catalog.FundingSourceId
    provider: Literal["openrouter", "google", "anthropic"]
    route_id: catalog.RouteId
    secret_ref: str
    masked_tail: str
    workspace_tag: str | None = None
    isolation_verified: bool = False
    status: Literal["active", "revoked", "disabled"] = "active"
    created_by: str = ""
    created_at: str = field(default_factory=_now_iso)
    revoked_at: str | None = None

    def public_dict(self) -> dict:
        """Safe representation for Operator Console (never exposes secret_ref to customer)."""
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "owner_type": self.owner_type,
            "provider": self.provider,
            "route_id": self.route_id,
            "masked_tail": self.masked_tail,
            "workspace_tag": self.workspace_tag,
            "isolation_verified": self.isolation_verified,
            "status": self.status,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at,
        }




@dataclass(frozen=True)
class ClientPolicy:
    """Admin-only boundaries and funding policy for a single tenant."""

    tenant_id: str
    policy_version: int = 1
    allowed_reply_models: tuple[str, ...] = ("deepseek/deepseek-v4.1-flash-1214",)
    allowed_writer_models: tuple[str, ...] = ()
    allowed_engines: tuple[catalog.NewAgentEngineId, ...] = ("mem0_oss",)
    allowed_presets: tuple[catalog.PresetId, ...] = ("balanced",)
    allow_advanced_timing: bool = False
    allow_specialised_writers: bool = False
    allow_small_talk: bool = False
    allow_fallbacks: bool = False
    allow_sharing: bool = False
    allow_retention_edit: bool = False
    allow_unverified_models: bool = False
    release_b_rollout_enabled: bool = False
    settings_enabled: bool = False
    runtime_enabled: bool | None = None
    provider_routes: dict[str, catalog.RouteId] = field(
        default_factory=lambda: {
            "google": "google_byok",
            "anthropic": "anthropic_byok",
            "embedding": catalog.FIXED_EMBEDDING_DEFAULT_ROUTE,
        }
    )
    default_funding_source: catalog.FundingSourceId = "anril_managed"
    credit_fallback_enabled: bool = False
    credit_fallback_sources: tuple[catalog.FundingSourceId, ...] = ()
    daily_limit_usd_pico: int | None = None
    monthly_limit_usd_pico: int | None = None
    emergency_allowance_usd_pico: int = 0
    budget_timezone: str = "UTC"
    alert_thresholds_pct: tuple[int, ...] = (80, 95, 100)
    alert_channels: tuple[str, ...] = ()
    max_retention_memory_days: int | None = None
    max_retention_chat_days: int | None = None
    updated_by: str = ""
    updated_at: str = field(default_factory=_now_iso)

    def validate(self) -> None:
        if not self.tenant_id:
            raise ConfigError("tenant_id is required")
        if self.policy_version < 1:
            raise ConfigError("policy_version must be >= 1")
        for m in self.allowed_reply_models:
            entry = catalog.get_model(m)
            if not entry.can_reply:
                raise ConfigError(f"Model {m!r} does not support reply role")
        for m in self.allowed_writer_models:
            entry = catalog.get_model(m)
            if not entry.can_write and m not in catalog.RETIRED_WRITERS:
                raise ConfigError(f"Model {m!r} does not support writer role")
        for eng in self.allowed_engines:
            catalog.validate_engine_token(eng, allow_legacy=False)
        for preset in self.allowed_presets:
            catalog.get_preset(preset)
        if self.default_funding_source not in ("anril_managed", "customer_byok"):
            raise ConfigError(f"Invalid default_funding_source: {self.default_funding_source!r}")
        for src in self.credit_fallback_sources:
            if src not in ("anril_managed", "customer_byok"):
                raise ConfigError(f"Invalid credit_fallback_source: {src!r}")
        if self.daily_limit_usd_pico is not None and self.daily_limit_usd_pico < 0:
            raise ConfigError("daily_limit_usd_pico cannot be negative")
        if self.monthly_limit_usd_pico is not None and self.monthly_limit_usd_pico < 0:
            raise ConfigError("monthly_limit_usd_pico cannot be negative")
        if self.emergency_allowance_usd_pico < 0:
            raise ConfigError("emergency_allowance_usd_pico cannot be negative")
        emb_route = self.provider_routes.get("embedding", catalog.FIXED_EMBEDDING_DEFAULT_ROUTE)
        if emb_route not in catalog.FIXED_EMBEDDING_ALLOWED_ROUTES:
            raise ConfigError(f"Unsupported embedding route: {emb_route!r}")
        g_route = self.provider_routes.get("google", "google_byok")
        if g_route not in ("google_byok", "direct_google"):
            raise ConfigError(f"Unsupported google route: {g_route!r}")
        a_route = self.provider_routes.get("anthropic", "anthropic_byok")
        if a_route not in ("anthropic_byok", "direct_anthropic"):
            raise ConfigError(f"Unsupported anthropic route: {a_route!r}")
        if self.max_retention_memory_days is not None and self.max_retention_memory_days <= 0:
            raise ConfigError("max_retention_memory_days must be positive")
        if self.max_retention_chat_days is not None and self.max_retention_chat_days <= 0:
            raise ConfigError("max_retention_chat_days must be positive")

    def to_dict(self) -> dict:
        return {
            "tenant_id": self.tenant_id,
            "policy_version": self.policy_version,
            "allowed_reply_models": list(self.allowed_reply_models),
            "allowed_writer_models": list(self.allowed_writer_models),
            "allowed_engines": list(self.allowed_engines),
            "allowed_presets": list(self.allowed_presets),
            "allow_advanced_timing": self.allow_advanced_timing,
            "allow_specialised_writers": self.allow_specialised_writers,
            "allow_small_talk": self.allow_small_talk,
            "allow_fallbacks": self.allow_fallbacks,
            "allow_sharing": self.allow_sharing,
            "allow_retention_edit": self.allow_retention_edit,
            "allow_unverified_models": self.allow_unverified_models,
            "release_b_rollout_enabled": self.release_b_rollout_enabled,
            "settings_enabled": self.settings_enabled,
            "runtime_enabled": self.runtime_enabled,
            "provider_routes": dict(self.provider_routes),
            "default_funding_source": self.default_funding_source,
            "credit_fallback_enabled": self.credit_fallback_enabled,
            "credit_fallback_sources": list(self.credit_fallback_sources),
            "daily_limit_usd_pico": self.daily_limit_usd_pico,
            "monthly_limit_usd_pico": self.monthly_limit_usd_pico,
            "emergency_allowance_usd_pico": self.emergency_allowance_usd_pico,
            "budget_timezone": self.budget_timezone,
            "alert_thresholds_pct": list(self.alert_thresholds_pct),
            "alert_channels": list(self.alert_channels),
            "max_retention_memory_days": self.max_retention_memory_days,
            "max_retention_chat_days": self.max_retention_chat_days,
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class MemoryCategoriesConfig:
    """Phase 4A: configurable memory categories per character (default off, reversible)."""

    enabled: bool = False
    auto_classify: bool = True
    custom_categories: tuple[str, ...] = ()
    allowed_categories: tuple[str, ...] = ()

    def validate(self) -> None:
        if not isinstance(self.enabled, bool) or not isinstance(self.auto_classify, bool):
            raise ConfigError("memory_categories flags must be booleans")
        if len(self.custom_categories) > 30:
            raise ConfigError("At most 30 custom categories are allowed")
        for c in (*self.custom_categories, *self.allowed_categories):
            if not isinstance(c, str) or not c.strip() or len(c) > 48:
                raise ConfigError("Category names must be non-empty strings up to 48 characters")

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "auto_classify": self.auto_classify,
            "custom_categories": list(self.custom_categories),
            "allowed_categories": list(self.allowed_categories),
        }


@dataclass(frozen=True)
class RetrievalConfig:
    """Phase 4B: hybrid search, reranking, thresholds, latest-valid, date window & cross-language."""

    hybrid_enabled: bool = False
    hybrid_semantic_weight: float = 0.7
    rerank_enabled: bool = False
    cross_language_enabled: bool = False
    min_relevance: float = 0.0
    max_results: int = 8
    latest_valid_only: bool = False

    def validate(self) -> None:
        for flag in ("hybrid_enabled", "rerank_enabled", "cross_language_enabled", "latest_valid_only"):
            if not isinstance(getattr(self, flag), bool):
                raise ConfigError(f"{flag} must be a boolean")
        if not (0.0 <= float(self.hybrid_semantic_weight) <= 1.0):
            raise ConfigError("hybrid_semantic_weight must be between 0.0 and 1.0")
        if not (0.0 <= float(self.min_relevance) <= 1.0):
            raise ConfigError("min_relevance must be between 0.0 and 1.0")
        if isinstance(self.max_results, bool) or not isinstance(self.max_results, int) or not (1 <= self.max_results <= 50):
            raise ConfigError("max_results must be an integer between 1 and 50")

    def is_active(self) -> bool:
        return (
            self.hybrid_enabled
            or self.rerank_enabled
            or self.cross_language_enabled
            or self.latest_valid_only
            or self.min_relevance > 0.0
            or self.max_results != 8
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "hybrid_enabled": self.hybrid_enabled,
            "hybrid_semantic_weight": self.hybrid_semantic_weight,
            "rerank_enabled": self.rerank_enabled,
            "cross_language_enabled": self.cross_language_enabled,
            "min_relevance": self.min_relevance,
            "max_results": self.max_results,
            "latest_valid_only": self.latest_valid_only,
        }


@dataclass(frozen=True)
class MemoryDecayConfig:
    """Phase 4C: configurable ranking decay & access prioritisation (separate from hard expiration)."""

    enabled: bool = False
    half_life_days: float = 90.0
    recency_boost: float = 0.15
    frequency_boost: float = 0.10
    permanent_categories: tuple[str, ...] = ("personal", "family", "boundaries", "health")
    min_decay_floor: float = 0.25

    def validate(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ConfigError("memory_decay.enabled must be a boolean")
        if float(self.half_life_days) < 1.0 or float(self.half_life_days) > 3650.0:
            raise ConfigError("half_life_days must be between 1 and 3650")
        if not (0.0 <= float(self.recency_boost) <= 1.0) or not (0.0 <= float(self.frequency_boost) <= 1.0):
            raise ConfigError("recency_boost and frequency_boost must be between 0.0 and 1.0")
        if not (0.05 <= float(self.min_decay_floor) <= 1.0):
            raise ConfigError("min_decay_floor must be between 0.05 and 1.0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "half_life_days": self.half_life_days,
            "recency_boost": self.recency_boost,
            "frequency_boost": self.frequency_boost,
            "permanent_categories": list(self.permanent_categories),
            "min_decay_floor": self.min_decay_floor,
        }


def _categories_from_dict(data: Any) -> MemoryCategoriesConfig:
    if data is None:
        return MemoryCategoriesConfig()
    if isinstance(data, MemoryCategoriesConfig):
        return data
    if not isinstance(data, dict):
        raise ConfigError("memory_categories must be an object")
    allowed_keys = {"enabled", "auto_classify", "custom_categories", "allowed_categories"}
    unknown = sorted(set(data) - allowed_keys)
    if unknown:
        raise ConfigError(f"Unknown memory_categories field(s): {', '.join(unknown)}")
    return MemoryCategoriesConfig(
        enabled=bool(data.get("enabled", False)),
        auto_classify=bool(data.get("auto_classify", True)),
        custom_categories=tuple(data.get("custom_categories") or ()),
        allowed_categories=tuple(data.get("allowed_categories") or ()),
    )


def _retrieval_from_dict(data: Any) -> RetrievalConfig:
    if data is None:
        return RetrievalConfig()
    if isinstance(data, RetrievalConfig):
        return data
    if not isinstance(data, dict):
        raise ConfigError("retrieval_config must be an object")
    allowed_keys = {
        "hybrid_enabled", "hybrid_semantic_weight", "rerank_enabled",
        "cross_language_enabled", "min_relevance", "max_results", "latest_valid_only",
    }
    unknown = sorted(set(data) - allowed_keys)
    if unknown:
        raise ConfigError(f"Unknown retrieval_config field(s): {', '.join(unknown)}")
    return RetrievalConfig(
        hybrid_enabled=bool(data.get("hybrid_enabled", False)),
        hybrid_semantic_weight=float(data.get("hybrid_semantic_weight", 0.7)),
        rerank_enabled=bool(data.get("rerank_enabled", False)),
        cross_language_enabled=bool(data.get("cross_language_enabled", False)),
        min_relevance=float(data.get("min_relevance", 0.0)),
        max_results=int(data.get("max_results", 8)),
        latest_valid_only=bool(data.get("latest_valid_only", False)),
    )


def _decay_from_dict(data: Any) -> MemoryDecayConfig:
    if data is None:
        return MemoryDecayConfig()
    if isinstance(data, MemoryDecayConfig):
        return data
    if not isinstance(data, dict):
        raise ConfigError("memory_decay must be an object")
    allowed_keys = {
        "enabled", "half_life_days", "recency_boost", "frequency_boost",
        "permanent_categories", "min_decay_floor",
    }
    unknown = sorted(set(data) - allowed_keys)
    if unknown:
        raise ConfigError(f"Unknown memory_decay field(s): {', '.join(unknown)}")
    raw_perm = data.get("permanent_categories", ("personal", "family", "boundaries", "health"))
    return MemoryDecayConfig(
        enabled=bool(data.get("enabled", False)),
        half_life_days=float(data.get("half_life_days", 90.0)),
        recency_boost=float(data.get("recency_boost", 0.15)),
        frequency_boost=float(data.get("frequency_boost", 0.10)),
        permanent_categories=tuple(raw_perm),
        min_decay_floor=float(data.get("min_decay_floor", 0.25)),
    )


@dataclass(frozen=True)
class AgentConfig:
    """Versioned per-agent configuration. Zero live inheritance from any tenant default."""

    tenant_id: str
    agent_id: str
    config_version: int = 1
    preset_id: catalog.PresetId = "custom"
    preset_version: str = catalog.PRESET_VERSION
    memory_enabled: bool = True
    engine: catalog.EngineId = ""          # "" = not picked yet; validate() refuses it
    reply_model_id: str = ""              # likewise
    writer_mode: Literal["single", "specialised"] = "single"
    writer_model_id: str | None = None
    specialised_writers: dict[str, str] | None = None
    embedding_model_id: str = catalog.FIXED_EMBEDDING_MODEL
    embedding_dims: int = catalog.FIXED_EMBEDDING_DIMS
    extraction_timing: ExtractionTiming = field(default_factory=lambda: ExtractionTiming(mode="per_exchange"))
    language: str = "ta-en"
    small_talk_enabled: bool = False
    small_talk_model_id: str | None = None
    reply_fallback_chain: tuple[str, ...] = ()
    writer_fallback_chain: tuple[str, ...] = ()
    retention_memory_days: int | None = None
    retention_chat_days: int | None = None
    memory_expiration_date: str | None = None
    sharing_enabled: bool = False
    weekly_tidy_enabled: bool = True
    memory_extraction: MemoryExtractionConfig = field(default_factory=MemoryExtractionConfig)
    memory_categories: MemoryCategoriesConfig = field(default_factory=MemoryCategoriesConfig)
    retrieval_config: RetrievalConfig = field(default_factory=RetrievalConfig)
    memory_decay: MemoryDecayConfig = field(default_factory=MemoryDecayConfig)
    updated_by: str = ""
    updated_at: str = field(default_factory=_now_iso)

    def validate(self, *, allow_legacy_engine: bool = False, keep_writer: bool = False) -> None:
        """keep_writer: an agent going back to Card V1 keeps whatever writer is saved, missing or retired."""
        if not self.tenant_id or not self.agent_id:
            raise ConfigError("tenant_id and agent_id are required")
        if self.config_version < 1:
            raise ConfigError("config_version must be >= 1")
        catalog.validate_engine_token(self.engine, allow_legacy=allow_legacy_engine)
        catalog.get_preset(self.preset_id)
        if (self.embedding_model_id, self.embedding_dims) != (
            catalog.FIXED_EMBEDDING_MODEL,
            catalog.FIXED_EMBEDDING_DIMS,
        ):
            raise ConfigError("Embedding model and dimensions are fixed (gemini-embedding-2, 768)")
        reply_entry = catalog.get_model(self.reply_model_id)
        if not reply_entry.can_reply:
            raise ConfigError(f"Model {self.reply_model_id!r} cannot be used as a reply model")
        if self.writer_mode == "single":
            if not self.writer_model_id and not keep_writer:
                raise ConfigError("Choose a memory writer (writer_model_id is required)")
            if self.specialised_writers is not None:
                raise ConfigError("Single writer mode must not define specialised_writers")
            if not keep_writer and not catalog.get_model(self.writer_model_id).can_write:
                raise ConfigError(
                    f"Model {self.writer_model_id!r} cannot be used as a memory writer; choose another one")
        elif self.writer_mode == "specialised":
            raise ConfigError("Specialised writers are not supported by any engine in this build")
        else:
            raise ConfigError(f"Invalid writer_mode: {self.writer_mode!r}")

        self.extraction_timing.validate()
        if self.small_talk_model_id is not None:
            st = catalog.get_model(self.small_talk_model_id)
            if not st.can_reply:
                raise ConfigError(f"Small-talk model {self.small_talk_model_id!r} cannot be used for replies")
        if self.small_talk_enabled and not self.small_talk_model_id:
            raise ConfigError("Enabling small-talk routing requires selecting a small_talk_model_id")
        if len(set(self.reply_fallback_chain)) != len(self.reply_fallback_chain):
            raise ConfigError("reply_fallback_chain must not contain duplicates")
        if self.reply_model_id in self.reply_fallback_chain:
            raise ConfigError("reply_fallback_chain must not include the primary reply model")
        for m in self.reply_fallback_chain:
            if not catalog.get_model(m).can_reply:
                raise ConfigError(f"Fallback reply model {m!r} does not support replies")
        if len(set(self.writer_fallback_chain)) != len(self.writer_fallback_chain):
            raise ConfigError("writer_fallback_chain must not contain duplicates")
        if self.writer_model_id and self.writer_model_id in self.writer_fallback_chain:
            raise ConfigError("writer_fallback_chain must not include the primary writer model")
        for m in self.writer_fallback_chain:
            if not catalog.get_model(m).can_write and not keep_writer:
                raise ConfigError(f"Fallback writer model {m!r} does not support writing")
        for field_name in ("retention_memory_days", "retention_chat_days"):
            val = getattr(self, field_name)
            if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val <= 0):
                raise ConfigError(f"{field_name} must be a positive integer or null")
        if self.memory_expiration_date is not None:
            if not isinstance(self.memory_expiration_date, str) or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}", self.memory_expiration_date
            ):
                raise ConfigError("memory_expiration_date must be YYYY-MM-DD or null")
            try:
                datetime.strptime(self.memory_expiration_date, "%Y-%m-%d")
            except ValueError as exc:
                raise ConfigError("memory_expiration_date is not a valid calendar date") from exc
        if not isinstance(self.weekly_tidy_enabled, bool):
            raise ConfigError("weekly_tidy_enabled must be a boolean")
        self.memory_extraction.validate()
        self.memory_categories.validate()
        self.retrieval_config.validate()
        self.memory_decay.validate()

    def writer_ids(self) -> tuple[str, ...]:
        if self.writer_mode == "single":
            return (self.writer_model_id,) if self.writer_model_id else ()
        return tuple(dict.fromkeys((self.specialised_writers or {})[c] for c in CATEGORIES))

    def to_dict(self) -> dict:
        return {
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "config_version": self.config_version,
            "preset_id": self.preset_id,
            "preset_version": self.preset_version,
            "memory_enabled": self.memory_enabled,
            "engine": self.engine,
            "reply_model_id": self.reply_model_id,
            "writer_mode": self.writer_mode,
            "writer_model_id": self.writer_model_id,
            "specialised_writers": dict(self.specialised_writers) if self.specialised_writers else None,
            "embedding_model_id": self.embedding_model_id,
            "embedding_dims": self.embedding_dims,
            "extraction_timing": asdict(self.extraction_timing),
            "language": self.language,
            "small_talk_enabled": self.small_talk_enabled,
            "small_talk_model_id": self.small_talk_model_id,
            "reply_fallback_chain": list(self.reply_fallback_chain),
            "writer_fallback_chain": list(self.writer_fallback_chain),
            "retention_memory_days": self.retention_memory_days,
            "retention_chat_days": self.retention_chat_days,
            "memory_expiration_date": self.memory_expiration_date,
            "sharing_enabled": self.sharing_enabled,
            "weekly_tidy_enabled": self.weekly_tidy_enabled,
            "memory_extraction": self.memory_extraction.to_dict(),
            "memory_categories": self.memory_categories.to_dict(),
            "retrieval_config": self.retrieval_config.to_dict(),
            "memory_decay": self.memory_decay.to_dict(),
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class EffectiveConfig:
    """Server-resolved configuration snapshot used by reads, writes, workers, tools, and evals."""

    tenant_id: str
    agent_id: str
    mode: Literal["release_b", "legacy_pinned", "configuration_required"]
    config_version: int
    policy_version: int
    engine: str
    memory_enabled: bool
    preset_id: str | None
    preset_version: str | None
    reply_model_id: str | None
    reply_route: str | None
    reply_funding_source: str | None
    writer_mode: str
    writer_model_id: str | None
    specialised_writers: dict[str, str] | None
    writer_routes: dict[str, str]
    writer_funding_source: str | None
    embedding_model_id: str | None
    embedding_dims: int | None
    embedding_route: str | None
    embedding_funding_source: str | None
    extraction_timing: dict
    language: str
    small_talk_enabled: bool
    small_talk_model_id: str | None
    reply_fallback_chain: tuple[str, ...]
    writer_fallback_chain: tuple[str, ...]
    retention_memory_days: int | None
    retention_chat_days: int | None
    sharing_enabled: bool
    budget_eligible: bool
    dispatch_allowed: bool
    unavailable_reasons: tuple[str, ...] = ()
    legacy_row_snapshot: dict | None = None
    weekly_tidy_enabled: bool = True
    memory_extraction: dict[str, Any] = field(default_factory=lambda: MemoryExtractionConfig().to_dict())
    memory_categories: dict[str, Any] = field(default_factory=lambda: MemoryCategoriesConfig().to_dict())
    retrieval_config: dict[str, Any] = field(default_factory=lambda: RetrievalConfig().to_dict())
    memory_decay: dict[str, Any] = field(default_factory=lambda: MemoryDecayConfig().to_dict())
    memory_expiration_date: str | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["reply_fallback_chain"] = list(self.reply_fallback_chain)
        d["writer_fallback_chain"] = list(self.writer_fallback_chain)
        d["unavailable_reasons"] = list(self.unavailable_reasons)
        d.pop("legacy_row_snapshot", None)
        return d


def default_new_agent_config(
    tenant_id: str,
    agent_id: str,
    *,
    language: str = "ta-en",
    actor_id: str = "",
) -> AgentConfig:
    """The blank settings of a NEW agent: engine, memory writer and reply model are somebody's pick."""
    return AgentConfig(
        tenant_id=tenant_id,
        agent_id=agent_id,
        config_version=1,
        preset_id="custom",
        preset_version=catalog.PRESET_VERSION,
        memory_enabled=True,
        engine="",
        reply_model_id="",
        writer_mode="single",
        writer_model_id=None,
        specialised_writers=None,
        embedding_model_id=catalog.FIXED_EMBEDDING_MODEL,
        embedding_dims=catalog.FIXED_EMBEDDING_DIMS,
        extraction_timing=ExtractionTiming(mode="per_exchange"),
        language=language,
        small_talk_enabled=False,
        small_talk_model_id=None,
        reply_fallback_chain=(),
        writer_fallback_chain=(),
        retention_memory_days=None,
        retention_chat_days=None,
        sharing_enabled=False,
        weekly_tidy_enabled=True,
        memory_extraction=MemoryExtractionConfig(),
        updated_by=actor_id,
    )


def _route_for_model(model_id: str, policy: ClientPolicy) -> catalog.RouteId:
    entry = catalog.get_model(model_id)
    if entry.provider == "google":
        return policy.provider_routes.get("google", entry.default_route)
    if entry.provider == "anthropic":
        return policy.provider_routes.get("anthropic", entry.default_route)
    return entry.default_route


def _provider_for_route(route_id: catalog.RouteId) -> Literal["openrouter", "google", "anthropic"]:
    if route_id == "direct_google":
        return "google"
    if route_id == "direct_anthropic":
        return "anthropic"
    return "openrouter"


def _has_active_credential(
    creds: list[CredentialRef],
    *,
    route_id: catalog.RouteId,
    funding_source: catalog.FundingSourceId,
    fallback_enabled: bool,
    fallback_sources: tuple[catalog.FundingSourceId, ...],
) -> tuple[bool, str | None, str | None]:
    """Return (available, resolved_funding_source, reason)."""
    provider = _provider_for_route(route_id)
    active = [
        c for c in creds
        if c.provider == provider and c.route_id == route_id and c.status == "active" and not c.revoked_at
    ]
    preferred = [c for c in active if c.owner_type == funding_source]
    if preferred:
        if any(c.isolation_verified for c in preferred) or funding_source == "anril_managed":
            return True, funding_source, None
        return False, None, f"credential_isolation_unverified:{route_id}"
    if fallback_enabled:
        for alt in fallback_sources:
            if alt == funding_source:
                continue
            alt_matches = [c for c in active if c.owner_type == alt]
            if alt_matches and (any(c.isolation_verified for c in alt_matches) or alt == "anril_managed"):
                return True, alt, None
    return False, None, f"missing_credential:{route_id}:{funding_source}"


def check_writer_for_engine_switch(
    cfg: AgentConfig,
    policy: ClientPolicy | None,
    target_engine: str,
) -> str | None:
    """Validate a saved memory writer before switching into an engine that requires one.

    Returns a plain-language reason mentioning 'memory writer' if blocked, or None when valid.
    """
    if target_engine == "card":
        return None
    if cfg.writer_mode != "single" or not cfg.writer_model_id:
        return "Choose a single memory writer in this character's settings before switching engines"
    entry = catalog.find_model(cfg.writer_model_id)
    if entry is None or not entry.can_write or entry.verification_status == "blocked":
        return (
            f"Saved memory writer {cfg.writer_model_id!r} can no longer be used; "
            "choose another memory writer first"
        )
    if policy is not None and cfg.writer_model_id not in policy.allowed_writer_models:
        return (
            f"Saved memory writer {cfg.writer_model_id!r} is no longer permitted by client policy; "
            "choose another memory writer first"
        )
    return None


class _StaleConfigVersion(ConflictError):
    """Internal: carries the version found, so the refused edit can be audited after its transaction rolls back."""

    def __init__(self, message: str, current_version: int):
        super().__init__(message)
        self.current_version = current_version


class AgentConfigStore:
    """Durable store for Release B policies, per-agent configs, creds, and audit logs.

    Production keeps it in Postgres (schema release_b, DRAFT_release_b_postgres_20_config.sql): pass a PgTarget.
    A file path (or ":memory:") is the SQLite form used by offline tests and local development; it is refused
    in production.
    """

    def __init__(self, path: "str | Path | PgTarget" = ":memory:"):
        self._lock = threading.RLock()
        self._policy_listeners: list = []
        self._pg = isinstance(path, PgTarget)
        if self._pg:
            self._db = open_db(path)
            self._conn = self._db      # db.execute takes the same "?" SQL, so code and tests that poke _conn still work
            return
        require_local_allowed("AgentConfigStore")
        self._is_memory = str(path) == ":memory:"
        if self._is_memory:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        else:
            p = Path(path)
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
            try:
                p.chmod(0o600)
            except OSError:
                pass
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            PRAGMA secure_delete = ON;
            CREATE TABLE IF NOT EXISTS tenant_ai_policies (
                tenant_id TEXT PRIMARY KEY,
                policy_version INTEGER NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tenant_credential_refs (
                id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                owner_type TEXT NOT NULL,
                provider TEXT NOT NULL,
                route_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                UNIQUE (tenant_id, provider, route_id, owner_type)
            );
            CREATE TABLE IF NOT EXISTS agent_configs (
                tenant_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                config_version INTEGER NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (tenant_id, agent_id)
            );
            CREATE TABLE IF NOT EXISTS config_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id TEXT NOT NULL,
                agent_id TEXT,
                actor_id TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                action TEXT NOT NULL,
                before_redacted TEXT,
                after_redacted TEXT,
                created_at TEXT NOT NULL
            );
            """
        )

    @contextmanager
    def _tx(self, tenant_id: str | None = None, lock: str | None = None):
        """One write transaction. SQLite: BEGIN IMMEDIATE. Postgres: row-level security scoped to `tenant_id`, and
        `lock` (a per-tenant/agent key) makes concurrent writers of the same thing wait for each other, in any process."""
        if self._pg:
            with self._db.tx(tenant=tenant_id, lock=lock) as tx:
                yield tx
            return
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def close(self) -> None:
        if self._pg:
            return      # the pool is shared by every Release B store; the server closes it once
        with self._lock:
            self._conn.close()

    def _audit(
        self,
        conn: sqlite3.Connection,
        *,
        tenant_id: str,
        agent_id: str | None,
        actor: Actor,
        action: str,
        before: dict | None,
        after: dict | None,
    ) -> None:
        conn.execute(
            """INSERT INTO config_audit_log
               (tenant_id, agent_id, actor_id, actor_role, action, before_redacted, after_redacted, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                tenant_id,
                agent_id,
                actor.user_id,
                actor.role,
                action,
                json.dumps(_redact_dict(before)) if before is not None else None,
                json.dumps(_redact_dict(after)) if after is not None else None,
                _now_iso(),
            ),
        )

    # --- Client Policy (Admin-only) ------------------------------------------

    def get_policy(self, tenant_id: str, actor: Actor) -> ClientPolicy | None:
        if not actor.can_access_tenant(tenant_id):
            raise PermissionDeniedError("Cross-tenant policy read denied")
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM tenant_ai_policies WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()
        if not row:
            return None
        return _policy_from_dict(json.loads(row["payload"]))

    def get_policy_internal(self, tenant_id: str) -> ClientPolicy | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM tenant_ai_policies WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()
        return _policy_from_dict(json.loads(row["payload"])) if row else None

    def put_policy(
        self,
        policy: ClientPolicy,
        actor: Actor,
        *,
        expected_version: int | None = None,
    ) -> ClientPolicy:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may modify client AI policies")
        policy.validate()
        raw_dict = policy.to_dict()
        _assert_no_secrets(raw_dict)
        with self._tx(policy.tenant_id, f"policy:{policy.tenant_id}") as conn:
            row = conn.execute(
                "SELECT policy_version, payload FROM tenant_ai_policies WHERE tenant_id = ?",
                (policy.tenant_id,),
            ).fetchone()
            before = json.loads(row["payload"]) if row else None
            current_ver = row["policy_version"] if row else 0
            if expected_version is not None and current_ver != expected_version:
                raise ConflictError(
                    f"Stale policy_version: expected {expected_version}, current is {current_ver}"
                )
            if policy.runtime_enabled is False and (not before or before.get("runtime_enabled") is not False):
                configured = conn.execute(
                    "SELECT 1 FROM agent_configs WHERE tenant_id = ? LIMIT 1", (policy.tenant_id,)
                ).fetchone()
                if configured:
                    raise ConflictError("Live AI & Memory cannot be turned off while this client has configured agents.")
            next_ver = current_ver + 1
            saved = ClientPolicy(
                **{**policy.to_dict(), "policy_version": next_ver, "updated_by": actor.user_id, "updated_at": _now_iso(),
                   "allowed_reply_models": tuple(policy.allowed_reply_models),
                   "allowed_writer_models": tuple(policy.allowed_writer_models),
                   "allowed_engines": tuple(policy.allowed_engines),
                   "allowed_presets": tuple(policy.allowed_presets),
                   "credit_fallback_sources": tuple(policy.credit_fallback_sources),
                   "alert_thresholds_pct": tuple(policy.alert_thresholds_pct),
                   "alert_channels": tuple(policy.alert_channels)}
            )
            conn.execute(
                """INSERT INTO tenant_ai_policies (tenant_id, policy_version, payload)
                   VALUES (?, ?, ?)
                   ON CONFLICT(tenant_id) DO UPDATE SET policy_version=excluded.policy_version, payload=excluded.payload""",
                (saved.tenant_id, saved.policy_version, json.dumps(saved.to_dict())),
            )
            self._audit(
                conn,
                tenant_id=saved.tenant_id,
                agent_id=None,
                actor=actor,
                action="operator.client_policy_updated",
                before=before,
                after=saved.to_dict(),
            )
        for listener in list(self._policy_listeners):
            listener(saved)   # e.g. the spending ledger takes the new limits now; errors reach the caller
        return saved

    def add_policy_listener(self, listener) -> None:
        """Called with each saved ClientPolicy right after it commits."""
        self._policy_listeners.append(listener)

    def list_policy_tenants(self) -> list[str]:
        with self._lock:
            return [r["tenant_id"] for r in self._conn.execute("SELECT tenant_id FROM tenant_ai_policies")]

    def has_agent_configs(self, tenant_id: str) -> bool:
        """Whether any agent of this client has Release B settings (so may hold Release B memory)."""
        with self._lock:
            return self._conn.execute("SELECT 1 FROM agent_configs WHERE tenant_id = ? LIMIT 1",
                                      (tenant_id,)).fetchone() is not None

    def list_agent_keys(self) -> list[tuple[str, str]]:
        """(client, agent) for every agent with Release B settings, whether or not its memory is on."""
        with self._lock:
            return [(r["tenant_id"], r["agent_id"]) for r in self._conn.execute(
                "SELECT tenant_id, agent_id FROM agent_configs ORDER BY tenant_id, agent_id").fetchall()]

    def delete_agent_config(self, tenant_id: str, agent_id: str) -> bool:
        """The character was deleted: its Release B settings go too (the audit trail stays)."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM agent_configs WHERE tenant_id = ? AND agent_id = ?",
                                     (tenant_id, agent_id))
            self._conn.commit()
            return cur.rowcount > 0

    def delete_tenant_configs(self, tenant_id: str) -> int:
        """The client was deleted: every agent's Release B settings go too (the audit trail stays)."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM agent_configs WHERE tenant_id = ?", (tenant_id,))
            self._conn.commit()
            return cur.rowcount

    # --- Credential References (Admin-only writes; masked reads) -------------

    def register_credential_ref(
        self,
        cred: CredentialRef,
        actor: Actor,
    ) -> CredentialRef:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may register credentials")
        if any(p.search(cred.secret_ref) for p in _SECRET_PATTERNS):
            raise ConfigError("secret_ref must be a vault pointer, never a raw API key")
        if cred.workspace_tag and any(p.search(cred.workspace_tag) for p in _SECRET_PATTERNS):
            raise ConfigError("workspace_tag must never contain a raw API key or secret")
        safe_tail = _mask_tail(cred.masked_tail)
        saved = CredentialRef(**{**asdict(cred), "masked_tail": safe_tail, "created_by": actor.user_id})
        with self._tx(saved.tenant_id, f"cred:{saved.tenant_id}") as conn:
            conn.execute(
                """INSERT INTO tenant_credential_refs (id, tenant_id, owner_type, provider, route_id, payload)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(tenant_id, provider, route_id, owner_type)
                   DO UPDATE SET id=excluded.id, payload=excluded.payload""",
                (saved.id, saved.tenant_id, saved.owner_type, saved.provider, saved.route_id, json.dumps(asdict(saved))),
            )
            self._audit(
                conn,
                tenant_id=saved.tenant_id,
                agent_id=None,
                actor=actor,
                action="operator.credential_ref_saved",
                before=None,
                after=saved.public_dict(),
            )
        return saved

    def revoke_credential_ref(self, tenant_id: str, cred_id: str, actor: Actor) -> CredentialRef:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may revoke credentials")
        with self._tx(tenant_id, f"cred:{tenant_id}") as conn:
            row = conn.execute(
                "SELECT payload FROM tenant_credential_refs WHERE tenant_id = ? AND id = ?",
                (tenant_id, cred_id),
            ).fetchone()
            if not row:
                raise ConfigError("Credential reference not found")
            before = json.loads(row["payload"])
            updated = CredentialRef(**{**before, "status": "revoked", "revoked_at": _now_iso()})
            conn.execute(
                "UPDATE tenant_credential_refs SET payload = ? WHERE tenant_id = ? AND id = ?",
                (json.dumps(asdict(updated)), tenant_id, cred_id),
            )
            self._audit(
                conn,
                tenant_id=tenant_id,
                agent_id=None,
                actor=actor,
                action="operator.credential_ref_revoked",
                before=CredentialRef(**before).public_dict(),
                after=updated.public_dict(),
            )
            return updated

    def list_credential_refs(self, tenant_id: str, actor: Actor) -> list[CredentialRef]:
        if not actor.is_admin():
            raise PermissionDeniedError("Only Anril admins may inspect credential metadata")
        return self.list_credential_refs_internal(tenant_id)

    def list_credential_refs_internal(self, tenant_id: str) -> list[CredentialRef]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload FROM tenant_credential_refs WHERE tenant_id = ?", (tenant_id,)
            ).fetchall()
        return [CredentialRef(**json.loads(r["payload"])) for r in rows]

    def find_byok_workspace_owner(
        self, *, provider: str, route_id: str, workspace_tag: str
    ) -> str | None:
        """Durable cross-tenant BYOK workspace uniqueness check (survives restarts)."""
        norm = workspace_tag.strip()
        with self._lock:
            rows = self._conn.execute(
                "SELECT tenant_id, payload FROM tenant_credential_refs "
                "WHERE owner_type = 'customer_byok' AND provider = ? AND route_id = ?",
                (provider, route_id),
            ).fetchall()
        for row in rows:
            data = json.loads(row["payload"])
            if (
                data.get("status") == "active"
                and not data.get("revoked_at")
                and (data.get("workspace_tag") or "").strip() == norm
            ):
                return str(row["tenant_id"])
        return None

    # --- Per-Agent Configuration (No live inheritance!) ----------------------

    def get_agent_config(self, tenant_id: str, agent_id: str, actor: Actor) -> AgentConfig | None:
        if not actor.can_access_tenant(tenant_id):
            raise PermissionDeniedError("Cross-tenant agent config read denied")
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM agent_configs WHERE tenant_id = ? AND agent_id = ?",
                (tenant_id, agent_id),
            ).fetchone()
        return _agent_from_dict(json.loads(row["payload"])) if row else None

    def get_agent_config_internal(self, tenant_id: str, agent_id: str) -> AgentConfig | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM agent_configs WHERE tenant_id = ? AND agent_id = ?",
                (tenant_id, agent_id),
            ).fetchone()
        return _agent_from_dict(json.loads(row["payload"])) if row else None

    def _check_against_policy(
        self,
        cfg: AgentConfig,
        policy: ClientPolicy,
        *,
        is_existing: bool,
        prev: AgentConfig | None,
        allow_legacy_rollback: bool = False,
    ) -> None:
        is_verified_card_rollback = (
            allow_legacy_rollback
            and is_existing
            and prev is not None
            and cfg.engine == "card"
            and prev.engine != "card"
        )
        if (
            cfg.engine not in policy.allowed_engines
            and not (is_existing and prev and cfg.engine == prev.engine)
            and not is_verified_card_rollback
        ):
            raise PermissionDeniedError(f"Engine {cfg.engine!r} is not permitted for this client")
        if cfg.reply_model_id not in policy.allowed_reply_models and not (is_existing and prev and cfg.reply_model_id == prev.reply_model_id):
            raise PermissionDeniedError(f"Reply model {cfg.reply_model_id!r} is not permitted for this client")
        for w in cfg.writer_ids():
            prev_writers = prev.writer_ids() if prev else ()
            if w not in policy.allowed_writer_models and not (is_existing and w in prev_writers):
                raise PermissionDeniedError(f"Writer model {w!r} is not permitted for this client")
        if cfg.preset_id != "custom" and cfg.preset_id not in policy.allowed_presets and not (is_existing and prev and cfg.preset_id == prev.preset_id):
            raise PermissionDeniedError(f"Preset {cfg.preset_id!r} is not permitted for this client")
        if cfg.writer_mode == "specialised" and not policy.allow_specialised_writers:
            raise PermissionDeniedError("Specialised writers are not permitted for this client")
        if cfg.small_talk_enabled and not policy.allow_small_talk:
            raise PermissionDeniedError("Small-talk routing is not permitted for this client")
        if (cfg.reply_fallback_chain or cfg.writer_fallback_chain) and not policy.allow_fallbacks:
            raise PermissionDeniedError("Fallback chains are not permitted for this client")
        if cfg.sharing_enabled and not policy.allow_sharing:
            raise PermissionDeniedError("Cross-agent memory sharing is not permitted for this client")
        default_timing_mode = "per_exchange"
        if (
            cfg.extraction_timing.mode != default_timing_mode
            or cfg.extraction_timing.batch_size is not None
            or cfg.extraction_timing.inactivity_seconds is not None
            or cfg.extraction_timing.max_delay_seconds is not None
        ) and not policy.allow_advanced_timing:
            raise PermissionDeniedError("Advanced extraction timing is not permitted for this client")
        if cfg.retention_memory_days is not None:
            if not policy.allow_retention_edit and not (is_existing and prev and cfg.retention_memory_days == prev.retention_memory_days):
                raise PermissionDeniedError("Retention editing is not permitted for this client")
            if policy.max_retention_memory_days and cfg.retention_memory_days > policy.max_retention_memory_days:
                raise ConfigError("retention_memory_days exceeds client maximum")
        if cfg.retention_chat_days is not None:
            if not policy.allow_retention_edit and not (is_existing and prev and cfg.retention_chat_days == prev.retention_chat_days):
                raise PermissionDeniedError("Retention editing is not permitted for this client")
            if policy.max_retention_chat_days and cfg.retention_chat_days > policy.max_retention_chat_days:
                raise ConfigError("retention_chat_days exceeds client maximum")
        if cfg.memory_expiration_date is not None:
            if not policy.allow_retention_edit and not (is_existing and prev and cfg.memory_expiration_date == prev.memory_expiration_date):
                raise PermissionDeniedError("Retention editing is not permitted for this client")

        # Blocked models are always refused.
        check_models = (
            cfg.reply_model_id,
            *cfg.writer_ids(),
            *cfg.reply_fallback_chain,
            *cfg.writer_fallback_chain,
            *((cfg.small_talk_model_id,) if cfg.small_talk_enabled and cfg.small_talk_model_id else ()),
        )
        for mid in check_models:
            entry = catalog.get_model(mid)
            if entry.verification_status == "blocked":
                raise ConfigError(f"Model {mid!r} is blocked and cannot be activated")

        # Check fallback chain permissions
        for m in cfg.reply_fallback_chain:
            if m not in policy.allowed_reply_models:
                raise PermissionDeniedError(f"Fallback reply model {m!r} is not permitted for this client")
        for m in cfg.writer_fallback_chain:
            if m not in policy.allowed_writer_models:
                raise PermissionDeniedError(f"Fallback writer model {m!r} is not permitted for this client")

    def create_agent_config(
        self,
        tenant_id: str,
        agent_id: str,
        actor: Actor,
        *,
        overrides: dict[str, Any] | None = None,
        language: str = "ta-en",
        expected_policy_version: int | None = None,
    ) -> AgentConfig:
        """Create a new agent's explicit, isolated config. Saves what was sent; a preset fills nothing."""
        if not actor.can_edit_agent(tenant_id):
            raise PermissionDeniedError("Actor cannot create agent configuration for this tenant")
        policy = self.get_policy_internal(tenant_id)
        if not policy:
            raise ConfigError("Client AI policy is not configured; an admin must configure allowed models and routes first")
        base = default_new_agent_config(tenant_id, agent_id, language=language, actor_id=actor.user_id)
        data = base.to_dict()
        if overrides:
            _assert_no_secrets(overrides)
            if "tenant_id" in overrides or "agent_id" in overrides or "config_version" in overrides:
                raise ConfigError("Cannot override tenant_id, agent_id, or config_version")
            if "preset_id" in overrides:
                preset = catalog.get_preset(overrides["preset_id"])
                if preset.id not in policy.allowed_presets and preset.id != "custom":
                    raise PermissionDeniedError(f"Preset {preset.id!r} is not permitted for this client")
                data["preset_version"] = preset.version
            data.update(overrides)
        for key, label in (("engine", "memory engine"), ("writer_model_id", "memory writer"),
                           ("reply_model_id", "reply model")):
            if not data.get(key):
                raise ConfigError(f"Choose a {label} for this agent ({key} is required)")
        data["preset_id"] = catalog.classify_preset(
            preset_id=data.get("preset_id"),
            engine=data.get("engine"),
            writer_model_id=data.get("writer_model_id"),
            reply_model_id=data.get("reply_model_id"),
        )
        cfg = _agent_from_dict({**data, "tenant_id": tenant_id, "agent_id": agent_id, "config_version": 1, "updated_by": actor.user_id, "updated_at": _now_iso()})
        cfg.validate(allow_legacy_engine=False)
        self._check_against_policy(cfg, policy, is_existing=False, prev=None)
        with self._tx(tenant_id, f"agent:{tenant_id}:{agent_id}") as conn:
            self._check_create_policy(conn, tenant_id, expected_policy_version)
            exists = conn.execute(
                "SELECT 1 FROM agent_configs WHERE tenant_id = ? AND agent_id = ?", (tenant_id, agent_id)
            ).fetchone()
            if exists:
                raise ConflictError("Agent configuration already exists")
            conn.execute(
                "INSERT INTO agent_configs (tenant_id, agent_id, config_version, payload) VALUES (?, ?, ?, ?)",
                (tenant_id, agent_id, cfg.config_version, json.dumps(cfg.to_dict())),
            )
            self._audit(
                conn,
                tenant_id=tenant_id,
                agent_id=agent_id,
                actor=actor,
                action="agent.config_created",
                before=None,
                after=cfg.to_dict(),
            )
        return cfg

    def stage_migration_destination(
        self,
        tenant_id: str,
        agent_id: str,
        actor: Actor,
        *,
        writer_model_id: str | None,
        reply_model_id: str,
        memory_enabled: bool,
        target_engine: str = "mem0_oss",
        language: str | None = None,
        dry_run: bool = False,
    ) -> AgentConfig:
        """Admin only: save the settings a legacy (Card V1) agent will run on after its migration switch.

        The saved row stays pinned to engine 'card', so the chat keeps serving from Card V1 (owns_agent is
        False for a legacy engine) while memories are copied and verified. The verified cutover flips only the
        engine to the target. Every other value is checked now, against the client's policy, as if the
        target engine were already active, so the switch cannot fail on a setting. Idempotent for a row
        that is still staged with the same memory writer; refuses an agent that already runs on Release B.
        The memory writer is the admin's pick: none picked, or a different one than the saved row has, is refused.
        Example: Jothidar AI (Card V1, model deepseek/deepseek-v4.1-flash-1214, Level 2), writer picked
        openai/gpt-6-luna -> staged row engine='card', reply model unchanged, that writer, memory on.
        """
        if not actor.is_admin():
            raise PermissionDeniedError("Only an Anril admin may stage a migration destination")
        policy = self.get_policy_internal(tenant_id)
        if policy is None:
            raise ConfigError("Client AI policy is not configured; an admin must configure it first")
        if not writer_model_id:
            raise ConfigError("Choose a memory writer (writer_model_id is required)")
        existing = self.get_agent_config_internal(tenant_id, agent_id)
        if existing is not None:
            if existing.engine == "card":
                if existing.writer_model_id != writer_model_id:
                    raise ConflictError("This character's saved settings have a different memory writer, or none. "
                                        "Change it in the character's settings first, or pick the saved one")
                # A row moved back to Card V1 keeps whatever writer it had: check it as the switch will, before any
                # paid copying.
                ready = _agent_from_dict({**existing.to_dict(), "engine": target_engine})
                ready.validate(allow_legacy_engine=False)
                if writer_model_id not in policy.allowed_writer_models:
                    raise PermissionDeniedError(f"Writer model {writer_model_id!r} is not permitted for this client")
                self._check_against_policy(ready, policy, is_existing=True, prev=existing)
                return existing
            raise ConflictError("This character already uses the new memory settings; nothing to migrate.")
        base = default_new_agent_config(tenant_id, agent_id, language=language or "ta-en", actor_id=actor.user_id)
        data = base.to_dict()
        data.update(engine=target_engine, writer_model_id=writer_model_id, reply_model_id=reply_model_id,
                    memory_enabled=bool(memory_enabled))
        data["preset_id"] = catalog.classify_preset(
            preset_id=data.get("preset_id"), engine=data.get("engine"),
            writer_model_id=data.get("writer_model_id"), reply_model_id=data.get("reply_model_id"))
        dest = _agent_from_dict({**data, "tenant_id": tenant_id, "agent_id": agent_id, "config_version": 1,
                                 "updated_by": actor.user_id, "updated_at": _now_iso()})
        dest.validate(allow_legacy_engine=False)
        self._check_against_policy(dest, policy, is_existing=False, prev=None)
        staged = _agent_from_dict({**dest.to_dict(), "engine": "card"})
        staged.validate(allow_legacy_engine=True)
        if dry_run:
            return staged
        with self._tx(tenant_id, f"agent:{tenant_id}:{agent_id}") as conn:
            self._check_create_policy(conn, tenant_id, policy.policy_version)
            if conn.execute("SELECT 1 FROM agent_configs WHERE tenant_id = ? AND agent_id = ?",
                            (tenant_id, agent_id)).fetchone():
                raise ConflictError("Agent configuration already exists")
            conn.execute(
                "INSERT INTO agent_configs (tenant_id, agent_id, config_version, payload) VALUES (?, ?, ?, ?)",
                (tenant_id, agent_id, staged.config_version, json.dumps(staged.to_dict())),
            )
            self._audit(conn, tenant_id=tenant_id, agent_id=agent_id, actor=actor,
                        action="agent.migration_destination_staged", before=None, after=staged.to_dict())
        return staged

    def _check_create_policy(self, conn, tenant_id: str, expected_version: int | None) -> None:
        # Serialize config insertion with runtime disable so a new agent cannot be stranded by a racing save.
        if self._pg:
            conn.lock(f"policy:{tenant_id}")
        row = conn.execute("SELECT policy_version, payload FROM tenant_ai_policies WHERE tenant_id = ?",
                           (tenant_id,)).fetchone()
        if row is None or (expected_version is not None and row["policy_version"] != expected_version):
            raise ConflictError("The client's AI & Memory policy changed. Reload and try again.")
        if json.loads(row["payload"]).get("runtime_enabled") is False:
            raise ConflictError("Enable live AI & Memory for this client before configuring agents.")

    def update_agent_config(
        self,
        tenant_id: str,
        agent_id: str,
        patch: dict[str, Any],
        actor: Actor,
        *,
        expected_version: int,
        allow_engine_switch: bool = False,
        allow_legacy_rollback: bool = False,
        origin: str = "settings",
    ) -> AgentConfig:
        """Optimistically-locked partial update to one agent. Siblings remain untouched.

        An edit refused because someone else saved first (stale expected_version) rolls back, but is still written
        to the audit log, in its own transaction: the trail shows both attempts, the winner's and the loser's.
        origin: where the change came from (CHANGE_ACTIONS); it only names the audit row."""
        if origin not in CHANGE_ACTIONS:
            raise ConfigError(f"Unknown change origin {origin!r}")
        try:
            return self._update_agent_config(tenant_id, agent_id, patch, actor, expected_version=expected_version,
                                             allow_engine_switch=allow_engine_switch,
                                             allow_legacy_rollback=allow_legacy_rollback,
                                             action=CHANGE_ACTIONS[origin])
        except _StaleConfigVersion as stale:
            with self._tx(tenant_id, f"agent:{tenant_id}:{agent_id}") as conn:
                self._audit(conn, tenant_id=tenant_id, agent_id=agent_id, actor=actor,
                            action="agent.config_update_rejected_stale_version", before=None,
                            after={"expected_version": expected_version, "current_version": stale.current_version})
            raise ConflictError(str(stale)) from None

    def preview_agent_config_update(
        self, tenant_id: str, agent_id: str, patch: dict[str, Any], actor: Actor, *, expected_version: int,
    ) -> tuple[AgentConfig, EffectiveConfig]:
        """What update_agent_config would save, and whether it could run (models, keys, limits). Saves nothing:
        the same checks run, so a change that cannot be saved raises here exactly as it would there."""
        candidate = self._update_agent_config(tenant_id, agent_id, patch, actor,
                                              expected_version=expected_version, dry_run=True)
        return candidate, self.resolve_effective(tenant_id, agent_id, actor=actor, candidate=candidate)

    def _update_agent_config(
        self,
        tenant_id: str,
        agent_id: str,
        patch: dict[str, Any],
        actor: Actor,
        *,
        expected_version: int,
        allow_engine_switch: bool = False,
        allow_legacy_rollback: bool = False,
        action: str = "agent.config_updated",
        dry_run: bool = False,
    ) -> AgentConfig:
        if not actor.can_edit_agent(tenant_id):
            raise PermissionDeniedError("Actor cannot edit agent configuration for this tenant")
        _assert_no_secrets(patch)
        if any(k in patch for k in ("tenant_id", "agent_id", "config_version")):
            raise ConfigError("Cannot modify tenant_id, agent_id, or config_version directly")
        policy = self.get_policy_internal(tenant_id)
        if not policy:
            raise ConfigError("Client AI policy is not configured")

        with self._tx(tenant_id, f"agent:{tenant_id}:{agent_id}") as conn:
            row = conn.execute(
                "SELECT config_version, payload FROM agent_configs WHERE tenant_id = ? AND agent_id = ?",
                (tenant_id, agent_id),
            ).fetchone()
            if not row:
                raise ConfigError("Agent configuration not found (legacy agents must use the migration flow)")
            current_ver = row["config_version"]
            if current_ver != expected_version:
                raise _StaleConfigVersion(
                    f"Stale config_version: expected {expected_version}, current is {current_ver}. Reload and retry.",
                    current_ver)
            before_dict = json.loads(row["payload"])
            prev = _agent_from_dict(before_dict)
            merged = copy.deepcopy(before_dict)

            if "preset_id" in patch:
                preset = catalog.get_preset(patch["preset_id"])
                if preset.id != "custom" and preset.id not in policy.allowed_presets:
                    raise PermissionDeniedError(f"Preset {preset.id!r} is not permitted for this client")
                merged["preset_version"] = preset.version

            if prev.writer_model_id and "writer_model_id" in patch and not patch["writer_model_id"]:
                raise ConfigError("A saved memory writer cannot be cleared; choose another one")
            merged.update(patch)
            if merged["engine"] != prev.engine and not allow_engine_switch:
                raise MigrationRequiredError(
                    f"Switching engine from {prev.engine!r} to {merged['engine']!r} requires the verified migration flow"
                )
            merged["preset_id"] = catalog.classify_preset(
                preset_id=merged.get("preset_id"),
                engine=merged.get("engine"),
                writer_model_id=merged.get("writer_model_id"),
                reply_model_id=merged.get("reply_model_id"),
            )
            merged["config_version"] = current_ver + 1
            merged["updated_by"] = actor.user_id
            merged["updated_at"] = _now_iso()
            updated = _agent_from_dict(merged)
            # M4 fix: allow non-engine PATCH edits on an agent already rolled back to legacy 'card'.
            updated.validate(
                allow_legacy_engine=(allow_engine_switch or (prev.engine == "card" and merged["engine"] == "card")),
                keep_writer=updated.engine == "card" and updated.writer_model_id == prev.writer_model_id,
            )
            self._check_against_policy(
                updated,
                policy,
                is_existing=True,
                prev=prev,
                allow_legacy_rollback=allow_engine_switch and allow_legacy_rollback,
            )

            if dry_run:
                return updated
            conn.execute(
                "UPDATE agent_configs SET config_version = ?, payload = ? WHERE tenant_id = ? AND agent_id = ?",
                (updated.config_version, json.dumps(updated.to_dict()), tenant_id, agent_id),
            )
            self._audit(
                conn,
                tenant_id=tenant_id,
                agent_id=agent_id,
                actor=actor,
                action=action,
                before=before_dict,
                after=updated.to_dict(),
            )
            return updated

    def list_audit_events(self, tenant_id: str, actor: Actor, *, agent_id: str | None = None) -> list[dict]:
        if not actor.can_access_tenant(tenant_id):
            raise PermissionDeniedError("Cross-tenant audit read denied")
        with self._lock:
            if agent_id:
                rows = self._conn.execute(
                    "SELECT * FROM config_audit_log WHERE tenant_id = ? AND agent_id = ? ORDER BY id DESC",
                    (tenant_id, agent_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM config_audit_log WHERE tenant_id = ? ORDER BY id DESC", (tenant_id,)
                ).fetchall()
        return [
            {
                "id": r["id"],
                "tenant_id": r["tenant_id"],
                "agent_id": r["agent_id"],
                "actor_id": r["actor_id"],
                "actor_role": r["actor_role"],
                "action": r["action"],
                "before_redacted": json.loads(r["before_redacted"]) if r["before_redacted"] else None,
                "after_redacted": json.loads(r["after_redacted"]) if r["after_redacted"] else None,
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # --- Effective Config Resolver (reads, writes, workers, tools, evals) ---

    def resolve_effective(
        self,
        tenant_id: str,
        agent_id: str,
        *,
        actor: Actor | None = None,
        legacy_companion: dict | None = None,
        budget_ok: bool = True,
        candidate: AgentConfig | None = None,
    ) -> EffectiveConfig:
        """Resolve exact runtime config without silent substitution or legacy auto-migration.

        If no Release B config exists for this agent, returns mode='legacy_pinned' using the
        existing companion row untouched (Decision 01).
        """
        if actor is not None and not actor.can_access_tenant(tenant_id):
            raise PermissionDeniedError("Cross-tenant effective config read denied")

        cfg = candidate if candidate is not None else self.get_agent_config_internal(tenant_id, agent_id)
        policy = self.get_policy_internal(tenant_id)

        if cfg is None:
            # Existing legacy agent: NEVER auto-migrate or substitute defaults.
            snap = dict(legacy_companion) if legacy_companion else {}
            legacy_engine = snap.get("memory_engine") or "card"
            legacy_level = int(snap.get("memory_level") or 1)
            return EffectiveConfig(
                tenant_id=tenant_id,
                agent_id=agent_id,
                mode="legacy_pinned",
                config_version=0,
                policy_version=policy.policy_version if policy else 0,
                engine=legacy_engine,
                memory_enabled=legacy_level >= 2,
                preset_id=None,
                preset_version=None,
                reply_model_id=snap.get("model"),
                reply_route=None,
                reply_funding_source=None,
                writer_mode="single",
                writer_model_id=None,
                specialised_writers=None,
                writer_routes={},
                writer_funding_source=None,
                embedding_model_id=None,
                embedding_dims=None,
                embedding_route=None,
                embedding_funding_source=None,
                extraction_timing={"mode": "legacy"},
                language=snap.get("language") or "ta-en",
                small_talk_enabled=bool(snap.get("small_talk_model")),
                small_talk_model_id=snap.get("small_talk_model"),
                reply_fallback_chain=(),
                writer_fallback_chain=(),
                retention_memory_days=None,
                retention_chat_days=None,
                sharing_enabled=False,
                budget_eligible=budget_ok,
                dispatch_allowed=budget_ok,
                unavailable_reasons=() if budget_ok else ("budget_limit_reached",),
                legacy_row_snapshot=snap,
            )

        reasons: list[str] = []
        if not policy:
            reasons.append("client_policy_missing")
            return EffectiveConfig(
                tenant_id=tenant_id,
                agent_id=agent_id,
                mode="configuration_required",
                config_version=cfg.config_version,
                policy_version=0,
                engine=cfg.engine,
                memory_enabled=cfg.memory_enabled,
                preset_id=cfg.preset_id,
                preset_version=cfg.preset_version,
                reply_model_id=cfg.reply_model_id,
                reply_route=None,
                reply_funding_source=None,
                writer_mode=cfg.writer_mode,
                writer_model_id=cfg.writer_model_id,
                specialised_writers=dict(cfg.specialised_writers) if cfg.specialised_writers else None,
                writer_routes={},
                writer_funding_source=None,
                embedding_model_id=cfg.embedding_model_id,
                embedding_dims=cfg.embedding_dims,
                embedding_route=None,
                embedding_funding_source=None,
                extraction_timing=asdict(cfg.extraction_timing),
                language=cfg.language,
                small_talk_enabled=cfg.small_talk_enabled,
                small_talk_model_id=cfg.small_talk_model_id,
                reply_fallback_chain=cfg.reply_fallback_chain,
                writer_fallback_chain=cfg.writer_fallback_chain,
                retention_memory_days=cfg.retention_memory_days,
                retention_chat_days=cfg.retention_chat_days,
                sharing_enabled=cfg.sharing_enabled,
                budget_eligible=False,
                dispatch_allowed=False,
                unavailable_reasons=tuple(reasons),
                weekly_tidy_enabled=cfg.weekly_tidy_enabled,
                memory_extraction=cfg.memory_extraction.to_dict(),
                memory_categories=cfg.memory_categories.to_dict(),
                retrieval_config=cfg.retrieval_config.to_dict(),
                memory_decay=cfg.memory_decay.to_dict(),
                memory_expiration_date=cfg.memory_expiration_date,
            )

        creds = self.list_credential_refs_internal(tenant_id)
        reply_route = _route_for_model(cfg.reply_model_id, policy)
        reply_ok, reply_fund, reply_reason = _has_active_credential(
            creds,
            route_id=reply_route,
            funding_source=policy.default_funding_source,
            fallback_enabled=policy.credit_fallback_enabled,
            fallback_sources=policy.credit_fallback_sources,
        )
        if not reply_ok and reply_reason:
            reasons.append(f"reply:{reply_reason}")
        if cfg.reply_model_id not in policy.allowed_reply_models:
            reasons.append(f"reply_model_not_allowed:{cfg.reply_model_id}")
        reply_entry = catalog.find_model(cfg.reply_model_id)
        if reply_entry is not None:
            if reply_entry.verification_status == "blocked":
                reasons.append(f"reply_model_blocked:{cfg.reply_model_id}")

        writer_routes: dict[str, str] = {}
        writer_fund: str | None = None
        # A saved writer that is missing or can no longer write is named, never swapped.
        if cfg.engine != "card" and cfg.writer_mode == "single":
            if not cfg.writer_model_id:
                reasons.append("writer_model_not_chosen")
            elif not getattr(catalog.find_model(cfg.writer_model_id), "can_write", False):
                reasons.append(f"writer_model_retired:{cfg.writer_model_id}")
        if cfg.memory_enabled:
            for wid in cfg.writer_ids():
                if catalog.find_model(wid) is None:   # gone from the catalogue: reported above
                    continue
                wr = _route_for_model(wid, policy)
                writer_routes[wid] = wr
                w_ok, wf, w_reason = _has_active_credential(
                    creds,
                    route_id=wr,
                    funding_source=policy.default_funding_source,
                    fallback_enabled=policy.credit_fallback_enabled,
                    fallback_sources=policy.credit_fallback_sources,
                )
                if not w_ok and w_reason:
                    reasons.append(f"writer:{w_reason}")
                elif writer_fund is None:
                    writer_fund = wf
                if wid not in policy.allowed_writer_models:
                    reasons.append(f"writer_model_not_allowed:{wid}")
                w_entry = catalog.find_model(wid)
                if w_entry is not None:
                    if w_entry.verification_status == "blocked":
                        reasons.append(f"writer_model_blocked:{wid}")

            emb_route = policy.provider_routes.get("embedding", catalog.FIXED_EMBEDDING_DEFAULT_ROUTE)
            e_ok, emb_fund, e_reason = _has_active_credential(
                creds,
                route_id=emb_route,
                funding_source=policy.default_funding_source,
                fallback_enabled=policy.credit_fallback_enabled,
                fallback_sources=policy.credit_fallback_sources,
            )
            if not e_ok and e_reason:
                reasons.append(f"embedding:{e_reason}")
        else:
            emb_route = policy.provider_routes.get("embedding", catalog.FIXED_EMBEDDING_DEFAULT_ROUTE)
            emb_fund = None

        # A saved config can name an engine this build no longer has: refuse it, never substitute another.
        engine_supported = cfg.engine in catalog.ALL_ENGINES
        if not engine_supported:
            reasons.append(f"engine_unsupported:{cfg.engine}")
        if cfg.engine not in policy.allowed_engines:
            reasons.append(f"engine_not_allowed:{cfg.engine}")
        if not budget_ok:
            reasons.append("budget_limit_reached")

        dispatch_allowed = budget_ok and not any(
            r.startswith((
                "reply:",
                "reply_model_not_allowed:",
                "reply_model_blocked:",
                "engine_not_allowed:",
                "engine_unsupported:",
            ))
            for r in reasons
        )
        mode: Literal["release_b", "configuration_required"] = (
            "configuration_required"
            if (
                not reply_ok
                or not engine_supported
                or any(r.startswith("reply_model_blocked:") for r in reasons)
                or (cfg.memory_enabled and any(r.startswith(("embedding:", "writer_model_blocked:", "writer_model_retired:", "writer_model_not_chosen")) for r in reasons))
            )
            else "release_b"
        )
        return EffectiveConfig(
            tenant_id=tenant_id,
            agent_id=agent_id,
            mode=mode,
            config_version=cfg.config_version,
            policy_version=policy.policy_version,
            engine=cfg.engine,
            memory_enabled=cfg.memory_enabled and engine_supported,
            preset_id=cfg.preset_id,
            preset_version=cfg.preset_version,
            reply_model_id=cfg.reply_model_id,
            reply_route=reply_route,
            reply_funding_source=reply_fund,
            writer_mode=cfg.writer_mode,
            writer_model_id=cfg.writer_model_id,
            specialised_writers=dict(cfg.specialised_writers) if cfg.specialised_writers else None,
            writer_routes=writer_routes,
            writer_funding_source=writer_fund,
            embedding_model_id=cfg.embedding_model_id,
            embedding_dims=cfg.embedding_dims,
            embedding_route=emb_route,
            embedding_funding_source=emb_fund,
            extraction_timing=asdict(cfg.extraction_timing),
            language=cfg.language,
            small_talk_enabled=cfg.small_talk_enabled and policy.allow_small_talk,
            small_talk_model_id=cfg.small_talk_model_id if (cfg.small_talk_enabled and policy.allow_small_talk) else None,
            reply_fallback_chain=cfg.reply_fallback_chain if policy.allow_fallbacks else (),
            writer_fallback_chain=cfg.writer_fallback_chain if policy.allow_fallbacks else (),
            retention_memory_days=cfg.retention_memory_days,
            retention_chat_days=cfg.retention_chat_days,
            sharing_enabled=cfg.sharing_enabled and policy.allow_sharing,
            budget_eligible=budget_ok,
            dispatch_allowed=dispatch_allowed,
            unavailable_reasons=tuple(reasons),
            weekly_tidy_enabled=cfg.weekly_tidy_enabled,
            memory_extraction=cfg.memory_extraction.to_dict(),
            memory_categories=cfg.memory_categories.to_dict(),
            retrieval_config=cfg.retrieval_config.to_dict(),
            memory_decay=cfg.memory_decay.to_dict(),
            memory_expiration_date=cfg.memory_expiration_date,
        )


def _policy_from_dict(data: dict) -> ClientPolicy:
    return ClientPolicy(
        tenant_id=data["tenant_id"],
        policy_version=int(data.get("policy_version", 1)),
        allowed_reply_models=tuple(data.get("allowed_reply_models", ())),
        allowed_writer_models=tuple(data.get("allowed_writer_models", ())),
        allowed_engines=tuple(data.get("allowed_engines", ("mem0_oss",))),
        allowed_presets=tuple(data.get("allowed_presets", ("balanced",))),
        allow_advanced_timing=bool(data.get("allow_advanced_timing", False)),
        allow_specialised_writers=bool(data.get("allow_specialised_writers", False)),
        allow_small_talk=bool(data.get("allow_small_talk", False)),
        allow_fallbacks=bool(data.get("allow_fallbacks", False)),
        allow_sharing=bool(data.get("allow_sharing", False)),
        allow_retention_edit=bool(data.get("allow_retention_edit", False)),
        allow_unverified_models=bool(data.get("allow_unverified_models", False)),
        release_b_rollout_enabled=bool(data.get("release_b_rollout_enabled", False)),
        settings_enabled=data.get("settings_enabled") is True,
        runtime_enabled=data.get("runtime_enabled") if isinstance(data.get("runtime_enabled"), bool) else None,
        provider_routes=dict(data.get("provider_routes") or {"google": "google_byok", "anthropic": "anthropic_byok", "embedding": catalog.FIXED_EMBEDDING_DEFAULT_ROUTE}),
        default_funding_source=data.get("default_funding_source", "anril_managed"),
        credit_fallback_enabled=bool(data.get("credit_fallback_enabled", False)),
        credit_fallback_sources=tuple(data.get("credit_fallback_sources", ())),
        daily_limit_usd_pico=data.get("daily_limit_usd_pico"),
        monthly_limit_usd_pico=data.get("monthly_limit_usd_pico"),
        emergency_allowance_usd_pico=int(data.get("emergency_allowance_usd_pico", 0)),
        budget_timezone=data.get("budget_timezone", "UTC"),
        alert_thresholds_pct=tuple(data.get("alert_thresholds_pct", (80, 95, 100))),
        alert_channels=tuple(data.get("alert_channels", ())),
        max_retention_memory_days=data.get("max_retention_memory_days"),
        max_retention_chat_days=data.get("max_retention_chat_days"),
        updated_by=data.get("updated_by", ""),
        updated_at=data.get("updated_at", _now_iso()),
    )


def _agent_from_dict(data: dict) -> AgentConfig:
    timing_raw = data.get("extraction_timing") or {"mode": "per_exchange"}
    timing = ExtractionTiming(**timing_raw) if isinstance(timing_raw, dict) else timing_raw
    raw_tidy = data.get("weekly_tidy_enabled", True)
    if not isinstance(raw_tidy, bool):
        raise ConfigError("weekly_tidy_enabled must be a boolean")
    extraction = _extraction_from_dict(data.get("memory_extraction"))
    categories_cfg = _categories_from_dict(data.get("memory_categories"))
    retrieval_cfg = _retrieval_from_dict(data.get("retrieval_config"))
    decay_cfg = _decay_from_dict(data.get("memory_decay"))
    return AgentConfig(
        tenant_id=data["tenant_id"],
        agent_id=data["agent_id"],
        config_version=int(data.get("config_version", 1)),
        preset_id=data.get("preset_id", "balanced"),
        preset_version=data.get("preset_version", catalog.PRESET_VERSION),
        memory_enabled=bool(data.get("memory_enabled", True)),
        engine=data.get("engine", "mem0_oss"),
        reply_model_id=data["reply_model_id"],
        writer_mode=data.get("writer_mode", "single"),
        writer_model_id=data.get("writer_model_id"),
        specialised_writers=dict(data["specialised_writers"]) if data.get("specialised_writers") else None,
        embedding_model_id=data.get("embedding_model_id", catalog.FIXED_EMBEDDING_MODEL),
        embedding_dims=int(data.get("embedding_dims", catalog.FIXED_EMBEDDING_DIMS)),
        extraction_timing=timing,
        language=data.get("language", "ta-en"),
        small_talk_enabled=bool(data.get("small_talk_enabled", False)),
        small_talk_model_id=data.get("small_talk_model_id"),
        reply_fallback_chain=tuple(data.get("reply_fallback_chain", ())),
        writer_fallback_chain=tuple(data.get("writer_fallback_chain", ())),
        retention_memory_days=data.get("retention_memory_days"),
        retention_chat_days=data.get("retention_chat_days"),
        memory_expiration_date=data.get("memory_expiration_date"),
        sharing_enabled=bool(data.get("sharing_enabled", False)),
        weekly_tidy_enabled=raw_tidy,
        memory_extraction=extraction,
        memory_categories=categories_cfg,
        retrieval_config=retrieval_cfg,
        memory_decay=decay_cfg,
        updated_by=data.get("updated_by", ""),
        updated_at=data.get("updated_at", _now_iso()),
    )
