"""UnifiedGateway orchestrator for Anril AI Release B (Phase 2 & Decisions 02, 03, 08, 09, 16).

Orchestrates every AI call through independent, fail-closed gates:
1. Policy check (model/role/engine permitted — NEVER implies funding permission).
2. Funding source check (explicit default + opt-in credit fallback — OFF by default).
3. Bounded fallback chain resolution (OFF/empty default, cycle prevention, preserves
   tool/language/privacy/safety capabilities, NEVER swaps memory engines).
4. Server-side CredentialVault resolution & BYOK isolation check (zero env/platform fallback).
5. Atomic conservative reservation in durable SQLite SpendingLedger (daily, monthly,
   global cap, optional separate emergency allowance, unresolved halt across midnight).
6. Pre-dispatch cancellation check (clean release before transport call).
7. Single-attempt dispatch via offline-capable route adapter (no implicit retries).
8. Strict settlement or fail-closed unresolved hold (timeout / missing usage /
   HTTP 200 embedded error / model mismatch / payer mismatch / charged 429).
9. Hard-stop pending write queue metadata preservation (no silent loss, no duplicate
   unbounded replay when funds return).
10. Deduplicated threshold alert evaluation (failures never block safety or leak secrets).
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from .. import config_catalog as catalog
from ..agent_config import AgentConfig, ClientPolicy, PermissionDeniedError
from .adapters import (
    AdapterCapabilityError,
    AdapterPolicyError,
    AdapterResult,
    AdapterRole,
    EmbeddedErrorResponse,
    MissingUsageError,
    ModelMismatchError,
    PayerMismatchError,
    ProviderAdapter,
    ProviderHttpError,
    RateLimitedError,
    build_default_adapters,
)
from .alerts import AlertDispatcher
from .credentials import (
    CredentialIsolationError,
    CredentialMissingError,
    CredentialVault,
    ProviderId,
    scrub_secrets,
)
from .ledger import (
    BudgetExceededError,
    FxConversionRule,
    LedgerHaltedError,
    SpendingLedger,
    UnresolvedExposureError,
)

logger = logging.getLogger(__name__)


class GatewayError(RuntimeError):
    """Base error for UnifiedGateway rejections."""


class GatewayPolicyError(GatewayError, PermissionDeniedError):
    """Policy forbids this model, role, engine, or fallback."""


class GatewayFundingError(GatewayError):
    """Funding source or credential unavailable (never falls back implicitly)."""


class DuplicateDispatchError(GatewayError):
    """Attempted to dispatch the same idempotency_key or batch_key twice."""


class PreDispatchCancelledError(GatewayError):
    """Request was cancelled before provider transport dispatch."""


class HardStopError(GatewayError):
    """Call blocked by spending cap, halt, or unresolved exposure."""

    def __init__(self, message: str, *, reason_code: str, queued_operation_id: str | None = None):
        super().__init__(message)
        self.reason_code = reason_code
        self.queued_operation_id = queued_operation_id


class UncertainBillingError(GatewayError):
    """Post-dispatch failure/ambiguity; full reservation remains held as unresolved."""

    def __init__(self, message: str, *, reservation_id: str, error_code: str):
        super().__init__(message)
        self.reservation_id = reservation_id
        self.error_code = error_code


class FallbackExhaustedError(GatewayError):
    """All permitted fallback candidates failed pre-dispatch or with unbilled 429."""


@dataclass(frozen=True)
class GatewayRequest:
    """Single logical AI dispatch request through UnifiedGateway."""

    tenant_id: str
    agent_id: str
    role: AdapterRole
    payload: dict[str, Any]
    estimated_pico: int
    idempotency_key: str
    request_id: str = field(default_factory=lambda: f"req-{uuid.uuid4().hex[:12]}")
    operation_id: str | None = None
    worker_id: str | None = None
    batch_key: str | None = None
    model_id: str | None = None
    route_id: catalog.RouteId | None = None
    stream: bool = False
    allow_emergency: bool = False
    max_fallbacks: int = 2
    cancelled: bool = False
    fx_rule: FxConversionRule | None = None
    required_language: str | None = None
    require_data_collection_deny: bool = True
    expected_engine: str | None = None
    expected_workspace_tag: str | None = None


@dataclass(frozen=True)
class GatewayResponse:
    """Verified gateway outcome with reservation, settlement, and fallback trace."""

    result: AdapterResult
    reservation_id: str
    request_id: str
    funding_source: catalog.FundingSourceId
    allowance_bucket: str
    attempted_models: tuple[str, ...]
    engine: str
    alerts_emitted: int = 0


def _route_for_model(model_id: str, policy: ClientPolicy, role: AdapterRole) -> catalog.RouteId:
    if role == "embedding":
        return policy.provider_routes.get("embedding", catalog.FIXED_EMBEDDING_DEFAULT_ROUTE)
    entry = catalog.get_model(model_id)
    if entry.provider == "google":
        return policy.provider_routes.get("google", entry.default_route)
    if entry.provider == "anthropic":
        return policy.provider_routes.get("anthropic", entry.default_route)
    return entry.default_route


def _provider_for_route(route_id: catalog.RouteId) -> ProviderId:
    if route_id == "direct_google":
        return "google"
    if route_id == "direct_anthropic":
        return "anthropic"
    return "openrouter"


def _candidate_reservation(req: GatewayRequest, model_id: str) -> int:
    """Reprice each attempt. Never trust the primary quote for a fallback."""
    from ..release_b_engines.provider_calls import reservation_bound_pico
    from ..release_b_engines.contract import ProviderCallBlocked

    if (req.payload.get("n", 1) != 1 or "max_completion_tokens" in req.payload
            or "max_output_tokens" in req.payload or "generationConfig" in req.payload):
        raise GatewayPolicyError("Ambiguous output limit")
    limit = req.payload.get("max_tokens")
    if req.role == "embedding":
        limit = 0
    elif type(limit) is not int or limit <= 0:
        raise GatewayPolicyError("Missing maximum output size")
    try:
        bound = reservation_bound_pico(
            model_id, role=req.role, input_text=json.dumps(req.payload, ensure_ascii=False),
            max_output_tokens=limit)
    except ProviderCallBlocked as exc:
        raise GatewayPolicyError(exc.code) from exc
    return max(req.estimated_pico, bound)


class UnifiedGateway:
    """Single safe dispatch path enforcing policy, funding, BYOK isolation, and spend safety."""

    def __init__(
        self,
        *,
        vault: CredentialVault,
        ledger: SpendingLedger,
        adapters: dict[catalog.RouteId, ProviderAdapter] | None = None,
        alerts: AlertDispatcher | None = None,
    ) -> None:
        self._vault = vault
        self._ledger = ledger
        self._adapters = adapters if adapters is not None else build_default_adapters()
        self._alerts = alerts or AlertDispatcher(ledger)

    def _check_policy_for_candidate(
        self,
        *,
        model_id: str,
        role: AdapterRole,
        policy: ClientPolicy,
        agent: AgentConfig,
        expected_engine: str | None,
    ) -> None:
        """Policy check ONLY — independent from funding/credential availability."""
        if expected_engine is not None and expected_engine != agent.engine:
            raise GatewayPolicyError(
                f"Engine swap forbidden: agent engine={agent.engine!r}, requested={expected_engine!r}"
            )
        if agent.engine not in policy.allowed_engines:
            raise GatewayPolicyError(f"Engine {agent.engine!r} is not permitted by client policy")

        if role == "embedding":
            if model_id != catalog.FIXED_EMBEDDING_MODEL:
                raise GatewayPolicyError(
                    f"Embedding model must be {catalog.FIXED_EMBEDDING_MODEL!r}, got {model_id!r}"
                )
            return

        entry = catalog.get_model(model_id)
        if entry.verification_status == "blocked":
            raise GatewayPolicyError(f"Model {model_id!r} is blocked by catalogue")
        if role in ("reply", "tools", "small_talk"):
            if not entry.can_reply:
                raise GatewayPolicyError(f"Model {model_id!r} does not support reply/tools role")
            if role == "tools" and entry.supports_tools is False:
                raise GatewayPolicyError(f"Model {model_id!r} does not support tool calling")
            if model_id not in policy.allowed_reply_models:
                raise GatewayPolicyError(f"Reply model {model_id!r} not permitted by client policy")
        elif role == "writer":
            if not entry.can_write:
                raise GatewayPolicyError(f"Model {model_id!r} does not support writer role")
            if entry.supports_structured_output is False:
                raise GatewayPolicyError(f"Model {model_id!r} does not support structured writer output")
            if model_id not in policy.allowed_writer_models:
                raise GatewayPolicyError(f"Writer model {model_id!r} not permitted by client policy")

    def _resolve_funding_and_credential(
        self,
        *,
        tenant_id: str,
        route_id: catalog.RouteId,
        policy: ClientPolicy,
        expected_workspace_tag: str | None = None,
    ):
        """Funding & credential check ONLY — independent from model policy permission."""
        provider = _provider_for_route(route_id)
        candidates: list[catalog.FundingSourceId] = [policy.default_funding_source]
        if policy.credit_fallback_enabled:
            for src in policy.credit_fallback_sources:
                if src not in candidates:
                    candidates.append(src)

        last_err: Exception | None = None
        for src in candidates:
            try:
                cred = self._vault.resolve(
                    tenant_id=tenant_id,
                    owner_type=src,
                    provider=provider,
                    route_id=route_id,
                    expected_workspace_tag=expected_workspace_tag,
                )
                return src, cred
            except CredentialIsolationError as exc:
                # NEVER silently fall back to another funding source when BYOK isolation fails!
                raise GatewayFundingError(str(exc)) from exc
            except CredentialMissingError as exc:
                last_err = exc
                continue
        raise GatewayFundingError(
            f"No eligible credential for tenant={tenant_id!r} route={route_id!r} "
            f"(default_funding={policy.default_funding_source!r}, credit_fallback={policy.credit_fallback_enabled!r})"
        ) from last_err

    def _build_candidate_chain(
        self,
        *,
        primary_model: str,
        role: AdapterRole,
        policy: ClientPolicy,
        agent: AgentConfig,
        max_fallbacks: int,
    ) -> list[str]:
        """Build bounded, cycle-free fallback chain preserving engine and capabilities."""
        chain: list[str] = [primary_model]
        if not policy.allow_fallbacks or max_fallbacks <= 0:
            return chain
        if role == "embedding":
            # Never silently substitute embedding model / vector space.
            return chain

        raw_fallbacks = (
            agent.writer_fallback_chain if role == "writer" else agent.reply_fallback_chain
        )
        seen = {primary_model}
        added = 0
        for mid in raw_fallbacks:
            if mid in seen:
                continue  # cycle prevention
            if added >= max_fallbacks:
                break
            seen.add(mid)
            chain.append(mid)
            added += 1
        return chain

    def _queue_on_hard_stop(
        self,
        req: GatewayRequest,
        *,
        model_id: str,
        reason_code: str,
    ) -> str | None:
        if req.role not in ("writer", "embedding"):
            return None
        op_id = req.operation_id or f"op-{req.idempotency_key}"
        entry, _created = self._ledger.enqueue_pending_write(
            operation_id=op_id,
            tenant_id=req.tenant_id,
            agent_id=req.agent_id,
            request_id=req.request_id,
            batch_key=req.batch_key,
            role=req.role,
            model_id=model_id,
            reason_code=reason_code,
        )
        return entry.operation_id

    def _emit_alerts_safely(self, policy: ClientPolicy) -> int:
        try:
            events = self._alerts.evaluate_and_dispatch(
                policy.tenant_id,
                thresholds_pct=policy.alert_thresholds_pct,
                channels=policy.alert_channels,
            )
            return len(events)
        except Exception as exc:
            logger.warning("alert dispatch suppressed (%s)", type(exc).__name__)
            return 0

    def dispatch(
        self,
        req: GatewayRequest,
        *,
        policy: ClientPolicy,
        agent: AgentConfig,
    ) -> GatewayResponse:
        if req.tenant_id != policy.tenant_id or req.tenant_id != agent.tenant_id:
            raise GatewayPolicyError("Tenant mismatch between request, policy, and agent config")
        if req.agent_id != agent.agent_id:
            raise GatewayPolicyError("Agent mismatch between request and agent config")
        if not req.require_data_collection_deny:
            raise GatewayPolicyError("data_collection='deny' cannot be disabled")

        # Determine primary model for role.
        if req.model_id is not None:
            primary_model = req.model_id
        elif req.role == "embedding":
            primary_model = catalog.FIXED_EMBEDDING_MODEL
        elif req.role == "writer":
            if agent.writer_mode == "single" and agent.writer_model_id:
                primary_model = agent.writer_model_id
            elif agent.specialised_writers:
                primary_model = agent.specialised_writers["semantic"]
            else:
                raise GatewayPolicyError("No writer model configured")
        elif req.role == "small_talk":
            if not agent.small_talk_enabled or not agent.small_talk_model_id:
                raise GatewayPolicyError("Small-talk routing is disabled")
            primary_model = agent.small_talk_model_id
        else:
            primary_model = agent.reply_model_id

        # Step 1: Independent policy validation on primary model & engine.
        self._check_policy_for_candidate(
            model_id=primary_model,
            role=req.role,
            policy=policy,
            agent=agent,
            expected_engine=req.expected_engine,
        )

        # Build bounded cycle-free candidate chain (OFF/empty by default).
        candidates = self._build_candidate_chain(
            primary_model=primary_model,
            role=req.role,
            policy=policy,
            agent=agent,
            max_fallbacks=req.max_fallbacks,
        )

        attempted: list[str] = []
        last_fallback_err: Exception | None = None

        for idx, model_id in enumerate(candidates):
            is_primary = idx == 0
            attempted.append(model_id)

            # Policy check for fallback candidates too.
            try:
                self._check_policy_for_candidate(
                    model_id=model_id,
                    role=req.role,
                    policy=policy,
                    agent=agent,
                    expected_engine=req.expected_engine,
                )
            except GatewayPolicyError as exc:
                if is_primary:
                    raise
                last_fallback_err = exc
                continue

            policy_route = _route_for_model(model_id, policy, req.role)
            if is_primary and req.route_id is not None:
                entry = catalog.get_model(model_id) if req.role != "embedding" else None
                allowed_routes = (
                    catalog.FIXED_EMBEDDING_ALLOWED_ROUTES
                    if req.role == "embedding"
                    else (entry.allowed_routes if entry else ())
                )
                if req.route_id not in allowed_routes or req.route_id != policy_route:
                    raise GatewayPolicyError(
                        f"Requested route {req.route_id!r} violates policy route {policy_route!r} for model {model_id!r}"
                    )
                route_id: catalog.RouteId = req.route_id
            else:
                route_id = policy_route
            adapter = self._adapters.get(route_id)
            if adapter is None:
                err = GatewayFundingError(f"Adapter missing for route={route_id!r}")
                if is_primary and len(candidates) == 1:
                    raise err
                last_fallback_err = err
                continue

            # Capability check BEFORE funding/reservation (preserves tools/writer/embedding/stream).
            try:
                adapter.capabilities.validate_role(req.role, stream=req.stream, model_id=model_id)
            except AdapterCapabilityError as exc:
                if is_primary and len(candidates) == 1:
                    raise
                last_fallback_err = exc
                continue
            if req.stream and req.role != "embedding":
                stream_entry = catalog.get_model(model_id)
                if stream_entry.supports_streaming is False:
                    err_s = GatewayPolicyError(f"Model {model_id!r} does not support streaming")
                    if is_primary and len(candidates) == 1:
                        raise err_s
                    last_fallback_err = err_s
                    continue

            # Step 2: Independent funding & credential resolution + BYOK isolation.
            try:
                funding_source, resolved_cred = self._resolve_funding_and_credential(
                    tenant_id=req.tenant_id,
                    route_id=route_id,
                    policy=policy,
                    expected_workspace_tag=req.expected_workspace_tag,
                )
            except GatewayFundingError as exc:
                if is_primary and len(candidates) == 1:
                    raise
                last_fallback_err = exc
                continue

            # Build & validate hardened adapter request BEFORE reserving funds.
            try:
                adapter_req = adapter.build_request(
                    model_id=model_id,
                    role=req.role,
                    payload=req.payload,
                    api_key=resolved_cred.expose_for_transport(),
                    expected_funding_source=funding_source,
                    stream=req.stream,
                    request_id=req.request_id,
                )
            except (AdapterPolicyError, AdapterCapabilityError):
                raise

            estimate = _candidate_reservation(req, model_id)

            # Step 3: Atomic conservative reservation in SpendingLedger.
            attempt_idem = req.idempotency_key if is_primary else f"{req.idempotency_key}:fb:{idx}"
            ledger_role: Literal["reply", "writer", "embedding", "small_talk"] = (
                "reply" if req.role == "tools" else req.role
            )
            try:
                reservation = self._ledger.reserve(
                    idempotency_key=attempt_idem,
                    tenant_id=req.tenant_id,
                    agent_id=req.agent_id,
                    worker_id=req.worker_id,
                    request_id=req.request_id,
                    batch_key=req.batch_key if is_primary else None,
                    role=ledger_role,
                    provider=adapter.provider,
                    route_id=route_id,
                    model_id=model_id,
                    funding_source=funding_source,
                    estimated_pico=estimate,
                    allow_emergency=req.allow_emergency,
                    fx_rule=req.fx_rule,
                )
            except (BudgetExceededError, UnresolvedExposureError, LedgerHaltedError) as exc:
                raw_msg = scrub_secrets(str(exc))
                if isinstance(exc, UnresolvedExposureError):
                    reason = "unresolved_exposure"
                elif isinstance(exc, LedgerHaltedError):
                    reason = "ledger_halted"
                elif raw_msg.replace("_", "").replace("-", "").replace(".", "").isalnum() and len(raw_msg) <= 60:
                    reason = raw_msg
                else:
                    reason = "budget_limit_exceeded"
                queued_id = self._queue_on_hard_stop(req, model_id=model_id, reason_code=reason)
                self._emit_alerts_safely(policy)
                raise HardStopError(
                    f"Hard stop triggered ({reason})",
                    reason_code=reason,
                    queued_operation_id=queued_id,
                ) from exc

            if reservation.already_existed:
                raise DuplicateDispatchError(
                    f"Duplicate dispatch blocked for reservation_id={reservation.reservation_id!r}"
                )

            # Step 4: Pre-dispatch cancellation check (clean release, zero transport calls).
            if req.cancelled:
                self._ledger.release_pre_dispatch_cancelled(reservation.reservation_id)
                raise PreDispatchCancelledError("Request cancelled before provider dispatch")

            # Step 5: Single-attempt dispatch via adapter.
            try:
                result = adapter.dispatch(adapter_req, fx_rule=req.fx_rule)
            except RateLimitedError as exc:
                settle_res = self._ledger.release_unbilled_429(
                    reservation.reservation_id,
                    http_status=exc.http_status,
                    has_charge=exc.has_charge,
                    embedded_error=exc.embedded_error,
                )
                if settle_res.state == "unresolved":
                    self._emit_alerts_safely(policy)
                    raise UncertainBillingError(
                        "HTTP 429 carried charge or embedded error; full reservation held",
                        reservation_id=reservation.reservation_id,
                        error_code=settle_res.error_code or "rate_limited_unresolved",
                    ) from exc
                # Unbilled 429: may advance to next bounded fallback candidate if configured.
                last_fallback_err = exc
                if idx + 1 < len(candidates):
                    continue
                raise
            except (
                EmbeddedErrorResponse,
                ModelMismatchError,
                PayerMismatchError,
                MissingUsageError,
                ProviderHttpError,
                TimeoutError,
            ) as exc:
                if isinstance(exc, EmbeddedErrorResponse):
                    err_code = "http_200_embedded_error"
                    status = exc.http_status
                elif isinstance(exc, ModelMismatchError):
                    err_code = "model_mismatch"
                    status = 200
                elif isinstance(exc, PayerMismatchError):
                    err_code = "payer_mismatch"
                    status = 200
                elif isinstance(exc, MissingUsageError):
                    err_code = "missing_usage"
                    status = 200
                elif isinstance(exc, ProviderHttpError):
                    err_code = exc.error_code
                    status = exc.http_status
                else:
                    err_code = "timeout"
                    status = None
                self._ledger.mark_unresolved(
                    reservation.reservation_id,
                    error_code=err_code,
                    http_status=status,
                )
                self._emit_alerts_safely(policy)
                raise UncertainBillingError(
                    f"Post-dispatch uncertain outcome ({err_code}); reservation held",
                    reservation_id=reservation.reservation_id,
                    error_code=err_code,
                ) from exc
            except Exception as exc:
                err_code = type(exc).__name__
                self._ledger.mark_unresolved(
                    reservation.reservation_id,
                    error_code=err_code,
                    http_status=None,
                )
                self._emit_alerts_safely(policy)
                raise UncertainBillingError(
                    f"Post-dispatch transport error ({err_code}); reservation held",
                    reservation_id=reservation.reservation_id,
                    error_code=err_code,
                ) from exc

            # Step 6: Verified settlement with separate BYOK / gateway fee / cache costs.
            settle_res = self._ledger.settle(
                reservation.reservation_id,
                usage=result.usage.sanitized_usage,
                actual_pico=result.usage.total_cost_pico,
                upstream_byok_cost_pico=result.usage.upstream_byok_cost_pico,
                gateway_fee_pico=result.usage.gateway_fee_pico,
                cache_cost_pico=result.usage.cache_cost_pico,
                http_status=200,
                embedded_error=False,
            )
            if settle_res.state == "unresolved":
                self._emit_alerts_safely(policy)
                raise UncertainBillingError(
                    f"Settlement held unresolved ({settle_res.error_code})",
                    reservation_id=reservation.reservation_id,
                    error_code=settle_res.error_code or "settlement_unresolved",
                )

            alerts_count = self._emit_alerts_safely(policy)
            return GatewayResponse(
                result=result,
                reservation_id=reservation.reservation_id,
                request_id=req.request_id,
                funding_source=funding_source,
                allowance_bucket=reservation.allowance_bucket,
                attempted_models=tuple(attempted),
                engine=agent.engine,
                alerts_emitted=alerts_count,
            )

        raise FallbackExhaustedError(
            f"All candidates exhausted for role={req.role!r}: {type(last_fallback_err).__name__ if last_fallback_err else 'none'}"
        )
