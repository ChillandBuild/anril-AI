"""Unified provider adapter interface + offline implementations for Release B Gateway.

Covers routes:
- ``openrouter``
- ``openrouter_standard`` (forces ``service_tier="default"`` for ``openai/gpt-6-luna`` — NEVER ``"flex"``)
- ``google_byok``
- ``anthropic_byok``
- ``direct_google``
- ``direct_anthropic``

Supports ``reply``, ``tools``, ``writer`` (structured output), ``embedding``
(``gemini-embedding-2``, 768 dims), streaming capability flag, and strict usage
extraction. Validates each route and role independently (chat support never implies
tool, structured output, or embedding support). Disables automatic shared-capacity
fallbacks (``allow_fallbacks: False``, ``data_collection: "deny"``). Verifies
returned model and payer/funding metadata; blocks wrong model or wrong payer.

Strictly offline: performs NO real HTTP/network calls. Tests and callers inject
a fake ``transport`` callable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from app.companion import request_diagnostics

from ..config_catalog import FIXED_EMBEDDING_DIMS, FIXED_EMBEDDING_MODEL, FundingSourceId, RouteId
from .ledger import FxConversionRule, sanitize_usage, usd_to_pico_ceil

AdapterRole = Literal["reply", "tools", "writer", "embedding", "small_talk"]

LUNA_MODEL_ID = "openai/gpt-6-luna"
LUNA_WRITER_REASONING: dict[str, Any] = {"effort": "minimal", "exclude": True}


def enforce_luna_wire_policy(model_id: str, role: AdapterRole, body: dict[str, Any]) -> None:
    """Enforce GPT-6 Luna wire invariants: never 'flex', always 'default' tier, minimal thinking for writer."""
    requested_tier = body.get("service_tier")
    norm_tier = requested_tier.strip().lower() if isinstance(requested_tier, str) else None
    if model_id == LUNA_MODEL_ID:
        if norm_tier == "flex":
            raise AdapterPolicyError("Luna Flex is strictly forbidden; service_tier must be 'default'")
        body["service_tier"] = "default"
        if role == "writer":  # thinking counts in the output limit and would crowd out the memories
            body["reasoning"] = dict(LUNA_WRITER_REASONING)
    elif norm_tier == "flex":
        raise AdapterPolicyError("service_tier='flex' is forbidden by Release B policy")


class AdapterError(RuntimeError):
    """Base error for provider adapters."""


class AdapterCapabilityError(AdapterError):
    """Route or model does not support the requested role or capability."""


class AdapterPolicyError(AdapterError):
    """Request violates adapter safety policy (e.g. Luna Flex or auto-fallbacks)."""


class OfflineTransportError(AdapterError):
    """Attempted dispatch with no injected offline transport."""


class ModelMismatchError(AdapterError):
    """Provider returned a different model than requested (possible silent substitution)."""


class PayerMismatchError(AdapterError):
    """Provider returned payer/funding metadata contradicting the expected funding source."""


class EmbeddedErrorResponse(AdapterError):
    """HTTP 200 payload contained an embedded error (billing uncertain; hold full reservation)."""

    def __init__(self, message: str, *, http_status: int = 200, has_charge: bool = False):
        super().__init__(message)
        self.http_status = http_status
        self.has_charge = has_charge


class MissingUsageError(AdapterError):
    """Completed HTTP 200 response lacked valid usage or cost data (hold full reservation)."""


class RateLimitedError(AdapterError):
    """Provider returned HTTP 429; carries charge/embedded-error flags for safe handling."""

    def __init__(
        self,
        message: str = "rate_limited",
        *,
        http_status: int = 429,
        has_charge: bool = False,
        embedded_error: bool = False,
    ):
        super().__init__(message)
        self.http_status = http_status
        self.has_charge = has_charge
        self.embedded_error = embedded_error


class ProviderHttpError(AdapterError):
    """Non-200 / non-429 HTTP error (billing uncertain; hold full reservation)."""

    def __init__(self, http_status: int, error_code: str | None = None):
        self.http_status = int(http_status)
        self.error_code = error_code or f"http_{http_status}"
        super().__init__(f"Provider HTTP error status={self.http_status}")


@dataclass(frozen=True)
class RouteCapabilities:
    """Explicit per-route capability declaration (chat != tool != writer != embedding)."""

    route_id: RouteId
    supports_reply: bool = True
    supports_tools: bool = False
    supports_structured_output: bool = False
    supports_embedding: bool = False
    supports_streaming: bool = False
    embedding_model_id: str | None = None
    embedding_dims: int | None = None
    verified: bool = False

    def validate_role(
        self,
        role: AdapterRole,
        *,
        stream: bool = False,
        model_id: str | None = None,
    ) -> None:
        if role in ("reply", "small_talk") and not self.supports_reply:
            raise AdapterCapabilityError(f"Route {self.route_id!r} does not support reply role")
        if role == "tools" and not self.supports_tools:
            raise AdapterCapabilityError(f"Route {self.route_id!r} does not support tool calling")
        if role == "writer" and not self.supports_structured_output:
            raise AdapterCapabilityError(f"Route {self.route_id!r} does not support structured writer output")
        if role == "embedding":
            if not self.supports_embedding:
                raise AdapterCapabilityError(f"Route {self.route_id!r} does not support embeddings")
            if model_id != FIXED_EMBEDDING_MODEL:
                raise AdapterCapabilityError(
                    f"Embedding model must be {FIXED_EMBEDDING_MODEL!r}, got {model_id!r}"
                )
            if self.embedding_dims != FIXED_EMBEDDING_DIMS:
                raise AdapterCapabilityError(
                    f"Embedding dims for route {self.route_id!r} must be {FIXED_EMBEDDING_DIMS}"
                )
        if stream and not self.supports_streaming:
            raise AdapterCapabilityError(f"Route {self.route_id!r} does not support streaming")


@dataclass(frozen=True)
class AdapterRequest:
    """Normalized request built by an adapter and passed to the offline transport."""

    route_id: RouteId
    provider: str
    model_id: str
    role: AdapterRole
    expected_funding_source: FundingSourceId
    body: dict[str, Any]
    api_key: str = field(repr=False)
    stream: bool = False
    request_id: str = ""

    def __repr__(self) -> str:
        return (
            f"AdapterRequest(route_id={self.route_id!r}, provider={self.provider!r}, "
            f"model_id={self.model_id!r}, role={self.role!r}, "
            f"expected_funding_source={self.expected_funding_source!r}, stream={self.stream!r})"
        )


@dataclass(frozen=True)
class AdapterRawResponse:
    """Raw provider response returned by an injected offline or HTTP transport."""

    http_status: int
    payload: dict[str, Any] | None
    payer_owner_type: str | None = None  # optional header/metadata hint
    upstream_provider: str | None = None
    raw_headers: dict[str, str] | None = None


@dataclass(frozen=True)
class UsageReport:
    """Validated numeric-only usage breakdown in picodollars."""

    total_cost_pico: int
    upstream_byok_cost_pico: int
    gateway_fee_pico: int
    cache_cost_pico: int
    sanitized_usage: dict[str, Any]
    cached_input_tokens: int = 0
    is_byok: bool | None = None


@dataclass(frozen=True)
class AdapterResult:
    route_id: RouteId
    model_id: str
    role: AdapterRole
    funding_source: FundingSourceId
    output: Any
    usage: UsageReport
    http_status: int = 200
    streamed: bool = False
    cached_input_tokens: int = 0
    upstream_provider: str | None = None
    is_byok: bool | None = None
    raw_usage: dict[str, Any] = field(default_factory=dict)
    text: str | None = None   # assistant words; on a tool round they sit beside the calls in output
    finish_reason: str | None = None   # "length" = stopped at the output limit (cut off); None = not reported


NormalizedResponse = AdapterResult


AdapterTransport = Callable[[AdapterRequest], AdapterRawResponse]


def _default_capabilities(route_id: RouteId) -> RouteCapabilities:
    """Conservative defaults: chat support NEVER implies tools/structured/embedding."""
    if route_id == "openrouter":
        return RouteCapabilities(
            route_id="openrouter",
            supports_reply=True,
            supports_tools=True,
            supports_structured_output=True,
            supports_embedding=False,
            supports_streaming=True,
            verified=True,
        )
    if route_id == "openrouter_standard":
        return RouteCapabilities(
            route_id="openrouter_standard",
            supports_reply=True,
            supports_tools=True,
            supports_structured_output=True,
            supports_embedding=False,
            supports_streaming=True,
            verified=True,
        )
    if route_id == "google_byok":
        return RouteCapabilities(
            route_id="google_byok",
            supports_reply=True,
            supports_tools=True,
            supports_structured_output=True,
            supports_embedding=True,
            supports_streaming=True,
            embedding_model_id=FIXED_EMBEDDING_MODEL,
            embedding_dims=FIXED_EMBEDDING_DIMS,
            verified=False,  # Must be verified independently before live activation
        )
    if route_id == "anthropic_byok":
        return RouteCapabilities(
            route_id="anthropic_byok",
            supports_reply=True,
            supports_tools=True,
            supports_structured_output=True,
            supports_embedding=False,
            supports_streaming=True,
            verified=True,
        )
    if route_id == "direct_google":
        return RouteCapabilities(
            route_id="direct_google",
            supports_reply=True,
            supports_tools=True,
            supports_structured_output=True,
            supports_embedding=True,
            supports_streaming=True,
            embedding_model_id=FIXED_EMBEDDING_MODEL,
            embedding_dims=FIXED_EMBEDDING_DIMS,
            verified=True,
        )
    if route_id == "direct_anthropic":
        return RouteCapabilities(
            route_id="direct_anthropic",
            supports_reply=True,
            supports_tools=True,
            supports_structured_output=True,
            supports_embedding=False,
            supports_streaming=True,
            verified=True,
        )
    raise AdapterCapabilityError(f"Unsupported route_id: {route_id!r}")


def _extract_payer_is_byok(response: AdapterRawResponse, payload: dict[str, Any]) -> bool | None:
    payload_is_byok: bool | None = None
    usage = payload.get("usage")
    if isinstance(usage, dict) and isinstance(usage.get("is_byok"), bool):
        payload_is_byok = usage["is_byok"]
    elif isinstance(payload.get("is_byok"), bool):
        payload_is_byok = payload["is_byok"]

    hint_is_byok: bool | None = None
    if response.payer_owner_type == "customer_byok":
        hint_is_byok = True
    elif response.payer_owner_type == "anril_managed":
        hint_is_byok = False

    if hint_is_byok is not None and payload_is_byok is not None and hint_is_byok != payload_is_byok:
        raise PayerMismatchError("Conflicting payer metadata between transport hint and usage.is_byok")

    if payload_is_byok is not None:
        return payload_is_byok
    return hint_is_byok


def _extract_cached_input_tokens(raw_usage: dict[str, Any]) -> int:
    ptd = raw_usage.get("prompt_tokens_details")
    candidates = (
        ptd.get("cached_tokens") if isinstance(ptd, dict) else None,
        raw_usage.get("cached_tokens"),
        raw_usage.get("cached_content_token_count"),
        raw_usage.get("cache_read_input_tokens"),
    )
    for val in candidates:
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            return val
    return 0


def _extract_usage_report(
    payload: dict[str, Any],
    *,
    expected_funding_source: FundingSourceId,
    fx_rule: FxConversionRule | None = None,
    is_byok: bool | None = None,
) -> UsageReport:
    raw_usage = payload.get("usage")
    if not isinstance(raw_usage, dict):
        raise MissingUsageError("Missing usage object in HTTP 200 response")
    if "error" in raw_usage and raw_usage["error"] is not None:
        has_charge = _payload_has_nonzero_cost(payload)
        raise EmbeddedErrorResponse("embedded_error_in_usage", http_status=200, has_charge=has_charge)

    clean, err = sanitize_usage(raw_usage)
    if err is not None or clean is None:
        raise MissingUsageError(err or "invalid_usage")

    fx = fx_rule or FxConversionRule()

    def _to_pico_opt(val: Any) -> int | None:
        if val is None:
            return None
        try:
            return fx.convert_to_pico(val) if fx.currency != "USD" else usd_to_pico_ceil(val)
        except Exception as exc:
            raise MissingUsageError("invalid_cost_value") from exc

    cost_raw = raw_usage.get("cost")
    if cost_raw is None:
        cost_raw = raw_usage.get("cost_usd", raw_usage.get("actual_usd"))
    gateway_fee_raw = raw_usage.get("gateway_fee_usd")
    upstream_raw = raw_usage.get("upstream_inference_cost")
    if upstream_raw is None and isinstance(raw_usage.get("cost_details"), dict):
        upstream_raw = raw_usage["cost_details"].get("upstream_inference_cost")
    cache_raw = raw_usage.get("cache_cost_usd")

    cost_pico = _to_pico_opt(cost_raw)
    gateway_fee_pico = _to_pico_opt(gateway_fee_raw) or 0
    upstream_pico = _to_pico_opt(upstream_raw)
    cache_pico = _to_pico_opt(cache_raw) or 0
    cached_tokens = _extract_cached_input_tokens(raw_usage)

    if expected_funding_source == "customer_byok":
        if upstream_pico is None:
            # Allow explicit cost when upstream cost isn't split separately.
            if cost_pico is None:
                raise MissingUsageError("missing_cost_for_byok")
            upstream_pico = cost_pico
        total_pico = upstream_pico + gateway_fee_pico
        return UsageReport(
            total_cost_pico=total_pico,
            upstream_byok_cost_pico=upstream_pico,
            gateway_fee_pico=gateway_fee_pico,
            cache_cost_pico=cache_pico,
            sanitized_usage=clean,
            cached_input_tokens=cached_tokens,
            is_byok=is_byok,
        )

    if cost_pico is None:
        raise MissingUsageError("missing_cost")
    return UsageReport(
        total_cost_pico=cost_pico + gateway_fee_pico,
        upstream_byok_cost_pico=0,
        gateway_fee_pico=gateway_fee_pico,
        cache_cost_pico=cache_pico,
        sanitized_usage=clean,
        cached_input_tokens=cached_tokens,
        is_byok=is_byok,
    )


def _payload_has_nonzero_cost(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return False
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return False
    for k in ("cost", "cost_usd", "actual_usd", "upstream_inference_cost", "gateway_fee_usd"):
        v = usage.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0:
            return True
    return False


def _confirmed_free_429(payload: dict[str, Any] | None) -> bool:
    """Only an explicit zero receipt permits release and fallback."""
    if not isinstance(payload, dict) or payload.get("error") is not None:
        return False
    usage = payload.get("usage")
    if not isinstance(usage, dict) or usage.get("error") is not None or "cost" not in usage:
        return False
    details = usage.get("cost_details", {})
    if not isinstance(details, dict):
        return False
    charges = [v for k, v in usage.items() if k != "cost_details" and
               ("cost" in k or k.endswith("_usd"))]
    charges.extend(details.values())
    return all(type(v) in (int, float) and v == 0 for v in charges)


class ProviderAdapter:
    """Base offline-safe unified adapter for one route."""

    def __init__(
        self,
        *,
        route_id: RouteId,
        provider: str,
        capabilities: RouteCapabilities | None = None,
        transport: AdapterTransport | None = None,
    ) -> None:
        self.route_id: RouteId = route_id
        self.provider: str = provider
        self.capabilities: RouteCapabilities = capabilities or _default_capabilities(route_id)
        self._transport = transport

    def build_request(
        self,
        *,
        model_id: str,
        role: AdapterRole,
        payload: dict[str, Any],
        api_key: str,
        expected_funding_source: FundingSourceId,
        stream: bool = False,
        request_id: str = "",
    ) -> AdapterRequest:
        self.capabilities.validate_role(role, stream=stream, model_id=model_id)
        body = dict(payload)

        # Hard invariant: GPT-6 Luna MUST ALWAYS use service_tier="default", NEVER "flex",
        # and minimal thinking when acting as writer so reasoning never crowds out memories.
        enforce_luna_wire_policy(model_id, role, body)

        body["model"] = model_id
        if stream:
            body["stream"] = True

        self._apply_route_policy(body, role=role, expected_funding_source=expected_funding_source)
        return AdapterRequest(
            route_id=self.route_id,
            provider=self.provider,
            model_id=model_id,
            role=role,
            expected_funding_source=expected_funding_source,
            body=body,
            api_key=api_key,
            stream=stream,
            request_id=request_id,
        )

    def _apply_route_policy(
        self,
        body: dict[str, Any],
        *,
        role: AdapterRole,
        expected_funding_source: FundingSourceId,
    ) -> None:
        """Override in subclasses to enforce route-specific isolation and safety headers/body."""

    def dispatch(
        self,
        request: AdapterRequest,
        *,
        fx_rule: FxConversionRule | None = None,
    ) -> AdapterResult:
        if self._transport is None:
            raise OfflineTransportError(
                f"No transport configured for route={self.route_id!r}; live network calls are disabled"
            )
        try:
            raw = self._transport(request)
        except Exception:
            request_diagnostics.record_usage(request.role, None)
            raise
        payload = raw.payload if isinstance(raw, AdapterRawResponse) else None
        reported = payload.get("usage") if isinstance(payload, dict) else None
        usage_fields = reported if isinstance(reported, dict) else {}
        if request.role == "embedding":
            tokens = next((usage_fields[k] for k in ("embedding_tokens", "total_tokens", "prompt_tokens")
                           if k in usage_fields), None)
            request_diagnostics.record_usage("embedding", tokens)
        else:
            input_count = usage_fields.get("prompt_tokens", usage_fields.get("input_tokens"))
            output_count = usage_fields.get("completion_tokens", usage_fields.get("output_tokens"))
            if "prompt_token_count" in usage_fields:
                input_count = usage_fields["prompt_token_count"]
                candidates = usage_fields.get("candidates_token_count")
                thoughts = usage_fields.get("thoughts_tokens", 0)
                total = usage_fields.get("total_tokens")
                if type(candidates) is int and type(thoughts) is int and min(candidates, thoughts) >= 0:
                    output_count = candidates + thoughts
                elif candidates is None and type(total) is int and type(input_count) is int:
                    output_count = total - input_count
            request_diagnostics.record_usage(request.role, input_count, output_count)
        if not isinstance(raw, AdapterRawResponse):
            raise MissingUsageError("malformed_transport_response")

        payload = raw.payload
        embedded_error = isinstance(payload, dict) and payload.get("error") is not None

        if raw.http_status == 429:
            has_charge = not _confirmed_free_429(payload)
            raise RateLimitedError(
                "http_429",
                http_status=429,
                has_charge=has_charge,
                embedded_error=embedded_error,
            )

        if raw.http_status != 200:
            raise ProviderHttpError(raw.http_status)

        if not isinstance(payload, dict):
            raise MissingUsageError("malformed_payload")

        if embedded_error:
            raise EmbeddedErrorResponse(
                "http_200_embedded_error",
                http_status=200,
                has_charge=_payload_has_nonzero_cost(payload),
            )

        # 1. Strict model verification (no silent substitution).
        returned_model = payload.get("model")
        if not isinstance(returned_model, str) or returned_model != request.model_id:
            raise ModelMismatchError(
                f"Model mismatch on route={self.route_id!r}: expected={request.model_id!r} got={returned_model!r}"
            )

        # 2. Check usage object presence before strict payer check so missing-usage reports accurately.
        if (
            not isinstance(payload.get("usage"), dict)
            and raw.payer_owner_type is None
            and not isinstance(payload.get("is_byok"), bool)
        ):
            raise MissingUsageError("Missing usage object in HTTP 200 response")

        # 3. Strict payer/funding verification (blocks wrong or unverifiable payer).
        is_byok = _extract_payer_is_byok(raw, payload)
        if request.expected_funding_source == "customer_byok":
            if is_byok is not True:
                raise PayerMismatchError(
                    f"Payer mismatch on route={self.route_id!r}: expected customer_byok (is_byok=True)"
                )
        elif request.expected_funding_source == "anril_managed":
            if self.provider == "openrouter":
                if is_byok is not False:
                    raise PayerMismatchError(
                        f"Payer mismatch on route={self.route_id!r}: expected anril_managed (explicit is_byok=False)"
                    )
            elif is_byok is True:
                raise PayerMismatchError(
                    f"Payer mismatch on route={self.route_id!r}: expected anril_managed (is_byok=False)"
                )

        # 3. Role-specific output validation.
        output = self._extract_output(payload, role=request.role)
        if request.stream and request.role in ("reply", "small_talk") and not isinstance(output, str):
            raise MissingUsageError("invalid_streaming_reply")

        # 4. Usage extraction & strict validation.
        usage = _extract_usage_report(
            payload,
            expected_funding_source=request.expected_funding_source,
            fx_rule=fx_rule,
            is_byok=is_byok,
        )

        upstream_provider = raw.upstream_provider
        if upstream_provider is None and isinstance(payload.get("upstream_provider"), str):
            upstream_provider = payload["upstream_provider"]

        return AdapterResult(
            route_id=self.route_id,
            model_id=returned_model,
            role=request.role,
            funding_source=request.expected_funding_source,
            output=output,
            usage=usage,
            http_status=200,
            streamed=request.stream,
            cached_input_tokens=usage.cached_input_tokens,
            upstream_provider=upstream_provider,
            is_byok=is_byok,
            raw_usage=dict(usage.sanitized_usage),
            text=payload["content"] if isinstance(payload.get("content"), str) else None,
            finish_reason=payload["finish_reason"] if isinstance(payload.get("finish_reason"), str) else None,
        )

    def _extract_output(self, payload: dict[str, Any], *, role: AdapterRole) -> Any:
        if role == "embedding":
            vec = payload.get("embedding")
            if not isinstance(vec, list) or len(vec) != FIXED_EMBEDDING_DIMS:
                raise AdapterCapabilityError(
                    f"Embedding output must be a {FIXED_EMBEDDING_DIMS}-dim vector"
                )
            for v in vec:
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                    raise MissingUsageError("invalid_embedding_vector")
            return vec
        if role == "tools":
            if "tool_calls" in payload:
                return payload["tool_calls"]
            if isinstance(payload.get("content"), str) and payload["content"].strip():
                return []   # answered in words instead of calling a tool
            raise MissingUsageError("missing_tool_calls")
        if role == "writer":
            if "structured" in payload:
                return payload["structured"]
            if "content" in payload:
                return payload["content"]
            raise MissingUsageError("missing_writer_output")
        if "content" not in payload:
            raise MissingUsageError("missing_reply_content")
        return payload["content"]


class OpenRouterAdapter(ProviderAdapter):
    """Adapter for ``openrouter``, ``openrouter_standard``, ``google_byok``, ``anthropic_byok``."""

    def __init__(
        self,
        *,
        route_id: Literal["openrouter", "openrouter_standard", "google_byok", "anthropic_byok"] = "openrouter",
        capabilities: RouteCapabilities | None = None,
        transport: AdapterTransport | None = None,
    ) -> None:
        super().__init__(
            route_id=route_id,
            provider="openrouter",
            capabilities=capabilities,
            transport=transport,
        )

    def _apply_route_policy(
        self,
        body: dict[str, Any],
        *,
        role: AdapterRole,
        expected_funding_source: FundingSourceId,
    ) -> None:
        provider_cfg = dict(body.get("provider") or {})
        # Hard guard: disable shared-capacity automatic fallbacks and data collection.
        provider_cfg["allow_fallbacks"] = False
        provider_cfg["data_collection"] = "deny"

        if self.route_id == "google_byok":
            provider_cfg["only"] = ["google"]
        elif self.route_id == "anthropic_byok":
            provider_cfg["only"] = ["anthropic"]
        elif self.route_id == "openrouter_standard" and body.get("model") == LUNA_MODEL_ID:
            provider_cfg["only"] = ["openai"]

        body["provider"] = provider_cfg
        body["expected_funding_source"] = expected_funding_source


class DirectGoogleAdapter(ProviderAdapter):
    """Admin-selectable direct Google Gemini API adapter."""

    def __init__(
        self,
        *,
        capabilities: RouteCapabilities | None = None,
        transport: AdapterTransport | None = None,
    ) -> None:
        super().__init__(
            route_id="direct_google",
            provider="google",
            capabilities=capabilities,
            transport=transport,
        )

    def _apply_route_policy(
        self,
        body: dict[str, Any],
        *,
        role: AdapterRole,
        expected_funding_source: FundingSourceId,
    ) -> None:
        body["allow_fallbacks"] = False
        body["data_collection"] = "deny"
        body["expected_funding_source"] = expected_funding_source


class DirectAnthropicAdapter(ProviderAdapter):
    """Admin-selectable direct Anthropic API adapter."""

    def __init__(
        self,
        *,
        capabilities: RouteCapabilities | None = None,
        transport: AdapterTransport | None = None,
    ) -> None:
        super().__init__(
            route_id="direct_anthropic",
            provider="anthropic",
            capabilities=capabilities,
            transport=transport,
        )

    def _apply_route_policy(
        self,
        body: dict[str, Any],
        *,
        role: AdapterRole,
        expected_funding_source: FundingSourceId,
    ) -> None:
        body["allow_fallbacks"] = False
        body["data_collection"] = "deny"
        body["expected_funding_source"] = expected_funding_source


def build_default_adapters(
    transports: dict[RouteId, AdapterTransport] | None = None,
    capabilities_overrides: dict[RouteId, RouteCapabilities] | None = None,
) -> dict[RouteId, ProviderAdapter]:
    """Construct the full set of offline Release B route adapters."""
    tr = transports or {}
    caps = capabilities_overrides or {}
    return {
        "openrouter": OpenRouterAdapter(
            route_id="openrouter",
            capabilities=caps.get("openrouter"),
            transport=tr.get("openrouter"),
        ),
        "openrouter_standard": OpenRouterAdapter(
            route_id="openrouter_standard",
            capabilities=caps.get("openrouter_standard"),
            transport=tr.get("openrouter_standard"),
        ),
        "google_byok": OpenRouterAdapter(
            route_id="google_byok",
            capabilities=caps.get("google_byok"),
            transport=tr.get("google_byok"),
        ),
        "anthropic_byok": OpenRouterAdapter(
            route_id="anthropic_byok",
            capabilities=caps.get("anthropic_byok"),
            transport=tr.get("anthropic_byok"),
        ),
        "direct_google": DirectGoogleAdapter(
            capabilities=caps.get("direct_google"),
            transport=tr.get("direct_google"),
        ),
        "direct_anthropic": DirectAnthropicAdapter(
            capabilities=caps.get("direct_anthropic"),
            transport=tr.get("direct_anthropic"),
        ),
    }


def build_http_adapters(
    transport_overrides: dict[str, Any] | None = None,
    *,
    timeout: float = 60.0,
    cost_estimators: dict[str, Any] | None = None,
    capabilities_overrides: dict[RouteId, RouteCapabilities] | None = None,
) -> dict[RouteId, ProviderAdapter]:
    """Construct the 6 Release B route adapters wired to real httpx HTTP transports."""
    from .transports import build_http_adapters as _build_http_adapters

    return _build_http_adapters(
        transport_overrides=transport_overrides,
        timeout=timeout,
        cost_estimators=cost_estimators,
        capabilities_overrides=capabilities_overrides,
    )
