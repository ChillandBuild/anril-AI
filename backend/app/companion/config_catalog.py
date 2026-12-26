"""Server-owned model catalogue, preset definitions, and engine inventory for Anril Agents (Release B).

Single source of truth for the API, Operator Console, Customer Agent Settings, workers, and Memory Lab.

Important:
- Rows represent intended catalogue roles, NOT guaranteed live provider availability.
- Exact model IDs, pricing, structured output, tool calling, and account entitlements must be verified
  independently before activation. Never infer a model ID from its display name.
- Never silently substitute a missing version, never select Luna Flex, and never enable an unverified
  endpoint automatically.
- Commercial billing / markups belong to Release C and are intentionally excluded here.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

PresetId = Literal[
    "economy",
    "balanced",
    "companion",
    "tamil_specialist",
    "claude",
    "premium",
    "custom",
]

EngineId = Literal["mem0_oss", "card"]
NewAgentEngineId = Literal["mem0_oss"]
RouteId = Literal["openrouter", "openrouter_standard", "google_byok", "anthropic_byok", "direct_google", "direct_anthropic"]
FundingSourceId = Literal["anril_managed", "customer_byok"]
VerificationStatus = Literal["unverified", "offline_verified", "staging_verified", "blocked"]
EvaluationStatus = Literal["not_evaluated", "partial_exam", "evaluated", "failed"]

PRESET_VERSION = "2026-12-25.v1"
CATALOG_VERSION = "2026-12-25.v1"

# Fixed embedding target for Mem0 OSS Native.
# Never mix incompatible vector indexes or silently re-embed existing data.
FIXED_EMBEDDING_MODEL = "gemini-embedding-2"
FIXED_EMBEDDING_DIMS = 768
FIXED_EMBEDDING_DEFAULT_ROUTE: RouteId = "direct_google"
FIXED_EMBEDDING_ALLOWED_ROUTES: tuple[RouteId, ...] = ("google_byok", "direct_google")

NEW_AGENT_ALLOWED_ENGINES: tuple[NewAgentEngineId, ...] = ("mem0_oss",)
LEGACY_ENGINES: tuple[EngineId, ...] = ("card",)
ALL_ENGINES: tuple[EngineId, ...] = ("mem0_oss", "card")
# Engines this build no longer has. Old records naming them can still be read; nothing may select or run them.
RETIRED_ENGINES: frozenset[str] = frozenset({"ninai", "card_v2"})

# Explicitly rejected legacy engine token so it is never treated as native Mem0 OSS.
REJECTED_ENGINE_TOKENS: frozenset[str] = frozenset({"mem0"})


@dataclass(frozen=True)
class ModelEntry:
    """One model entry in the single server-owned catalogue."""

    key: str                          # Stable internal catalogue key
    model_id: str                     # Provider-facing model identifier (verified separately)
    display_name: str                 # Label shown in Operator Console & authorised Customer UI
    provider: Literal["deepseek", "openai", "google", "anthropic", "meta", "qwen", "thinkingmachines"]
    can_reply: bool
    can_write: bool
    default_route: RouteId
    allowed_routes: tuple[RouteId, ...]
    service_tier: str | None = None   # Explicit tier, e.g. "standard" for GPT-6 Luna (never "flex")
    supports_tools: bool | None = None
    supports_structured_output: bool | None = None
    supports_streaming: bool | None = None
    route_verified: bool = False
    verification_status: VerificationStatus = "unverified"
    evaluation_status: EvaluationStatus = "not_evaluated"
    lifecycle_status: Literal["active", "preview", "deprecated", "disabled"] = "active"
    notes: str = ""
    # Pricing fields are internal reference metadata only (NOT commercial customer billing — Release C).
    ref_input_usd_per_1m: float | None = None
    ref_output_usd_per_1m: float | None = None
    ref_price_verified: bool = False
    # Announced price changes: (first calendar day "YYYY-MM-DD", input, output), USD per 1M. See price_at().
    ref_price_changes: tuple[tuple[str, float, float], ...] = ()


# 14 reply options and 9 writer options (Prem, 25 Dec 2026). None of them is pre-chosen.
MODEL_CATALOG: tuple[ModelEntry, ...] = (
    ModelEntry(
        key="deepseek-v4.1-flash-1214",
        model_id="deepseek/deepseek-v4.1-flash-1214",
        display_name="DeepSeek V4.1 Flash 1214",
        provider="deepseek",
        can_reply=True,
        can_write=True,
        default_route="openrouter",
        allowed_routes=("openrouter",),
        verification_status="offline_verified",
        evaluation_status="partial_exam",
        notes="Long exam run 3 (6 convs): 17/22 fully passed with Luna Standard writer.",
        # OpenRouter DeepSeek provider ceiling, USD / million, checked 2026-12-23.
        ref_input_usd_per_1m=0.15,
        ref_output_usd_per_1m=0.60,
        ref_price_verified=True,
    ),
    ModelEntry(
        key="gpt-6-luna-standard",
        model_id="openai/gpt-6-luna",
        display_name="GPT-6 Luna Standard",
        provider="openai",
        can_reply=True,
        can_write=True,
        default_route="openrouter_standard",
        allowed_routes=("openrouter_standard",),
        service_tier="default",
        verification_status="offline_verified",
        evaluation_status="partial_exam",
        notes="OpenRouter standard service (service_tier='default') — never Luna Flex.",
        # OpenRouter OpenAI Standard, checked 2026-12-23. Flex is a different tier.
        ref_input_usd_per_1m=0.10,
        ref_output_usd_per_1m=0.50,
        ref_price_verified=True,
    ),
    ModelEntry(
        key="gemini-3.1-flash-lite",
        model_id="google/gemini-3.1-flash-lite",
        display_name="Gemini 3.1 Flash Lite",
        provider="google",
        can_reply=True,
        can_write=False,
        default_route="google_byok",
        allowed_routes=("google_byok", "direct_google"),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        notes="Reply only. Default Google BYOK via OpenRouter; direct Google is admin-selectable.",
        # Gemini API paid tier, Standard, USD / million, thinking billed as output (text input; audio input
        # is $0.50, never sent here): Google's pricing page (aistudio.google.com/docs/pricing), checked 2026-12-24. Cached input is booked at the full input rate.
        ref_input_usd_per_1m=0.25,
        ref_output_usd_per_1m=1.50,
        ref_price_verified=True,
    ),
    ModelEntry(
        key="gemini-3.5-flash-lite",
        model_id="google/gemini-3.5-flash-lite",
        display_name="Gemini 3.5 Flash Lite",
        provider="google",
        can_reply=True,
        can_write=True,
        default_route="google_byok",
        allowed_routes=("google_byok", "direct_google"),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        notes="Default Google BYOK via OpenRouter; direct Google is admin-selectable.",
        # Gemini API paid tier, Standard, USD / million, thinking billed as output: Google's pricing page
        # (aistudio.google.com/docs/pricing), checked 2026-12-24. Cached input is booked at the full input rate.
        ref_input_usd_per_1m=0.30,
        ref_output_usd_per_1m=2.50,
        ref_price_verified=True,
    ),
    ModelEntry(
        key="gemini-3.6-flash",
        model_id="google/gemini-3.6-flash",
        display_name="Gemini 3.6 Flash",
        provider="google",
        can_reply=True,
        can_write=False,
        default_route="google_byok",
        allowed_routes=("google_byok", "direct_google"),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        notes="Default Google BYOK via OpenRouter; direct Google is admin-selectable.",
        # Gemini API paid tier, Standard, USD / million, thinking billed as output: Google's pricing page
        # (aistudio.google.com/docs/pricing), checked 2026-12-24. Cached input is booked at the full input rate.
        ref_input_usd_per_1m=0.75,
        ref_output_usd_per_1m=3.75,
        ref_price_verified=True,
        ref_price_changes=(("2027-01-01", 1.50, 7.50),),
    ),
    ModelEntry(
        key="gemini-3.8-flash",
        model_id="google/gemini-3.8-flash",
        display_name="Gemini 3.8 Flash",
        provider="google",
        can_reply=True,
        can_write=False,
        default_route="google_byok",
        allowed_routes=("google_byok", "direct_google"),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        notes="Default Google BYOK via OpenRouter; direct Google is admin-selectable.",
        # Gemini API paid tier, Standard, USD / million, thinking billed as output: Google's pricing page
        # (aistudio.google.com/docs/pricing), checked 2026-12-24. Cached input is booked at the full input rate.
        ref_input_usd_per_1m=0.75,
        ref_output_usd_per_1m=3.75,
        ref_price_verified=True,
        ref_price_changes=(("2027-01-01", 1.50, 7.50),),
    ),
    ModelEntry(
        key="claude-haiku-5.5",
        model_id="anthropic/claude-haiku-5.5",
        display_name="Claude Haiku 5.5",
        provider="anthropic",
        can_reply=True,
        can_write=True,
        default_route="anthropic_byok",
        allowed_routes=("anthropic_byok", "direct_anthropic"),
        verification_status="offline_verified",
        evaluation_status="partial_exam",
        notes="Default Anthropic BYOK via OpenRouter; direct Anthropic is admin-selectable.",
        ref_input_usd_per_1m=0.10,
        ref_output_usd_per_1m=0.50,
    ),
    ModelEntry(
        key="claude-sonnet-5.5",
        model_id="anthropic/claude-sonnet-5.5",
        display_name="Claude Sonnet 5.5",
        provider="anthropic",
        can_reply=True,
        can_write=False,
        default_route="anthropic_byok",
        allowed_routes=("anthropic_byok", "direct_anthropic"),
        verification_status="offline_verified",
        evaluation_status="partial_exam",
        notes="Default Anthropic BYOK via OpenRouter; direct Anthropic is admin-selectable.",
        ref_input_usd_per_1m=2.00,
        ref_output_usd_per_1m=10.00,
    ),
    ModelEntry(
        key="claude-sonnet-5.6",
        model_id="anthropic/claude-sonnet-5.6",
        display_name="Claude Sonnet 5.6",
        provider="anthropic",
        can_reply=True,
        can_write=False,
        default_route="anthropic_byok",
        allowed_routes=("anthropic_byok", "direct_anthropic"),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        notes="Default Anthropic BYOK via OpenRouter; direct Anthropic is admin-selectable.",
        ref_input_usd_per_1m=2.00,
        ref_output_usd_per_1m=10.00,
    ),
    ModelEntry(
        key="meta-muse-ember-1.1",
        model_id="meta/muse-ember-1.1",
        display_name="Meta Muse Ember 1.1",
        provider="meta",
        can_reply=True,
        can_write=True,
        default_route="openrouter",
        allowed_routes=("openrouter",),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        ref_input_usd_per_1m=0.07,
        ref_output_usd_per_1m=0.35,
    ),
    ModelEntry(
        key="meta-muse-glimmer-1.5",
        model_id="meta/muse-glimmer-1.5",
        display_name="Meta Muse Glimmer 1.5",
        provider="meta",
        can_reply=True,
        can_write=True,
        default_route="openrouter",
        allowed_routes=("openrouter",),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        ref_input_usd_per_1m=0.30,
        ref_output_usd_per_1m=1.20,
    ),
    ModelEntry(
        key="qwen3.8-27b",
        model_id="qwen/qwen3.8-27b",
        display_name="Qwen 3.8 27B",
        provider="qwen",
        can_reply=True,
        can_write=True,
        default_route="openrouter",
        allowed_routes=("openrouter",),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        notes="Verify exact OpenRouter model ID and route before activation.",
        ref_input_usd_per_1m=0.06,
        ref_output_usd_per_1m=1.96,
    ),
    ModelEntry(
        key="inkling-2-small",
        model_id="thinkingmachines/inkling-2-small",
        display_name="Inkling 2 Small",
        provider="thinkingmachines",
        can_reply=True,
        can_write=True,
        default_route="openrouter",
        allowed_routes=("openrouter",),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        ref_input_usd_per_1m=0.15,
        ref_output_usd_per_1m=0.50,
    ),
    ModelEntry(
        key="inkling-2-mini",
        model_id="thinkingmachines/inkling-2-mini",
        display_name="Inkling 2 Mini",
        provider="thinkingmachines",
        can_reply=True,
        can_write=True,
        default_route="openrouter",
        allowed_routes=("openrouter",),
        verification_status="unverified",
        evaluation_status="not_evaluated",
        ref_input_usd_per_1m=0.02475,
        ref_output_usd_per_1m=0.099,
    ),
)

_MODELS_BY_ID: dict[str, ModelEntry] = {m.model_id: m for m in MODEL_CATALOG}
_MODELS_BY_KEY: dict[str, ModelEntry] = {m.key: m for m in MODEL_CATALOG}

# Invariant guards: 14 reply options, 9 writer options.
assert sum(1 for m in MODEL_CATALOG if m.can_reply) == 14, "Catalogue must have exactly 14 reply models"
assert sum(1 for m in MODEL_CATALOG if m.can_write) == 9, "Catalogue must have exactly 9 writer models"
assert len(_MODELS_BY_ID) == len(MODEL_CATALOG), "Duplicate model_id in catalogue"
assert len(_MODELS_BY_KEY) == len(MODEL_CATALOG), "Duplicate key in catalogue"


@dataclass(frozen=True)
class PresetEntry:
    """One versioned preset. Presets resolve to concrete values when saved on an agent."""

    id: PresetId
    label: str
    version: str
    writer_model_id: str | None       # None for experimental / custom (user picks permitted model)
    reply_model_id: str | None        # None for experimental / custom (user picks permitted model)
    engine: NewAgentEngineId | None   # None for custom (user picks permitted engine)
    target_language: str | None = None
    target_style: str = ""
    description: str = ""
    constraints: tuple[str, ...] = field(default_factory=tuple)


PRESET_CATALOG: tuple[PresetEntry, ...] = (
    PresetEntry(
        id="economy",
        label="Economy",
        version=PRESET_VERSION,
        writer_model_id="deepseek/deepseek-v4.1-flash-1214",
        reply_model_id="deepseek/deepseek-v4.1-flash-1214",
        engine="mem0_oss",
        description="Lowest-cost preset using DeepSeek 1214 for both memory writing and replies on Mem0 Native.",
    ),
    PresetEntry(
        id="balanced",
        label="Balanced",
        version=PRESET_VERSION,
        writer_model_id="openai/gpt-6-luna",
        reply_model_id="deepseek/deepseek-v4.1-flash-1214",
        engine="mem0_oss",
        description="GPT-6 Luna Standard writer with DeepSeek 1214 replies on Mem0 Native.",
    ),
    PresetEntry(
        id="companion",
        label="Companion",
        version=PRESET_VERSION,
        writer_model_id="openai/gpt-6-luna",
        reply_model_id="google/gemini-3.8-flash",
        engine="mem0_oss",
        target_language="ta-en",
        target_style="Natural conversational Tanglish",
        description="Warm conversational Tanglish replies on Gemini 3.8 Flash with GPT-6 Luna Standard memory writer.",
    ),
    PresetEntry(
        id="tamil_specialist",
        label="Tamil Specialist",
        version=PRESET_VERSION,
        writer_model_id="openai/gpt-6-luna",
        reply_model_id="google/gemini-3.8-flash",
        engine="mem0_oss",
        target_language="ta",
        target_style="Proper Tamil script",
        description="Proper Tamil replies on Gemini 3.8 Flash with GPT-6 Luna Standard memory writer.",
    ),
    PresetEntry(
        id="claude",
        label="Claude",
        version=PRESET_VERSION,
        writer_model_id="anthropic/claude-haiku-5.5",
        reply_model_id="anthropic/claude-sonnet-5.5",
        engine="mem0_oss",
        description="Claude Haiku 5.5 writer with Claude Sonnet 5.5 replies on Mem0 Native.",
    ),
    PresetEntry(
        id="premium",
        label="Premium",
        version=PRESET_VERSION,
        writer_model_id="openai/gpt-6-luna",
        reply_model_id="anthropic/claude-sonnet-5.6",
        engine="mem0_oss",
        description="GPT-6 Luna Standard writer with Claude Sonnet 5.6 replies on Mem0 Native.",
    ),
)

# Not a suggestion (it names no models), so it is not in PRESET_CATALOG.
CUSTOM_PRESET = PresetEntry(
    id="custom",
    label="Custom",
    version=PRESET_VERSION,
    writer_model_id=None,
    reply_model_id=None,
    engine=None,
    description="Permitted user choice of writer, reply model, and engine.",
)

_PRESETS_BY_ID: dict[str, PresetEntry] = {p.id: p for p in (*PRESET_CATALOG, CUSTOM_PRESET)}

# What the screen labels "Suggested" for a language. The server never applies it.
SUGGESTED_PRESETS_BY_LANGUAGE: dict[str, PresetId] = {
    "ta-en": "companion", "ta": "tamil_specialist", "en": "balanced",
}

# Models that could write until 25 Dec 2026. Stored policies and agents still name them.
RETIRED_WRITERS: frozenset[str] = frozenset({
    "anthropic/claude-sonnet-5.5", "anthropic/claude-sonnet-5.6",
    "google/gemini-3.6-flash", "google/gemini-3.8-flash",
})


@dataclass(frozen=True)
class EmbeddingTarget:
    model_id: str = FIXED_EMBEDDING_MODEL
    dimensions: int = FIXED_EMBEDDING_DIMS
    default_route: RouteId = FIXED_EMBEDDING_DEFAULT_ROUTE
    allowed_routes: tuple[RouteId, ...] = FIXED_EMBEDDING_ALLOWED_ROUTES
    verified: bool = False
    notes: str = (
        "Fixed embedding target for Mem0 Native. "
        "Use the Gemini API directly by default. Require a configured "
        "direct_google route or block activation. Never mix incompatible vectors or silently re-embed."
    )


EMBEDDING_TARGET = EmbeddingTarget()
# Gemini API gemini-embedding-2 standard text rate, checked 2026-12-23.
EMBEDDING_TEXT_USD_PER_1M = 0.20
EMBED_PRICE_ENV = "ANRIL_RELEASE_B_EMBED_USD_PER_1M"


def embedding_usd_per_1m():
    """The one embedding price used both to reserve and to settle a call (Decimal), or None.

    It is the operator's configured price (ANRIL_RELEASE_B_EMBED_USD_PER_1M), never below the checked
    Gemini rate above. Reserving at one price and booking at another would under-book whenever the
    configured price is the higher one. None (unset, unreadable or too low) = embeddings are refused
    before dispatch and held as missing cost after it, never booked as free."""
    import os
    from decimal import Decimal, InvalidOperation
    raw = os.getenv(EMBED_PRICE_ENV, "").strip()
    try:
        per_1m = Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    if not per_1m.is_finite() or per_1m < Decimal(str(EMBEDDING_TEXT_USD_PER_1M)):
        return None
    return per_1m


_PRICE_DAY_EARLY = __import__("datetime").timedelta(hours=14)   # the first time zone (UTC+14) to reach a day


def price_at(entry: ModelEntry, at=None) -> tuple[float, float] | None:
    """(input, output) USD per 1M for a call made at `at` (aware datetime; default now), or None if unpriced.

    A change dated D counts from D 00:00 in UTC+14, the first place on Earth where D begins (31 Dec 10:00 UTC
    for 1 Jan): the provider's billing day is not published, so a changeover day is never booked at the
    old, lower price."""
    from datetime import datetime, timezone
    if not entry.ref_price_verified or entry.ref_input_usd_per_1m is None or entry.ref_output_usd_per_1m is None:
        return None
    at = at or datetime.now(timezone.utc)
    rate = (entry.ref_input_usd_per_1m, entry.ref_output_usd_per_1m)
    for day, i, o in sorted(entry.ref_price_changes):
        starts = datetime.fromisoformat(day).replace(tzinfo=timezone.utc) - _PRICE_DAY_EARLY
        if at >= starts:
            rate = (i, o)
    return rate


def price_bound(entry: ModelEntry) -> tuple[float, float] | None:
    """The highest (input, output) USD per 1M this model has now or after any announced change: what a
    reservation holds, so a call reserved before a price rise and billed after it is still covered."""
    if price_at(entry) is None:
        return None
    rates = [(entry.ref_input_usd_per_1m, entry.ref_output_usd_per_1m)] + [(i, o) for _, i, o in entry.ref_price_changes]
    return max(r[0] for r in rates), max(r[1] for r in rates)


def get_model(model_id: str) -> ModelEntry:
    """Lookup a model by exact model_id. Never infers or substitutes."""
    if model_id in _MODELS_BY_ID:
        return _MODELS_BY_ID[model_id]
    raise ValueError(f"Unknown model id: {model_id!r}")


def find_model(model_id: str | None) -> ModelEntry | None:
    if not model_id:
        return None
    return _MODELS_BY_ID.get(model_id)


def get_model_by_key(key: str) -> ModelEntry:
    if key in _MODELS_BY_KEY:
        return _MODELS_BY_KEY[key]
    raise ValueError(f"Unknown model key: {key!r}")


def get_preset(preset_id: str) -> PresetEntry:
    if preset_id in _PRESETS_BY_ID:
        return _PRESETS_BY_ID[preset_id]
    raise ValueError(f"Unknown preset id: {preset_id!r}")


def reply_models() -> tuple[ModelEntry, ...]:
    return tuple(m for m in MODEL_CATALOG if m.can_reply)


def writer_models() -> tuple[ModelEntry, ...]:
    return tuple(m for m in MODEL_CATALOG if m.can_write)


def validate_engine_token(engine: str, *, allow_legacy: bool = False) -> str:
    """Reject the legacy 'mem0' string and retired engines everywhere; distinguish card and mem0_oss."""
    if engine in REJECTED_ENGINE_TOKENS:
        raise ValueError("Legacy engine token 'mem0' is rejected; use 'mem0_oss' for Mem0 Native.")
    if engine in RETIRED_ENGINES:
        raise ValueError(f"Unsupported engine {engine!r}: it has been removed from this build.")
    allowed = ALL_ENGINES if allow_legacy else NEW_AGENT_ALLOWED_ENGINES
    if engine not in allowed:
        raise ValueError(f"Unsupported engine {engine!r}; allowed: {', '.join(allowed)}")
    return engine


def classify_preset(
    *,
    preset_id: str | None,
    engine: str | None,
    writer_model_id: str | None,
    reply_model_id: str | None,
) -> PresetId:
    """Ensure changing a preset-controlled model or engine automatically switches label to 'custom'."""
    if not preset_id or preset_id not in _PRESETS_BY_ID:
        return "custom"
    preset = _PRESETS_BY_ID[preset_id]
    if preset.id == "custom":
        return "custom"
    if (
        engine == preset.engine
        and writer_model_id == preset.writer_model_id
        and reply_model_id == preset.reply_model_id
    ):
        return preset.id
    return "custom"


def export_catalog() -> dict:
    """JSON-serializable catalogue payload for Operator Console, Agent Settings, and Memory Lab."""
    return {
        "catalog_version": CATALOG_VERSION,
        "preset_version": PRESET_VERSION,
        "engines": [
            {"id": "mem0_oss", "label": "Mem0 Native", "new_agent_allowed": True},
            {"id": "card", "label": "Card V1 (legacy / rollback)", "new_agent_allowed": False},
        ],
        "embedding": asdict(EMBEDDING_TARGET),
        "models": [asdict(m) for m in MODEL_CATALOG],
        "presets": [asdict(p) for p in (*PRESET_CATALOG, CUSTOM_PRESET)],
        "suggested_presets": dict(SUGGESTED_PRESETS_BY_LANGUAGE),
    }
