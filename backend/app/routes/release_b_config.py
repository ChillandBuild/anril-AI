"""Additive FastAPI routers for Anril Agents Release B configuration, operator AI policy, and migration preview.

Mounted cleanly without changing any legacy agent behaviour:
- Customer routes: `/api/v1/companions/config/catalog` and `/api/v1/companions/{agent_id}/config*`
  (mounted BEFORE `companions.router` so `/config/catalog` is never captured by `/{companion_id}`).
- Operator routes (system_admin ONLY): `/api/v1/operator/ai-policy/catalog` and
  `/api/v1/operator/clients/{tenant_id}/ai-policy*`.

Security invariants:
- No plaintext API keys are ever accepted, returned, logged, or stored in config/audit payloads.
- Cross-tenant reads/writes are rejected (403/404).
- Optimistic concurrency conflicts return HTTP 409 with current_version guidance.
- Engine switching on a Release B-configured agent returns HTTP 409 requiring verified migration.
- Commercial billing / Release C routes are intentionally excluded.
"""

from __future__ import annotations

import logging
from decimal import Decimal
import os
from pathlib import Path
import threading
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, field_validator, model_validator

from app.companion import config_catalog as catalog
from app.companion import store as companion_store
from app.companion.agent_config import (
    MAX_EXAMPLE_CLAUSE_CHARS,
    MAX_EXAMPLE_INPUT_CHARS,
    MAX_EXTRACTION_EXAMPLES,
    MAX_EXTRACTION_INSTRUCTION_CHARS,
    MAX_EXTRACTION_LANGUAGE_CHARS,
    MAX_EXTRACTION_LANGUAGES,
    MAX_EXTRACTION_RULE_CHARS,
    MAX_EXTRACTION_RULES,
    MAX_MANUAL_EXTRACTION_CHARS,
    _LANGUAGE_TOKEN_RE,
    Actor,
    AgentConfigStore,
    ClientPolicy,
    ConfigError,
    ConflictError,
    CredentialRef,
    MigrationRequiredError,
    PermissionDeniedError,
    _assert_no_secrets,
    _extraction_from_dict,
    _has_active_credential,
    _route_for_model,
    build_effective_extraction_instructions,
)
from app.companion.migration.planner import MigrationPlanRequest
from app.companion.migration.service import MigrationNotFoundError, MigrationService
from app.dependencies.system_admin import get_system_admin
from app.dependencies.tenant import require_permission

logger = logging.getLogger(__name__)

require_companions_manage = require_permission("companions.manage")

companion_config_router = APIRouter()
companion_config_access_router = APIRouter()
operator_ai_policy_router = APIRouter(dependencies=[Depends(get_system_admin)])

# Shared durable stores (defaults to in-memory ONLY outside production unless DB paths are set).
_store_instance: AgentConfigStore | None = None
_store_lock = threading.Lock()
_migration_service_instance: MigrationService | None = None
_migration_lock = threading.Lock()


def _is_production() -> bool:
    env = (os.getenv("ENVIRONMENT") or os.getenv("ANRIL_ENV") or "").strip().lower()
    return env in ("prod", "production") or bool(os.getenv("RENDER"))   # Render sets RENDER itself


def config_store_if_any() -> AgentConfigStore | None:
    """The settings store when there can be Release B settings at all; None when Release B was never set up
    here (production without ANRIL_RELEASE_B_CONFIG_DB). Never raises: delete and forget paths call it."""
    try:
        return get_config_store()
    except HTTPException:
        return None
    except Exception as exc:
        # Configured but unreadable: we can't tell which data is Release B's, so refuse rather than skip it.
        raise HTTPException(status_code=503, detail="Memory settings can't be read right now, so this "
                                                    "can't be deleted safely. Try again later.") from exc


def get_config_store() -> AgentConfigStore:
    global _store_instance
    if _store_instance is not None:
        return _store_instance
    with _store_lock:
        if _store_instance is None:
            from app.companion import release_b_bootstrap as rb
            if _is_production() and not rb.storage_expected():
                raise HTTPException(
                    status_code=503,
                    detail="The new memory system is not set up here (enable the runtime or set "
                           "ANRIL_RELEASE_B_STORAGE=postgres)",
                )
            # Postgres in production (check_ready raises, in plain words, when its schema or role is wrong, so
            # Release B agents answer "unavailable" rather than reading an empty store); a local file only for
            # development and offline tests.
            target = rb.ready_storage_target() if (_is_production() or rb.storage_expected()) else None
            db_path = os.getenv("ANRIL_RELEASE_B_CONFIG_DB", "").strip()
            _store_instance = AgentConfigStore(target if target is not None else (db_path or ":memory:"))
        return _store_instance


def set_config_store_for_tests(store: AgentConfigStore | None) -> None:
    global _store_instance
    with _store_lock:
        _store_instance = store


def get_migration_service() -> MigrationService:
    global _migration_service_instance
    if _migration_service_instance is not None:
        return _migration_service_instance
    with _migration_lock:
        if _migration_service_instance is None:
            from app.companion import release_b_bootstrap as rb
            if _is_production() and not rb.storage_expected():
                raise HTTPException(
                    status_code=503,
                    detail="The new memory system is not set up here (enable the runtime or set "
                           "ANRIL_RELEASE_B_STORAGE=postgres)",
                )
            target = rb.ready_storage_target() if (_is_production() or rb.storage_expected()) else None
            db_path = os.getenv("ANRIL_RELEASE_B_MIGRATION_DB", "").strip()
            _migration_service_instance = MigrationService(target if target is not None else (db_path or ":memory:"))
        return _migration_service_instance


def install_migration_service(service: MigrationService | None) -> None:
    """Start-up wiring (release_b_bootstrap): the migration routes use the running Release B journal."""
    set_migration_service_for_tests(service)


def install_config_store(store: AgentConfigStore | None) -> None:
    """Start-up wiring (release_b_bootstrap): the settings routes edit the store the runtime reads."""
    set_config_store_for_tests(store)


def set_migration_service_for_tests(service: MigrationService | None) -> None:
    global _migration_service_instance
    with _migration_lock:
        _migration_service_instance = service


def _settings_enabled(tenant_id: str) -> bool:
    try:
        policy = get_config_store().get_policy_internal(tenant_id)
    except HTTPException:
        return False
    except Exception as exc:
        logger.warning("AI & Memory settings access check failed: %s", type(exc).__name__)
        return False
    return policy is not None and policy.settings_enabled


def require_ai_memory_settings(ctx: dict = Depends(require_companions_manage)) -> None:
    if not _settings_enabled(ctx["tenant_id"]):
        raise HTTPException(status_code=404, detail="Not Found")


@companion_config_access_router.get("/config/access")
def get_settings_access(ctx: dict = Depends(require_companions_manage)) -> dict[str, bool]:
    return {"settings_enabled": _settings_enabled(ctx["tenant_id"])}


def _tenant_actor(ctx: dict) -> Actor:
    role_raw = str(ctx.get("role") or "tenant_member")
    role: Literal["system_admin", "tenant_owner", "tenant_member"] = (
        "system_admin"
        if role_raw == "system_admin"
        else ("tenant_owner" if role_raw in ("owner", "admin", "tenant_owner") else "tenant_member")
    )
    return Actor(user_id=str(ctx.get("user_id") or "unknown"), role=role, tenant_id=ctx.get("tenant_id"))


def _admin_actor(admin: dict) -> Actor:
    return Actor(user_id=str(admin.get("user_id") or "admin"), role="system_admin", tenant_id=None)


def _handle_store_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionDeniedError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, MigrationRequiredError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, (ConfigError, ValueError)):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail="Configuration operation failed")


def _configured_route_for_catalog_model(model: dict, policy: ClientPolicy) -> catalog.RouteId:
    """Resolve the tenant's active route for a catalog model using agent_config's exact rule."""
    model_id = model["model_id"]
    if catalog.find_model(model_id) is not None:
        return _route_for_model(model_id, policy)
    provider = model.get("provider")
    if provider in ("google", "anthropic"):
        return policy.provider_routes.get(provider, model["default_route"])
    return model["default_route"]


def _filter_catalog_for_policy(
    policy: ClientPolicy | None,
    creds: list[CredentialRef] | None = None,
) -> dict:
    """Customer view exposes only authorised choices; unconfigured policy returns safe empty allowlists."""
    full = catalog.export_catalog()
    if policy is None:
        return {
            **full,
            "models": [],
            "presets": [p for p in full["presets"] if p["id"] == "balanced"],
            "engines": [e for e in full["engines"] if not e["new_agent_allowed"]],
            "policy_configured": False,
            "release_b_rollout_enabled": False,
            "allowed_reply_models": [],
            "allowed_writer_models": [],
            "provider_credentials": {},
            "route_credentials": {},
            "provider_routes": {},
        }
    allowed_r = set(policy.allowed_reply_models)
    allowed_w = set(policy.allowed_writer_models)
    allowed_e = set(policy.allowed_engines)
    allowed_p = set(policy.allowed_presets)
    active_creds = creds or []

    filtered_models: list[dict] = []
    provider_credentials: dict[str, bool] = {}
    route_credentials: dict[str, bool] = {}
    provider_routes: dict[str, str] = {}

    for m in full["models"]:
        if (m["model_id"] not in allowed_r and m["model_id"] not in allowed_w) or m["verification_status"] == "blocked":
            continue
        route_id = _configured_route_for_catalog_model(m, policy)
        if route_id not in route_credentials:
            cred_ok, _funding, _reason = _has_active_credential(
                active_creds,
                route_id=route_id,
                funding_source=policy.default_funding_source,
                fallback_enabled=policy.credit_fallback_enabled,
                fallback_sources=policy.credit_fallback_sources,
            )
            route_credentials[route_id] = bool(cred_ok)
        avail = route_credentials[route_id]
        filtered_models.append({**m, "credential_available": avail})
        provider = m["provider"]
        provider_credentials[provider] = provider_credentials.get(provider, False) or avail
        if provider in policy.provider_routes:
            provider_routes[provider] = policy.provider_routes[provider]

    allowed_reply_models = [
        m["model_id"] for m in filtered_models if m.get("can_reply") and m["model_id"] in allowed_r
    ]
    allowed_writer_models = [
        m["model_id"] for m in filtered_models if m.get("can_write") and m["model_id"] in allowed_w
    ]
    return {
        **full,
        "models": filtered_models,
        "presets": [p for p in full["presets"] if p["id"] in allowed_p or p["id"] == "custom"],
        "engines": [e for e in full["engines"] if e["id"] in allowed_e or not e["new_agent_allowed"]],
        "policy_configured": True,
        "release_b_rollout_enabled": policy.release_b_rollout_enabled,
        "allowed_reply_models": allowed_reply_models,
        "allowed_writer_models": allowed_writer_models,
        "provider_credentials": provider_credentials,
        "route_credentials": route_credentials,
        "provider_routes": provider_routes,
        "permissions": {
            "allow_advanced_timing": policy.allow_advanced_timing,
            "allow_specialised_writers": policy.allow_specialised_writers,
            "allow_small_talk": policy.allow_small_talk,
            "allow_fallbacks": policy.allow_fallbacks,
            "allow_sharing": policy.allow_sharing,
            "allow_retention_edit": policy.allow_retention_edit,
            "max_retention_memory_days": policy.max_retention_memory_days,
            "max_retention_chat_days": policy.max_retention_chat_days,
        },
    }


# ---------------------------------------------------------------------------
# Request schemas (extra="forbid" blocks sneaky secret or privilege injection)
# ---------------------------------------------------------------------------

class ExtractionTimingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["per_exchange", "batch", "hybrid_batch"] = "per_exchange"
    batch_size: int | None = Field(default=None, gt=0)
    inactivity_seconds: int | None = Field(default=None, gt=0)
    max_delay_seconds: int | None = Field(default=None, gt=0)


class ExtractionExampleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1, max_length=MAX_EXAMPLE_INPUT_CHARS)
    remember: str = Field(default="", max_length=MAX_EXAMPLE_CLAUSE_CHARS)
    ignore: str = Field(default="", max_length=MAX_EXAMPLE_CLAUSE_CHARS)

    @model_validator(mode="after")
    def _check_non_empty(self) -> "ExtractionExampleIn":
        if not self.input.strip():
            raise ValueError("Example input cannot be blank")
        if not self.remember.strip() and not self.ignore.strip():
            raise ValueError("Example must provide remember or ignore guidance")
        return self


class MemoryExtractionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["guided", "manual"] = "guided"
    customer_instructions: str = Field(default="", max_length=MAX_EXTRACTION_INSTRUCTION_CHARS)
    assistant_instructions: str = Field(default="", max_length=MAX_EXTRACTION_INSTRUCTION_CHARS)
    remember_rules: list[str] = Field(default_factory=list, max_length=MAX_EXTRACTION_RULES)
    ignore_rules: list[str] = Field(default_factory=list, max_length=MAX_EXTRACTION_RULES)
    languages: list[str] = Field(default_factory=list, max_length=MAX_EXTRACTION_LANGUAGES)
    preserve_original_language: bool = True
    detail_level: Literal["concise", "balanced", "detailed"] = "balanced"
    examples: list[ExtractionExampleIn] = Field(default_factory=list, max_length=MAX_EXTRACTION_EXAMPLES)
    manual_instructions: str = Field(default="", max_length=MAX_MANUAL_EXTRACTION_CHARS)

    @field_validator("remember_rules", "ignore_rules")
    @classmethod
    def _check_rules(cls, values: list[str]) -> list[str]:
        for item in values:
            if not item.strip():
                raise ValueError("Rule items cannot be blank")
            if len(item) > MAX_EXTRACTION_RULE_CHARS:
                raise ValueError(f"Rule item cannot exceed {MAX_EXTRACTION_RULE_CHARS} characters")
        return values

    @field_validator("languages")
    @classmethod
    def _check_languages(cls, values: list[str]) -> list[str]:
        for item in values:
            stripped = item.strip()
            if not stripped or len(item) > MAX_EXTRACTION_LANGUAGE_CHARS or not _LANGUAGE_TOKEN_RE.match(stripped):
                raise ValueError(f"Invalid language code or label: {item!r}")
        return values

    @model_validator(mode="after")
    def _check_no_secrets(self) -> "MemoryExtractionIn":
        try:
            _assert_no_secrets(self.model_dump())
        except ConfigError as exc:
            raise ValueError(str(exc)) from None
        return self


class ExtractionPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    memory_extraction: MemoryExtractionIn


class MemoryCategoriesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    auto_classify: bool = True
    custom_categories: list[str] = Field(default_factory=list, max_length=30)
    allowed_categories: list[str] = Field(default_factory=list, max_length=30)


class RetrievalConfigIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hybrid_enabled: bool = False
    hybrid_semantic_weight: float = Field(default=0.7, ge=0.0, le=1.0)
    rerank_enabled: bool = False
    cross_language_enabled: bool = False
    min_relevance: float = Field(default=0.0, ge=0.0, le=1.0)
    max_results: int = Field(default=8, ge=1, le=50)
    latest_valid_only: bool = False


class MemoryDecayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    half_life_days: float = Field(default=90.0, ge=1.0, le=3650.0)
    recency_boost: float = Field(default=0.15, ge=0.0, le=1.0)
    frequency_boost: float = Field(default=0.10, ge=0.0, le=1.0)
    permanent_categories: list[str] = Field(
        default_factory=lambda: ["personal", "family", "boundaries", "health"],
        max_length=20,
    )
    min_decay_floor: float = Field(default=0.25, ge=0.05, le=1.0)


class _AgentConfigMutableFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset_id: str | None = None
    memory_enabled: bool | None = None
    engine: Literal["mem0_oss", "card"] | None = None
    reply_model_id: str | None = None
    writer_mode: Literal["single", "specialised"] | None = None
    writer_model_id: str | None = None
    specialised_writers: dict[str, str] | None = None
    extraction_timing: ExtractionTimingIn | None = None
    language: str | None = Field(default=None, min_length=1, max_length=16)
    small_talk_enabled: bool | None = None
    small_talk_model_id: str | None = None
    reply_fallback_chain: list[str] | None = None
    writer_fallback_chain: list[str] | None = None
    retention_memory_days: int | None = Field(default=None, gt=0)
    retention_chat_days: int | None = Field(default=None, gt=0)
    memory_expiration_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    sharing_enabled: bool | None = None
    weekly_tidy_enabled: bool | None = None
    memory_extraction: MemoryExtractionIn | None = None
    memory_categories: MemoryCategoriesIn | None = None
    retrieval_config: RetrievalConfigIn | None = None
    memory_decay: MemoryDecayIn | None = None


def _refuse_sharing(requested: bool | None) -> None:
    """Sharing isn't wired into the running engines, so turning it on is refused even if an older saved
    client policy still allows it."""
    if requested:
        raise HTTPException(status_code=409, detail={
            "code": "sharing_not_available",
            "message": "Sharing memory between agents isn't available in this release yet."})


class AgentConfigCreateIn(_AgentConfigMutableFields):
    language: str | None = Field(default="ta-en", min_length=1, max_length=16)


class AgentConfigPatchIn(_AgentConfigMutableFields):
    expected_version: int = Field(ge=1)


class MigrationPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_engine: Literal["mem0_oss"]
    dry_run: Literal[True] = True


class ClientPolicyPutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    allowed_reply_models: list[str]
    allowed_writer_models: list[str]
    allowed_engines: list[Literal["mem0_oss"]]
    allowed_presets: list[str]
    allow_advanced_timing: bool = False
    allow_specialised_writers: bool = False
    allow_small_talk: bool = False
    allow_fallbacks: bool = False
    allow_sharing: bool = False
    allow_retention_edit: bool = False
    allow_unverified_models: bool = False
    release_b_rollout_enabled: bool | None = None
    settings_enabled: StrictBool | None = None
    runtime_enabled: StrictBool | None = None
    provider_routes: dict[str, str] = Field(
        default_factory=lambda: {
            "google": "google_byok",
            "anthropic": "anthropic_byok",
            "embedding": catalog.FIXED_EMBEDDING_DEFAULT_ROUTE,
        }
    )
    default_funding_source: Literal["anril_managed", "customer_byok"] | None = None
    credit_fallback_enabled: bool | None = None
    credit_fallback_sources: list[Literal["anril_managed", "customer_byok"]] | None = None
    daily_limit_usd_pico: int | None = Field(default=None, ge=0)
    monthly_limit_usd_pico: int | None = Field(default=None, ge=0)
    emergency_allowance_usd_pico: int = Field(default=0, ge=0)
    budget_timezone: str = "UTC"
    alert_thresholds_pct: list[int] = Field(default_factory=lambda: [80, 95, 100])
    alert_channels: list[str] = Field(default_factory=list)
    max_retention_memory_days: int | None = Field(default=None, gt=0)
    max_retention_chat_days: int | None = Field(default=None, gt=0)

    @field_validator("alert_thresholds_pct")
    @classmethod
    def _bounded_thresholds(cls, value: list[int]) -> list[int]:
        for t in value:
            if not 0 < t <= 100:
                raise ValueError("alert_thresholds_pct values must be between 1 and 100")
        return value


class CredentialRefCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_type: Literal["anril_managed"]
    provider: Literal["openrouter", "google", "anthropic"]
    route_id: Literal["openrouter", "openrouter_standard", "google_byok", "anthropic_byok", "direct_google", "direct_anthropic"]
    secret_ref: str = Field(min_length=1, max_length=256)
    masked_tail: str = Field(min_length=1, max_length=16)
    workspace_tag: str | None = Field(default=None, max_length=128)
    isolation_verified: bool = False


class CredentialKeyIn(BaseModel):
    """A provider key typed by an Anril admin. It is encrypted on arrival and never returned or logged."""
    model_config = ConfigDict(extra="forbid")
    owner_type: Literal["anril_managed"]
    provider: Literal["openrouter", "google", "anthropic"]
    route_id: Literal["openrouter", "openrouter_standard", "google_byok", "anthropic_byok", "direct_google", "direct_anthropic"]
    api_key: SecretStr = Field(min_length=8, max_length=512)
    workspace_tag: str | None = Field(default=None, max_length=128)
    isolation_verified: bool = False


# ---------------------------------------------------------------------------
# Customer-facing routes (/api/v1/companions/...)
# ---------------------------------------------------------------------------

class AssistInstructionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    business_brief: str = Field(min_length=1, max_length=1500)
    languages: list[str] = Field(default_factory=lambda: ["en"], max_length=5)
    detail_level: Literal["concise", "balanced", "detailed"] = "balanced"
    writer_model_id: str | None = Field(default=None, max_length=120)
    existing_draft: MemoryExtractionIn | None = None
    idempotency_key: str | None = Field(default=None, max_length=120)


class AssistCategoriesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    business_brief: str = Field(min_length=1, max_length=1500)
    existing_categories: list[str] = Field(default_factory=list, max_length=60)
    writer_model_id: str | None = Field(default=None, max_length=120)
    idempotency_key: str | None = Field(default=None, max_length=120)


def _assist_writer_call(
    tenant_id: str,
    agent_id: str,
    writer_model_id: str,
    messages: list[dict[str, str]],
    *,
    policy=None,
    agent=None,
    idempotency_key: str | None = None,
):
    """Run one optional, explicit config-suggestion call via the managed Release B gateway.

    Refuses cleanly when the gateway runtime, policy, agent config, or tenant credentials are
    unavailable: no default model, no silent substitution, no client BYOK.
    """
    import hashlib
    import json
    from app.companion import memory_assist, release_b_bootstrap, release_b_runtime
    from app.companion.agent_config import UNITS_PER_USD
    from app.companion.gateway.interface import (
        GatewayError,
        GatewayFundingError,
        GatewayPolicyError,
        GatewayRequest,
        HardStopError,
    )
    from app.companion.release_b_engines.provider_calls import reservation_bound_pico

    runtime = release_b_runtime.get_runtime()
    svc = release_b_bootstrap.services()
    if runtime is None or runtime.gateway is None or svc is None or tenant_id not in svc.pilot:
        raise memory_assist.AssistUnavailableError(
            "assist_unavailable",
            "AI suggestions require the managed AI gateway to be enabled. You can still write rules manually.",
        )
    if policy is None or agent is None:
        raise memory_assist.AssistUnavailableError(
            "assist_unavailable",
            "Save this character's AI configuration before requesting AI suggestions.",
        )
    max_tokens = 800
    payload = {
        "messages": messages,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "n": 1,
    }
    estimated_pico = reservation_bound_pico(
        writer_model_id,
        role="writer",
        input_text=json.dumps(payload, ensure_ascii=False),
        max_output_tokens=max_tokens,
    )
    key_source = idempotency_key or hashlib.sha256(
        json.dumps([tenant_id, agent_id, writer_model_id, messages], ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:32]
    req = GatewayRequest(
        tenant_id=tenant_id,
        agent_id=agent_id,
        role="writer",
        model_id=writer_model_id,
        payload=payload,
        estimated_pico=estimated_pico,
        idempotency_key=f"assist-{key_source}",
    )
    try:
        resp = runtime.gateway.dispatch(req, policy=policy, agent=agent)
    except HardStopError as exc:
        raise memory_assist.AssistUnavailableError("spending_limit", str(exc)) from None
    except (GatewayFundingError, GatewayPolicyError) as exc:
        raise memory_assist.AssistUnavailableError("assist_not_permitted", str(exc)) from None
    except GatewayError as exc:
        raise memory_assist.AssistUnavailableError("assist_gateway_error", str(exc)) from None

    res = resp.result
    usage = getattr(res, "usage", None)
    total_pico = getattr(usage, "total_cost_pico", None) if usage is not None else None
    cost_usd = (total_pico / UNITS_PER_USD) if isinstance(total_pico, (int, float)) else None
    raw_u = getattr(res, "raw_usage", None) or {}
    san_u = getattr(usage, "sanitized_usage", None) or {} if usage is not None else {}
    in_tok = next(
        (v for v in (raw_u.get("prompt_tokens"), raw_u.get("input_tokens"), san_u.get("input_tokens")) if isinstance(v, int)),
        None,
    )
    out_tok = next(
        (v for v in (raw_u.get("completion_tokens"), raw_u.get("output_tokens"), san_u.get("output_tokens")) if isinstance(v, int)),
        None,
    )
    return memory_assist.AssistReply(
        text=res.text or "",
        model_id=getattr(res, "model_id", None) or writer_model_id,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cost_usd=cost_usd,
    )


@companion_config_router.get("/config/catalog")
async def get_customer_catalog(ctx: dict = Depends(require_companions_manage)):
    """Authorised model/preset/engine choices for the signed-in tenant (never admin-only metadata)."""
    tenant_id = ctx["tenant_id"]
    cfg_store = get_config_store()
    policy = cfg_store.get_policy_internal(tenant_id)
    creds = cfg_store.list_credential_refs_internal(tenant_id) if policy is not None else []
    return _filter_catalog_for_policy(policy, creds=creds)


@companion_config_router.get("/config/model-comparison")
async def get_model_comparison_route(ctx: dict = Depends(require_companions_manage)):
    """Honest model comparison: catalogue reference pricing + real measured evidence only.

    Never fabricates accuracy, latency, or error rates; never emits verified/unverified model badges.
    """
    from app.companion import memory_assist

    tenant_id = ctx["tenant_id"]
    cfg_store = config_store_if_any()
    policy = cfg_store.get_policy_internal(tenant_id) if cfg_store is not None else None
    if policy is None:
        models = ()
    else:
        allowed = set(policy.allowed_reply_models) | set(policy.allowed_writer_models)
        models = tuple(
            m for m in catalog.MODEL_CATALOG
            if m.model_id in allowed and m.verification_status != "blocked" and m.lifecycle_status != "disabled"
        )
    # Only include measured data when recorded; empty dict = honest "Not measured" in UI.
    rows = memory_assist.build_model_comparison(models, measurements={}, include_pricing=True)
    return {
        "models": rows,
        "pricing_note": "Reference USD per 1M tokens from the server catalogue. Not commercial customer billing.",
        "accuracy_note": "Accuracy and latency appear only when measured from recorded runs; otherwise shown as Not measured.",
    }


@companion_config_router.get("/{agent_id}/config")
async def get_agent_config_bundle(agent_id: str, ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    cfg_store = get_config_store()
    actor = _tenant_actor(ctx)
    try:
        cfg = cfg_store.get_agent_config(tenant_id, agent_id, actor)
        eff = cfg_store.resolve_effective(tenant_id, agent_id, actor=actor, legacy_companion=row)
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return {
        "config": cfg.to_dict() if cfg else None,
        "effective": eff.to_dict(),
    }


@companion_config_router.post("/{agent_id}/config", status_code=201)
async def create_agent_config_route(
    agent_id: str,
    payload: AgentConfigCreateIn,
    ctx: dict = Depends(require_companions_manage),
):
    tenant_id = ctx["tenant_id"]
    _refuse_sharing(payload.sharing_enabled)
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    cfg_store = get_config_store()
    actor = _tenant_actor(ctx)
    # Decision 01 / Finding #7: Existing legacy agents (card / card_v2) MUST NOT bypass
    # verified per-agent migration by calling POST /config directly.
    if cfg_store.get_agent_config_internal(tenant_id, agent_id) is None and (
        (row.get("memory_engine") or "card") in ("card", "card_v2")
    ):
        raise HTTPException(
            status_code=409,
            detail="This character's memory has to be moved by Anril before it can use these settings.",
        )
    raw = payload.model_dump(exclude_unset=True)
    language = raw.pop("language", row.get("language") or "ta-en")
    try:
        cfg = cfg_store.create_agent_config(
            tenant_id,
            agent_id,
            actor,
            overrides=raw or None,
            language=language,
        )
        eff = cfg_store.resolve_effective(tenant_id, agent_id, actor=actor, legacy_companion=row)
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return {"config": cfg.to_dict(), "effective": eff.to_dict()}


@companion_config_router.patch("/{agent_id}/config")
async def update_agent_config_route(
    agent_id: str,
    payload: AgentConfigPatchIn,
    ctx: dict = Depends(require_companions_manage),
):
    tenant_id = ctx["tenant_id"]
    _refuse_sharing(payload.sharing_enabled)
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    raw = payload.model_dump(exclude_unset=True)
    expected_version = raw.pop("expected_version")
    cfg_store = get_config_store()
    actor = _tenant_actor(ctx)
    try:
        cfg = cfg_store.update_agent_config(
            tenant_id,
            agent_id,
            raw,
            actor,
            expected_version=expected_version,
            allow_engine_switch=False,
        )
        eff = cfg_store.resolve_effective(tenant_id, agent_id, actor=actor, legacy_companion=row)
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return {"config": cfg.to_dict(), "effective": eff.to_dict()}


@companion_config_router.get("/{agent_id}/config/effective")
async def get_effective_config_route(agent_id: str, ctx: dict = Depends(require_companions_manage)):
    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    cfg_store = get_config_store()
    actor = _tenant_actor(ctx)
    try:
        eff = cfg_store.resolve_effective(tenant_id, agent_id, actor=actor, legacy_companion=row)
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return eff.to_dict()


@companion_config_router.post("/{agent_id}/config/extraction-preview")
async def preview_extraction_instructions_route(
    agent_id: str,
    payload: ExtractionPreviewIn,
    ctx: dict = Depends(require_companions_manage),
):
    """Non-mutating preview of the effective memory extraction instructions."""
    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    actor = _tenant_actor(ctx)
    mc = _extraction_from_dict(payload.memory_extraction.model_dump())
    try:
        mc.validate()
    except Exception as exc:
        raise _handle_store_error(exc) from None
    effective_instructions = build_effective_extraction_instructions(mc)
    warnings: list[str] = []
    if mc.mode == "manual":
        if not mc.manual_instructions.strip():
            warnings.append("Manual mode is selected, but manual instructions are empty.")
        if (
            mc.customer_instructions.strip()
            or mc.assistant_instructions.strip()
            or mc.remember_rules
            or mc.ignore_rules
            or mc.examples
        ):
            warnings.append("Guided instructions, rules, and examples are ignored while manual mode is active.")
    if len(effective_instructions) > 3000:
        warnings.append("Effective extraction instructions are long and may increase memory writer token usage.")
    cfg_store = config_store_if_any()
    if cfg_store is not None:
        try:
            cfg = cfg_store.get_agent_config(tenant_id, agent_id, actor)
        except Exception as exc:
            raise _handle_store_error(exc) from None
        if cfg is not None and not cfg.memory_enabled:
            warnings.append("Long-term memory is currently disabled for this character.")
    return {
        "effective_instructions": effective_instructions,
        "char_count": len(effective_instructions),
        "warnings": warnings,
    }


@companion_config_router.post("/{agent_id}/config/suggest-instructions")
async def suggest_instructions_route(
    agent_id: str,
    payload: AssistInstructionsIn,
    ctx: dict = Depends(require_companions_manage),
):
    """Optional AI-assisted custom instruction draft generator (preview only; never persists)."""
    import asyncio
    from app.companion import memory_assist

    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    cfg_store = config_store_if_any()
    actor = _tenant_actor(ctx)
    policy = cfg_store.get_policy_internal(tenant_id) if cfg_store is not None else None
    agent_cfg = cfg_store.get_agent_config(tenant_id, agent_id, actor) if cfg_store is not None else None
    chosen_writer = payload.writer_model_id or (agent_cfg.writer_model_id if agent_cfg else None)
    try:
        result = await asyncio.to_thread(
            memory_assist.suggest_extraction_instructions,
            writer_model_id=chosen_writer,
            business_brief=payload.business_brief,
            languages=payload.languages,
            detail_level=payload.detail_level,
            existing_draft=payload.existing_draft.model_dump() if payload.existing_draft else None,
            writer_call=lambda msgs, mid: _assist_writer_call(
                tenant_id, agent_id, mid, msgs, policy=policy, agent=agent_cfg,
                idempotency_key=payload.idempotency_key,
            ),
        )
    except memory_assist.AssistUnavailableError as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": exc.message}) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return result


@companion_config_router.post("/{agent_id}/config/suggest-categories")
async def suggest_categories_route(
    agent_id: str,
    payload: AssistCategoriesIn,
    ctx: dict = Depends(require_companions_manage),
):
    """Optional AI-assisted custom category suggestions (preview only; never persists)."""
    import asyncio
    from app.companion import memory_assist

    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    cfg_store = config_store_if_any()
    actor = _tenant_actor(ctx)
    policy = cfg_store.get_policy_internal(tenant_id) if cfg_store is not None else None
    agent_cfg = cfg_store.get_agent_config(tenant_id, agent_id, actor) if cfg_store is not None else None
    chosen_writer = payload.writer_model_id or (agent_cfg.writer_model_id if agent_cfg else None)
    try:
        result = await asyncio.to_thread(
            memory_assist.suggest_memory_categories,
            writer_model_id=chosen_writer,
            business_brief=payload.business_brief,
            existing_categories=payload.existing_categories,
            writer_call=lambda msgs, mid: _assist_writer_call(
                tenant_id, agent_id, mid, msgs, policy=policy, agent=agent_cfg,
                idempotency_key=payload.idempotency_key,
            ),
        )
    except memory_assist.AssistUnavailableError as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": exc.message}) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return result


@companion_config_router.post("/{agent_id}/config/migration/preview")
async def preview_agent_migration(
    agent_id: str,
    payload: MigrationPreviewIn,
    ctx: dict = Depends(require_companions_manage),
):
    """Non-mutating dry-run migration plan reading real scoped source memories."""
    import asyncio

    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    cfg_store = get_config_store()
    mig_svc = get_migration_service()
    actor = _tenant_actor(ctx)
    try:
        eff = cfg_store.resolve_effective(tenant_id, agent_id, actor=actor, legacy_companion=row)
        policy = cfg_store.get_policy_internal(tenant_id)
        emb_route = (policy.provider_routes.get("embedding") if policy else None) or catalog.FIXED_EMBEDDING_DEFAULT_ROUTE
        req = MigrationPlanRequest(
            migration_id=f"dryrun-{uuid4().hex[:8]}",
            tenant_id=tenant_id,
            agent_id=agent_id,
            source_engine=eff.engine,
            target_engine=payload.target_engine,
            target_tenant_id=tenant_id,
            target_agent_id=agent_id,
            policy=policy,
            embedding_route=emb_route,
            target_embedding_model=catalog.FIXED_EMBEDDING_MODEL,
            target_embedding_dims=catalog.FIXED_EMBEDDING_DIMS,
        )
        plan = await asyncio.to_thread(mig_svc.preview, req, actor=actor, config_store=cfg_store)
    except MigrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return {
        "migration_id": plan.migration_id,
        "agent_id": agent_id,
        "source_engine": plan.source_engine,
        "target_engine": plan.target_engine,
        "target_namespace": plan.target_namespace,
        "dry_run": True,
        "can_proceed": not plan.blocked,
        "blocked": plan.blocked,
        "block_reasons": list(plan.block_reasons),
        "eligible_count": plan.eligible_count,
        "excluded_count": len(plan.excluded_records),
        "conflict_count": len(plan.unresolved_conflicts),
        "expected_paid_ops": plan.expected_paid_operations.get("embedding_calls", 0),
        "expected_paid_operations": plan.expected_paid_operations,
        "conflicts": [
            {
                "code": c.conflict_key,
                "summary": c.reason,
                "count": len(c.record_ids),
                "severity": "blocking" if plan.blocked else "warning",
            }
            for c in plan.unresolved_conflicts
        ],
        "irrecoverable_differences": [d.detail for d in plan.irrecoverable_differences],
        "mutated": plan.mutated,
        "retrieval_verified": plan.retrieval_verified,
    }


@companion_config_router.get("/{agent_id}/config/migration/report")
async def get_migration_report_route(
    agent_id: str,
    migration_id: str | None = None,
    ctx: dict = Depends(require_companions_manage),
):
    """Return the durable migration report for this tenant's agent (or status='none')."""
    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    actor = _tenant_actor(ctx)
    try:
        return get_migration_service().get_report(
            tenant_id, agent_id, actor=actor, migration_id=migration_id
        )
    except MigrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except Exception as exc:
        raise _handle_store_error(exc) from None


def _is_live_migration(migration_id: str) -> bool:
    import json
    try:
        row = get_migration_service()._load_migration_row(migration_id)
    except Exception:
        return False
    try:
        summary = json.loads(row["copy_summary_json"] or "{}")
    except (TypeError, ValueError):
        return False
    return isinstance(summary, dict) and "spend" in summary


class MigrationRollbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    migration_id: str = Field(min_length=1, max_length=128)
    approved: bool = False


@companion_config_router.post("/{agent_id}/config/migration/rollback/rehearse")
async def rehearse_migration_rollback_route(
    agent_id: str,
    payload: MigrationRollbackIn,
    ctx: dict = Depends(require_companions_manage),
):
    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    actor = _tenant_actor(ctx)
    try:
        report = get_migration_service().get_report(
            tenant_id, agent_id, actor=_tenant_actor(ctx), migration_id=payload.migration_id
        )
        if report.get("status") == "none":
            raise MigrationNotFoundError("Migration not found for this character")
        plan = get_migration_service().rehearse_rollback(payload.migration_id, actor=actor)
        return plan.to_dict()
    except MigrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except Exception as exc:
        raise _handle_store_error(exc) from None


@companion_config_router.post("/{agent_id}/config/migration/rollback")
async def execute_migration_rollback_route(
    agent_id: str,
    payload: MigrationRollbackIn,
    ctx: dict = Depends(require_companions_manage),
):
    tenant_id = ctx["tenant_id"]
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    actor = _tenant_actor(ctx)
    try:
        report = get_migration_service().get_report(
            tenant_id, agent_id, actor=actor, migration_id=payload.migration_id
        )
        if report.get("status") == "none":
            raise MigrationNotFoundError("Migration not found for this character")
        if _is_live_migration(payload.migration_id):
            # A live migration's rollback must first write post-switch memories back into Card V1; this
            # older path would switch engines without doing that, so it is refused here.
            raise HTTPException(status_code=409, detail={
                "code": "live_migration_rollback_is_operator_only",
                "message": "This migration can only be rolled back by Anril, so no memory is lost."})
        res = get_migration_service().rollback(
            payload.migration_id,
            actor=actor,
            approved=payload.approved,
            config_store=get_config_store(),
        )
        return res.to_dict()
    except MigrationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except Exception as exc:
        raise _handle_store_error(exc) from None


# ---------------------------------------------------------------------------
# Operator-only routes (/api/v1/operator/...) — system_admin enforced
# ---------------------------------------------------------------------------

@operator_ai_policy_router.get("/ai-policy/catalog")
async def get_operator_catalog():
    """Full server-owned catalogue including verification/eval status and tier notes."""
    return catalog.export_catalog()


@operator_ai_policy_router.get("/clients/{tenant_id}/ai-policy")
async def get_client_policy(tenant_id: str, admin: dict = Depends(get_system_admin)):
    cfg_store = get_config_store()
    policy = cfg_store.get_policy(tenant_id, _admin_actor(admin))
    return _policy_response(tenant_id, policy)


def _runtime_requested(tenant_id: str, policy: ClientPolicy | None) -> bool:
    from app.companion import release_b_bootstrap as boot

    if policy is not None and policy.runtime_enabled is not None:
        return policy.runtime_enabled
    try:
        return tenant_id in boot.pilot_tenants()
    except (ValueError, boot.ReleaseBStartupError):
        return False


def _policy_response(tenant_id: str, policy: ClientPolicy | None) -> dict:
    return (policy or ClientPolicy(tenant_id=tenant_id)).to_dict() | {
        "configured": policy is not None,
        "runtime_enabled": _runtime_requested(tenant_id, policy),
    }


def _check_rollout_choices(policy: ClientPolicy, creds: list[CredentialRef]) -> None:
    from app.companion.release_b_engines.provider_calls import ProviderCallBlocked, reservation_bound_pico

    payload = _filter_catalog_for_policy(policy, creds)
    def has_selectable_model(role: Literal["reply", "writer"]) -> bool:
        allowed = set(payload[f"allowed_{role}_models"])
        for model in payload["models"]:
            model_id = model["model_id"]
            if (model_id not in allowed or not model["credential_available"]
                    or model["lifecycle_status"] == "disabled"):
                continue
            try:
                reservation_bound_pico(model_id, role=role, input_text="", max_output_tokens=1)
            except ProviderCallBlocked:
                continue
            return True
        return False

    has_engine = any(engine["new_agent_allowed"] for engine in payload["engines"])
    if not (has_engine and has_selectable_model("reply") and has_selectable_model("writer")):
        raise HTTPException(status_code=409, detail={
            "code": "new_character_choices_required",
            "message": "Allow a memory engine and at least one reply model and memory writer with active credentials and pricing.",
        })

    embedding_ready, _, _ = _has_active_credential(
        creds,
        route_id=policy.provider_routes.get("embedding", catalog.FIXED_EMBEDDING_DEFAULT_ROUTE),
        funding_source=policy.default_funding_source,
        fallback_enabled=policy.credit_fallback_enabled,
        fallback_sources=policy.credit_fallback_sources,
    )
    if not embedding_ready or catalog.embedding_usd_per_1m() is None:
        raise HTTPException(status_code=409, detail={
            "code": "new_character_embedding_required",
            "message": "New characters need active embedding credentials and configured embedding pricing.",
        })


@operator_ai_policy_router.put("/clients/{tenant_id}/ai-policy")
async def put_client_policy(
    tenant_id: str,
    payload: ClientPolicyPutIn,
    admin: dict = Depends(get_system_admin),
):
    from app.companion import release_b_bootstrap as boot

    if payload.allow_sharing:
        # Cross-agent sharing is not wired into the running Release B memory engines yet: allowing it would
        # save a setting that changes nothing. Refused until it is (see Release-B-Final-Go-No-Go.md).
        raise HTTPException(status_code=409, detail={
            "code": "sharing_not_available",
            "message": "Sharing memory between agents isn't available in this release yet."})
    cfg_store = get_config_store()
    existing = cfg_store.get_policy_internal(tenant_id) or ClientPolicy(tenant_id=tenant_id)
    choices = payload.model_dump(exclude_none=True, include={
        "default_funding_source", "credit_fallback_enabled", "credit_fallback_sources",
        "settings_enabled", "runtime_enabled", "release_b_rollout_enabled",
    })
    funding_source = choices.get("default_funding_source", existing.default_funding_source)
    fallback_enabled = choices.get("credit_fallback_enabled", existing.credit_fallback_enabled)
    fallback_sources = tuple(choices.get("credit_fallback_sources", existing.credit_fallback_sources))
    adding_customer_funding = (
        funding_source == "customer_byok" and existing.default_funding_source != "customer_byok"
    )
    adding_customer_fallback = "customer_byok" in fallback_sources and (
        "customer_byok" not in existing.credit_fallback_sources
        or (fallback_enabled and not existing.credit_fallback_enabled)
    )
    if adding_customer_funding or adding_customer_fallback:
        raise HTTPException(status_code=409, detail={
            "code": "customer_funding_unavailable",
            "message": "New AI funding must use Anril-managed credentials.",
        })
    runtime_before = _runtime_requested(tenant_id, existing)
    runtime_requested = choices.get("runtime_enabled", runtime_before)
    settings_enabled = choices.get("settings_enabled", existing.settings_enabled)
    rollout_enabled = choices.get("release_b_rollout_enabled", existing.release_b_rollout_enabled)
    if runtime_requested and not runtime_before and boot.services() is None:
        raise HTTPException(status_code=409, detail={
            "code": "runtime_unavailable",
            "message": "Live AI & Memory needs a running memory service before it can be enabled.",
        })
    enabling_rollout = rollout_enabled and not existing.release_b_rollout_enabled
    disabling_prerequisite = (
        (existing.settings_enabled and not settings_enabled) or (runtime_before and not runtime_requested)
    )
    if rollout_enabled and (enabling_rollout or disabling_prerequisite) and (
        not settings_enabled or not runtime_requested or boot.services() is None
    ):
        raise HTTPException(status_code=409, detail={
            "code": "new_character_settings_unavailable",
            "message": "Enable AI & Memory Settings and live AI & Memory before opting in new characters.",
        })
    runtime_override = existing.runtime_enabled if runtime_requested == runtime_before else runtime_requested
    try:
        policy = ClientPolicy(
            tenant_id=tenant_id,
            policy_version=(payload.expected_version or 0) + 1 if payload.expected_version is not None else 1,
            allowed_reply_models=tuple(payload.allowed_reply_models),
            allowed_writer_models=tuple(payload.allowed_writer_models),
            allowed_engines=tuple(payload.allowed_engines),
            allowed_presets=tuple(payload.allowed_presets),  # type: ignore[arg-type]
            allow_advanced_timing=payload.allow_advanced_timing,
            allow_specialised_writers=payload.allow_specialised_writers,
            allow_small_talk=payload.allow_small_talk,
            allow_fallbacks=payload.allow_fallbacks,
            allow_sharing=payload.allow_sharing,
            allow_retention_edit=payload.allow_retention_edit,
            allow_unverified_models=payload.allow_unverified_models,
            release_b_rollout_enabled=rollout_enabled,
            settings_enabled=settings_enabled,
            runtime_enabled=runtime_override,
            provider_routes=dict(payload.provider_routes),  # type: ignore[arg-type]
            default_funding_source=funding_source,
            credit_fallback_enabled=fallback_enabled,
            credit_fallback_sources=fallback_sources,
            daily_limit_usd_pico=payload.daily_limit_usd_pico,
            monthly_limit_usd_pico=payload.monthly_limit_usd_pico,
            emergency_allowance_usd_pico=payload.emergency_allowance_usd_pico,
            budget_timezone=payload.budget_timezone,
            alert_thresholds_pct=tuple(payload.alert_thresholds_pct),
            alert_channels=tuple(payload.alert_channels),
            max_retention_memory_days=payload.max_retention_memory_days,
            max_retention_chat_days=payload.max_retention_chat_days,
        )
        readiness_fields = (
            "allowed_engines", "allowed_reply_models", "allowed_writer_models", "provider_routes",
            "default_funding_source", "credit_fallback_enabled", "credit_fallback_sources",
        )
        if rollout_enabled and (enabling_rollout or any(
            getattr(policy, name) != getattr(existing, name) for name in readiness_fields
        )):
            policy.validate()
            _check_rollout_choices(policy, cfg_store.list_credential_refs_internal(tenant_id))
        saved = cfg_store.put_policy(
            policy, _admin_actor(admin), expected_version=payload.expected_version
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return _policy_response(tenant_id, saved)


@operator_ai_policy_router.get("/clients/{tenant_id}/ai-policy/credentials")
async def list_client_credential_refs(tenant_id: str, admin: dict = Depends(get_system_admin)):
    creds = get_config_store().list_credential_refs(tenant_id, _admin_actor(admin))
    return {"items": [c.public_dict() for c in creds]}


@operator_ai_policy_router.post("/clients/{tenant_id}/ai-policy/credentials", status_code=201)
async def add_client_credential_ref(
    tenant_id: str,
    payload: CredentialRefCreateIn,
    admin: dict = Depends(get_system_admin),
):
    cred = CredentialRef(
        id=f"cred_{uuid4().hex[:12]}",
        tenant_id=tenant_id,
        owner_type=payload.owner_type,
        provider=payload.provider,
        route_id=payload.route_id,
        secret_ref=payload.secret_ref,
        masked_tail=payload.masked_tail,
        workspace_tag=payload.workspace_tag,
        isolation_verified=payload.isolation_verified,
    )
    try:
        saved = get_config_store().register_credential_ref(cred, _admin_actor(admin))
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return saved.public_dict()


@operator_ai_policy_router.post("/clients/{tenant_id}/ai-policy/credentials/key", status_code=201)
async def store_client_credential_key(
    tenant_id: str,
    payload: CredentialKeyIn,
    admin: dict = Depends(get_system_admin),
):
    """Saves the key itself (encrypted at rest by the running Release B vault); only its masked tail comes back."""
    from app.companion import release_b_bootstrap
    svc = release_b_bootstrap.services()
    if svc is None:
        raise HTTPException(status_code=503, detail="The new memory system is not running here, so no key can be saved")
    try:
        saved = svc.vault.store_credential(
            tenant_id=tenant_id, owner_type=payload.owner_type, provider=payload.provider,
            route_id=payload.route_id, plaintext_key=payload.api_key.get_secret_value(),
            actor=_admin_actor(admin), workspace_tag=payload.workspace_tag,
            isolation_verified=payload.isolation_verified)
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return saved.public_dict()


@operator_ai_policy_router.delete("/clients/{tenant_id}/ai-policy/credentials/{cred_id}")
async def revoke_client_credential_ref(
    tenant_id: str,
    cred_id: str,
    admin: dict = Depends(get_system_admin),
):
    try:
        revoked = get_config_store().revoke_credential_ref(tenant_id, cred_id, _admin_actor(admin))
    except Exception as exc:
        raise _handle_store_error(exc) from None
    return revoked.public_dict()


def live_engine_import_available(svc: Any, target_engine: str = "mem0_oss") -> bool:
    """True only when Release B runs a live target engine with non-inference direct import."""
    if svc is None:
        return False
    engines = getattr(svc, "engines", None)
    if not isinstance(engines, dict):
        return False
    engine = engines.get(target_engine)
    if engine is None:
        return False
    return callable(getattr(engine, "import_records", None)) and callable(
        getattr(engine, "list_imported_records", None)
    )


class MigrationPrepareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    writer_model_id: str | None = Field(default=None, max_length=128)   # the admin's pick; there is no default


class MigrationProbeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    probe_id: str = Field(min_length=1, max_length=64)
    client_id: str = Field(min_length=1, max_length=128)
    query: str = Field(min_length=1, max_length=500)
    expected_record_ids: list[str] = Field(min_length=1, max_length=20)
    forbidden_record_ids: list[str] = Field(default_factory=list, max_length=20)


class MigrationApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fingerprint: str = Field(min_length=64, max_length=64)     # the plan the admin was shown
    ttl_seconds: int = Field(default=900, ge=60, le=86_400)
    probes: list[MigrationProbeIn] = Field(min_length=1, max_length=50)   # bound into the approval
    delta_allowance: int | None = Field(default=None, ge=0, le=10_000)


class MigrationExecuteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval_id: str = Field(min_length=8, max_length=64)


class MigrationCatchUpIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_embedding_calls: int = Field(ge=0, le=10_000)


class MigrationLiveRollbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved: bool = False


def _migration_error(exc: Exception) -> HTTPException:
    from app.companion.migration.live_flow import MigrationBusyError, MigrationPreflightError, MigrationStateError
    from app.companion.migration.rollback import RollbackBlockedError, RollbackWindowExpiredError
    from app.companion.migration.service import MigrationApprovalError
    if isinstance(exc, MigrationPreflightError):
        return HTTPException(status_code=409, detail={"code": "migration_preflight_failed",
                                                      "reasons": list(exc.reasons),
                                                      "message": "Nothing was changed or spent."})
    if isinstance(exc, MigrationApprovalError):
        return HTTPException(status_code=409, detail={"code": exc.reason, "message": str(exc)})
    if isinstance(exc, MigrationBusyError):
        return HTTPException(status_code=409, detail={"code": "migration_busy", "message": str(exc)})
    if isinstance(exc, MigrationStateError):
        return HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)})
    if isinstance(exc, (RollbackBlockedError, RollbackWindowExpiredError)):
        return HTTPException(status_code=409, detail={"code": "rollback_refused", "message": str(exc)})
    if isinstance(exc, MigrationNotFoundError):
        return HTTPException(status_code=404, detail="Migration not found")
    return _handle_store_error(exc)


def _runtime_check(tenant_id: str, companion: dict) -> dict:
    """What the live chat would use for this agent right now (the chat's own resolver)."""
    from app.companion import release_b_runtime
    try:
        eff = release_b_runtime.get_active_effective(tenant_id, companion)
    except release_b_runtime.ReleaseBUnavailableError as exc:
        return {"error": exc.reason}
    if eff is None:
        return {"engine": "card", "mode": "legacy"}
    return {"engine": eff.engine, "mode": eff.mode}


def _live_runner(svc: Any):
    from app.companion.migration.live_flow import CardV1Store, LiveMigrationContext, LiveMigrationRunner
    target = "mem0_oss"
    on_postgres = getattr(svc, "pg", None) is not None
    required = ("gateway", "ledger", "config_store")
    if not on_postgres:
        required += ("data_dir",)
    missing = [n for n in required
               if getattr(svc, n, None) is None]
    if missing:   # a half-wired Release B never copies, pays or switches anything
        raise HTTPException(status_code=503, detail={
            "code": "release_b_not_fully_running", "missing": missing,
            "message": "The new memory system is not fully running here, so no migration can run."})
    if not live_engine_import_available(svc, target):
        raise HTTPException(status_code=409, detail={
            "code": "migration_import_not_available",
            "message": "Moving memories into the new engine isn't available yet, so nothing was changed."})
    config_db = None if on_postgres else (
        os.getenv("ANRIL_RELEASE_B_CONFIG_DB", "").strip() or str(Path(svc.data_dir) / "config.sqlite3"))
    return LiveMigrationRunner(LiveMigrationContext(
        migration=get_migration_service(), config_store=svc.config_store, gateway=svc.gateway, ledger=svc.ledger,
        engine=svc.engines[target], data_dir=None if on_postgres else Path(svc.data_dir), card_v1=CardV1Store(),
        pilot=svc.pilot, runtime_check=_runtime_check, config_db_path=config_db,
        config_target=getattr(svc, "pg", None), target_engine_id=target,
        jobs=getattr(svc, "jobs", None), service=getattr(svc, "service", None),
        forgetting=getattr(getattr(svc, "service", None), "forgetting", None)))


async def _legacy_agent(tenant_id: str, agent_id: str) -> tuple[dict, str]:
    from app.companion import engine as companion_engine
    row = await companion_store.get_companion(tenant_id, agent_id)
    if not row:
        raise HTTPException(status_code=404, detail="Character not found")
    return row, companion_engine.character_model(row)


def _refuse_production_fact_import() -> None:
    """Only chat replay is approved for the production transition. Leave rollback available."""
    from app.companion.release_b_bootstrap import is_production
    if is_production():
        raise HTTPException(status_code=409, detail={
            "code": "chat_replay_required",
            "message": "Copying Card V1 facts is disabled. Use the approved chat replay process.",
        })


def _running_services():
    from app.companion import release_b_bootstrap
    svc = release_b_bootstrap.services()
    if svc is None:
        raise HTTPException(status_code=503, detail="The new memory system is not running here, so no migration can run")
    return svc


@operator_ai_policy_router.post("/clients/{tenant_id}/agents/{agent_id}/migrations", status_code=201)
async def prepare_live_migration(tenant_id: str, agent_id: str, payload: MigrationPrepareIn | None = None,
                                 admin: dict = Depends(get_system_admin)):
    """Preflight (nothing spent), stage the destination settings (chat keeps serving Card V1) with the memory
    writer the admin picked, and record the plan. Returns the fingerprint the admin approves."""
    import asyncio
    _refuse_production_fact_import()
    if payload is None or not payload.writer_model_id:
        raise HTTPException(status_code=422, detail={"code": "memory_writer_required",
                                                     "message": "Choose a memory writer for this character."})
    runner = _live_runner(_running_services())          # Release B off -> 503 before anything is read
    companion, model = await _legacy_agent(tenant_id, agent_id)
    try:
        return await asyncio.to_thread(runner.prepare, tenant_id, agent_id, companion, legacy_reply_model=model,
                                       writer_model_id=payload.writer_model_id, actor=_admin_actor(admin))
    except Exception as exc:
        raise _migration_error(exc) from None


@operator_ai_policy_router.get("/clients/{tenant_id}/agents/{agent_id}/migrations/{migration_id}/fingerprint")
async def migration_fingerprint(tenant_id: str, agent_id: str, migration_id: str,
                                admin: dict = Depends(get_system_admin)):
    try:
        mig = get_migration_service()
        row = mig._load_migration_row(migration_id)
        if (row["tenant_id"], row["agent_id"]) != (tenant_id, agent_id):
            raise MigrationNotFoundError(migration_id)
        return {"migration_id": migration_id, "fingerprint": mig.plan_fingerprint(migration_id)}
    except Exception as exc:
        raise _migration_error(exc) from None


@operator_ai_policy_router.post("/clients/{tenant_id}/agents/{agent_id}/migrations/{migration_id}/approval",
                                status_code=201)
async def approve_migration(tenant_id: str, agent_id: str, migration_id: str, payload: MigrationApproveIn,
                            admin: dict = Depends(get_system_admin)):
    """An Anril admin approves exactly the plan they were shown (its fingerprint), the retrieval probes, and
    one cap over every paid embedding (import + verification + allowance). Single use, expires."""
    import asyncio
    from app.companion.migration import RetrievalProbe
    _refuse_production_fact_import()
    runner = _live_runner(_running_services())
    companion, model = await _legacy_agent(tenant_id, agent_id)
    probes = [RetrievalProbe(probe_id=p.probe_id, client_id=p.client_id, query=p.query,
                             expected_record_ids=tuple(p.expected_record_ids),
                             forbidden_record_ids=tuple(p.forbidden_record_ids)) for p in payload.probes]
    try:
        return await asyncio.to_thread(runner.approve, migration_id, tenant_id, agent_id, actor=_admin_actor(admin),
                                       fingerprint=payload.fingerprint, probes=probes,
                                       ttl_seconds=payload.ttl_seconds, delta_allowance=payload.delta_allowance,
                                       companion=companion, legacy_reply_model=model)
    except Exception as exc:
        raise _migration_error(exc) from None


@operator_ai_policy_router.post("/clients/{tenant_id}/agents/{agent_id}/migrations/{migration_id}/execute")
async def execute_migration(tenant_id: str, agent_id: str, migration_id: str, payload: MigrationExecuteIn,
                            admin: dict = Depends(get_system_admin)):
    """Copy, catch up, verify, switch the chat's engine and prove the switch, under the approval. Every
    embedding goes through the running gateway and spending ledger; with Release B off nothing runs."""
    import asyncio
    _refuse_production_fact_import()
    runner = _live_runner(_running_services())          # Release B off -> 503 before anything is read
    companion, model = await _legacy_agent(tenant_id, agent_id)
    try:
        return await asyncio.to_thread(runner.execute, migration_id, tenant_id, agent_id, companion,
                                       legacy_reply_model=model, approval_id=payload.approval_id,
                                       actor=_admin_actor(admin))
    except Exception as exc:
        raise _migration_error(exc) from None


@operator_ai_policy_router.post("/clients/{tenant_id}/agents/{agent_id}/migrations/{migration_id}/catch-up")
async def catch_up_migration(tenant_id: str, agent_id: str, migration_id: str, payload: MigrationCatchUpIn,
                             admin: dict = Depends(get_system_admin)):
    import asyncio
    _refuse_production_fact_import()
    runner = _live_runner(_running_services())
    try:
        return await asyncio.to_thread(runner.catch_up, migration_id, tenant_id, agent_id,
                                       actor=_admin_actor(admin), max_embedding_calls=payload.max_embedding_calls)
    except Exception as exc:
        raise _migration_error(exc) from None


@operator_ai_policy_router.post("/clients/{tenant_id}/agents/{agent_id}/migrations/{migration_id}/rollback")
async def rollback_live_migration(tenant_id: str, agent_id: str, migration_id: str,
                                  payload: MigrationLiveRollbackIn, admin: dict = Depends(get_system_admin)):
    """Write every post-switch change back into Card V1, then switch the chat back to Card V1."""
    import asyncio
    runner = _live_runner(_running_services())
    try:
        return await asyncio.to_thread(runner.rollback, migration_id, tenant_id, agent_id,
                                       actor=_admin_actor(admin), approved=payload.approved)
    except Exception as exc:
        raise _migration_error(exc) from None


class HeldChargeReconcileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # accept_full books the whole reserved maximum; reconcile_actual books what the provider's own
    # invoice or dashboard shows (0 = the provider confirms it did not bill this call).
    action: Literal["accept_full", "reconcile_actual"]
    actual_usd: Decimal | None = Field(default=None, ge=0, le=1000)
    reason_code: str = Field(min_length=3, max_length=64, pattern=r"^[a-z0-9_]+$")


@operator_ai_policy_router.get("/clients/{tenant_id}/ai-spend/held")
async def list_held_charges(tenant_id: str, admin: dict = Depends(get_system_admin)):
    """'Maybe billed' charges (a provider error or timeout after sending). While one is held the
    client's Release B replies, saves and migrations stop, by design, until an admin settles it."""
    svc = _running_services()
    held = svc.ledger.list_unresolved(tenant_id)
    return {"held": [{**h, "estimated_usd": h["estimated_pico"] / 1e12} for h in held], "count": len(held)}


@operator_ai_policy_router.post("/clients/{tenant_id}/ai-spend/held/{reservation_id}/reconcile")
async def reconcile_held_charge(tenant_id: str, reservation_id: str, payload: HeldChargeReconcileIn,
                                admin: dict = Depends(get_system_admin)):

    from app.companion.agent_config import UNITS_PER_USD as LEDGER_UNITS
    svc = _running_services()
    try:
        res = svc.ledger.get_reservation(reservation_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Charge not found") from None
    if res.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Charge not found")
    if res.state != "unresolved":
        raise HTTPException(status_code=409, detail={"code": "not_held", "state": res.state})
    actual_pico = None
    if payload.action == "reconcile_actual":
        if payload.actual_usd is None:
            raise HTTPException(status_code=422, detail="actual_usd is required for reconcile_actual")
        actual_pico = int((Decimal(payload.actual_usd) * LEDGER_UNITS).to_integral_value())
    elif payload.actual_usd is not None:
        raise HTTPException(status_code=422, detail="accept_full books the reserved maximum; leave actual_usd out")
    actor = _admin_actor(admin)
    result = svc.ledger.reconcile(reservation_id, action=payload.action, actor_id=actor.user_id,
                                  reason_code=payload.reason_code, actual_pico=actual_pico,
                                  event_id=f"admin-reconcile:{reservation_id}")
    left = len(svc.ledger.list_unresolved(tenant_id))
    halt = svc.ledger.halt_state(tenant_id)
    logger.info("release_b: admin %s settled held charge %s for %s (%s)", actor.user_id, reservation_id,
                tenant_id, payload.action)
    # Calls resume once nothing is held AND the client is not halted. Booking more than was reserved halts
    # the client (an overrun: the price table under-reserved); that halt is lifted only on purpose, below.
    return {"reservation_id": reservation_id, "state": result.state, "actual_usd": (result.actual_pico or 0) / 1e12,
            "held_left": left, "halted": halt["halted"], "halt_reason": halt["reason"],
            "calls_resume": left == 0 and not halt["halted"]}


class SpendResumeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason_code: str = Field(min_length=3, max_length=64, pattern=r"^[a-z0-9_]+$")


@operator_ai_policy_router.get("/clients/{tenant_id}/ai-spend/status")
async def ai_spend_status(tenant_id: str, admin: dict = Depends(get_system_admin)):
    """Why this client's Release B calls are stopped, if they are: held charges and/or a halt."""
    svc = _running_services()
    halt = svc.ledger.halt_state(tenant_id)
    held = len(svc.ledger.list_unresolved(tenant_id))
    return {"held_count": held, "halted": halt["halted"], "halt_reason": halt["reason"],
            "calls_allowed": held == 0 and not halt["halted"], "admin_events": svc.ledger.admin_events(tenant_id)}


@operator_ai_policy_router.post("/clients/{tenant_id}/ai-spend/resume")
async def resume_ai_spend(tenant_id: str, payload: SpendResumeIn, admin: dict = Depends(get_system_admin)):
    """Lift a halt (e.g. after an overrun was checked and the price fixed). Refused while any charge is
    still held. Recorded with the admin and the reason."""
    from app.companion.gateway.ledger import UnresolvedExposureError
    svc = _running_services()
    actor = _admin_actor(admin)
    if not svc.ledger.halt_state(tenant_id)["halted"]:
        raise HTTPException(status_code=409, detail={"code": "not_halted"})
    try:
        svc.ledger.clear_halt(tenant_id, actor_id=actor.user_id, reason_code=payload.reason_code)
    except UnresolvedExposureError:
        raise HTTPException(status_code=409, detail={
            "code": "charges_still_held", "held_count": len(svc.ledger.list_unresolved(tenant_id)),
            "message": "Settle every held charge first."}) from None
    logger.warning("release_b: admin %s lifted the spending halt for %s (%s)", actor.user_id, tenant_id,
                   payload.reason_code)
    return {"halted": False, "held_count": 0, "calls_allowed": True}


@operator_ai_policy_router.get("/clients/{tenant_id}/ai-policy/audit")
async def list_client_config_audit(
    tenant_id: str,
    agent_id: str | None = None,
    admin: dict = Depends(get_system_admin),
):
    events = get_config_store().list_audit_events(tenant_id, _admin_actor(admin), agent_id=agent_id)
    return {"events": events}
