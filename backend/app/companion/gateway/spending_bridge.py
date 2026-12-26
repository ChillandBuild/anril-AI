"""Release B Spending Bridge — single interface connecting every paid AI operation to SpendingLedger.

Covers all Release B paid operations:
  reply, small_talk, tools, writer, specialist_writer, embedding, re_embedding,
  retry, fallback, background_job, migration_embed, migration_write.

Key invariants:
- Fail-closed conservative reservation cost estimator (never invents prices or defaults to $0).
- Duplicate-dispatch prevention on resume: idempotency_key bound strictly to
  (tenant_id, agent_id, operation_kind, request_id, attempt).
- Strict numeric validation rejecting NaN, Inf, negative, bool, and malformed usage values;
  invalid post-dispatch usage holds the reservation as ``unresolved`` rather than releasing.
- Daily, monthly, global, separate bounded emergency allowance, and credit fallback cap enforcement.
- Records model_id, route_id, owner_type, funding_source, provider, cached_input_tokens,
  upstream_byok_cost_pico, gateway_fee_pico, cache_cost_pico, and batch_key.
- Deduplicated threshold alert hook that never blocks ledger safety or leaks secrets.
- Explicit ``is_legacy_exempt()`` guard so legacy Gemini-only Companion operations are never
  accidentally redirected to Release B funding.
- ``validate_production_ledger_path()`` refuses ``:memory:`` and non-persistent paths in production.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from .. import config_catalog as catalog
from ..agent_config import UNITS_PER_USD
from .alerts import AlertDispatcher, AlertSink
from .ledger import (
    FUNDING_SOURCES,
    OPERATION_KINDS,
    ROLES,
    BudgetNotConfiguredError,
    FxConversionRule,
    LedgerError,
    LedgerReservation,
    LedgerValidationError,
    SettlementResult,
    SpendingLedger,
)

logger = logging.getLogger(__name__)

PAID_OPERATION_KINDS: frozenset[str] = OPERATION_KINDS

_OP_TO_LEDGER_ROLE: dict[str, Literal["reply", "writer", "embedding", "small_talk"]] = {
    "reply": "reply",
    "tools": "reply",
    "retry": "reply",
    "fallback": "reply",
    "background_job": "reply",
    "auxiliary": "reply",           # chat-model auxiliary calls; their embeddings pass ledger_role="embedding"
    "small_talk": "small_talk",
    "writer": "writer",
    "specialist_writer": "writer",
    "migration_write": "writer",
    "embedding": "embedding",
    "re_embedding": "embedding",
    "migration_embed": "embedding",
}

_TOKENS_PER_MILLION = Decimal("1000000")
_SAFE_PART_RE = re.compile(r"^[A-Za-z0-9_.:/@-]{1,180}$")
_PROD_ENVS = frozenset({"prod", "production"})
_POSTGRES_SCHEMES = ("postgresql://", "postgres://")
_LEGACY_ENGINES = frozenset({"card"})
_RELEASE_B_ENGINES = frozenset({"mem0_oss"})
_MAX_IDEM_LEN = 180


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class UnpricedModelError(LedgerError):
    """Model pricing is missing, unknown, or unverified — fails closed."""


class LegacyExemptError(LedgerError):
    """Legacy Gemini-only Companion operation must not be routed through Release B funding."""


class DuplicateDispatchOnResumeError(LedgerError):
    """Idempotency key already exists for (tenant_id, agent_id, operation_kind, request_id, attempt)."""

    def __init__(self, message: str, *, reservation_id: str, idempotency_key: str) -> None:
        super().__init__(message)
        self.reservation_id = reservation_id
        self.idempotency_key = idempotency_key


class LedgerPersistenceError(LedgerError, ValueError):
    """Ledger path is unsafe or non-persistent for the target runtime environment."""


class BridgePolicyError(LedgerError, ValueError):
    """Invalid or contradictory policy/exemption/role configuration passed to SpendingBridge."""


class BridgePermissionError(LedgerError, PermissionError):
    """Caller lacks required permission for an admin-only bridge operation."""


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelPricing:
    """Verified/explicit USD per-1M-token reference pricing for reservation estimation."""

    input_usd_per_1m: Decimal | int | float
    output_usd_per_1m: Decimal | int | float
    verified: bool = True
    source: str = "admin_injected"


@dataclass(frozen=True)
class BudgetCheckResult:
    """Non-mutating pre-flight budget check result."""

    allowed: bool
    reason: str | None
    allowance_bucket: Literal["ordinary", "emergency"] | None
    remaining_daily_pico: int | None
    remaining_monthly_pico: int | None
    remaining_global_pico: int | None
    remaining_emergency_pico: int | None
    remaining_credit_fallback_pico: int | None
    unresolved_exposure_pico: int
    unresolved_count: int
    halted: bool


# ---------------------------------------------------------------------------
# Standalone guards & helpers
# ---------------------------------------------------------------------------


def is_legacy_exempt(
    *,
    engine: str | None = None,
    mode: str | None = None,
    config_present: bool | None = None,
) -> bool:
    """Return True strictly for legacy Gemini-only Companion operations.

    Never redirects legacy ``card`` / ``legacy_pinned`` agents to Release B funding,
    and never accidentally exempts Release B (``mem0_oss``) or unknown callers (retired engine names are unknown).
    """
    if engine is not None and not isinstance(engine, str):
        raise BridgePolicyError("engine must be a string or None")
    if mode is not None and not isinstance(mode, str):
        raise BridgePolicyError("mode must be a string or None")
    if config_present is not None and not isinstance(config_present, bool):
        raise BridgePolicyError("config_present must be a bool or None")

    # Detect contradictions explicitly instead of silently picking a funding path.
    if engine in _RELEASE_B_ENGINES and (mode == "legacy_pinned" or config_present is False):
        raise BridgePolicyError(
            f"Contradictory legacy flags for Release B engine={engine!r} "
            f"(mode={mode!r}, config_present={config_present!r})"
        )
    if engine in _LEGACY_ENGINES and (mode == "release_b" or config_present is True):
        raise BridgePolicyError(
            f"Contradictory Release B flags for legacy engine={engine!r} "
            f"(mode={mode!r}, config_present={config_present!r})"
        )

    if mode == "legacy_pinned":
        return True
    if engine in _LEGACY_ENGINES:
        return True
    if config_present is False and mode != "release_b" and engine not in _RELEASE_B_ENGINES:
        return True
    return False


def validate_production_ledger_path(
    path: str | Path | None,
    env: str | None = None,
    *,
    backend: str | None = None,
) -> str | Path:
    """Refuse ``:memory:`` and non-persistent paths in production.

    In non-production environments, ``:memory:`` logs a warning and returns ``":memory:"``.
    In production (``prod`` / ``production``), requires either an explicit Postgres backend/DSN
    or an absolute persistent filesystem path.
    """
    resolved_env = (
        env
        if env is not None
        else (
            os.environ.get("ANRIL_ENV")
            or os.environ.get("ENV")
            or os.environ.get("ENVIRONMENT")
            or "development"
        )
    ).strip().casefold()
    is_prod = resolved_env in _PROD_ENVS

    if backend is not None:
        b_norm = backend.strip().casefold()
        if b_norm == "postgres":
            if path is None:
                return "postgres"
            raw_dsn = str(path).strip()
            if not raw_dsn:
                raise LedgerPersistenceError("Postgres backend requires a non-empty DSN or explicit backend selection")
            if raw_dsn.lower().startswith(_POSTGRES_SCHEMES):
                return "postgres"
            raise LedgerPersistenceError("Invalid Postgres DSN scheme for spending ledger")
        if b_norm not in ("sqlite", ""):
            raise LedgerPersistenceError(f"Unsupported ledger backend: {backend!r}")

    if path is None:
        if is_prod:
            raise LedgerPersistenceError("Production spending ledger path is required (fail closed)")
        raise LedgerPersistenceError("Ledger path cannot be None")

    raw = str(path).strip()
    if not raw:
        raise LedgerPersistenceError("Ledger path cannot be empty")

    raw_lower = raw.casefold()
    if raw_lower.startswith(_POSTGRES_SCHEMES):
        return "postgres"

    is_memory = raw_lower == ":memory:" or "mode=memory" in raw_lower
    if is_memory:
        if is_prod:
            raise LedgerPersistenceError(
                "Refusing ':memory:' spending ledger in production; configure a persistent disk path or Postgres backend"
            )
        logger.warning("SpendingLedger configured with non-persistent ':memory:' path in env=%r", resolved_env)
        return ":memory:"

    p = Path(raw)
    if is_prod and not p.is_absolute():
        raise LedgerPersistenceError(
            "Production spending ledger requires an absolute persistent filesystem path or Postgres backend"
        )
    return p


def build_idempotency_key(
    *,
    tenant_id: str,
    agent_id: str,
    operation_kind: str,
    request_id: str,
    attempt: int = 1,
) -> str:
    """Bind idempotency key strictly to (tenant_id, agent_id, operation_kind, request_id, attempt)."""
    for label, val in (
        ("tenant_id", tenant_id),
        ("agent_id", agent_id),
        ("request_id", request_id),
    ):
        if not isinstance(val, str) or not _SAFE_PART_RE.match(val):
            raise LedgerValidationError(f"Invalid {label} for idempotency key")
    if operation_kind not in PAID_OPERATION_KINDS:
        raise LedgerValidationError(f"Unsupported operation_kind: {operation_kind!r}")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise LedgerValidationError("attempt must be an integer >= 1")

    canonical = f"rb:{tenant_id}:{agent_id}:{operation_kind}:{request_id}:a{attempt}"
    if len(canonical) <= _MAX_IDEM_LEN and _SAFE_PART_RE.match(canonical):
        return canonical
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"rbh:{digest}"


def _to_finite_non_neg_decimal(value: Any, field_name: str, *, allow_zero: bool = True) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise UnpricedModelError(f"{field_name} must be a finite numeric value")
    if isinstance(value, float) and not math.isfinite(value):
        raise UnpricedModelError(f"{field_name} must be finite")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise UnpricedModelError(f"{field_name} is not a valid decimal") from exc
    if not dec.is_finite() or dec < 0 or (not allow_zero and dec == 0):
        raise UnpricedModelError(f"{field_name} must be finite and {'>= 0' if allow_zero else '> 0'}")
    return dec


def _validate_strict_non_neg_int(value: Any, field_name: str, *, allow_none: bool = False) -> int | None:
    if value is None:
        if allow_none:
            return None
        raise LedgerValidationError(f"{field_name} is required")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LedgerValidationError(f"{field_name} must be a non-negative integer")
    return value


def _extract_cached_input_tokens(usage: Any) -> int:
    """Safely extract cached_input_tokens from already-validated usage dict."""
    if not isinstance(usage, dict):
        return 0
    for key in ("cached_input_tokens", "cached_tokens", "cached_content_token_count"):
        if key in usage:
            val = usage[key]
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                return val
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        for key in ("cached_tokens", "cached_input_tokens"):
            if key in details:
                val = details[key]
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    return val
    return 0


def _infer_ledger_role(
    operation_kind: str,
    override: str | None = None,
) -> Literal["reply", "writer", "embedding", "small_talk"]:
    if override is not None:
        if override not in ROLES:
            raise LedgerValidationError(f"Invalid ledger_role: {override!r}")
        return override  # type: ignore[return-value]
    return _OP_TO_LEDGER_ROLE[operation_kind]


def estimate_max_cost_pico(
    model_id: str,
    max_input_tokens: int,
    max_output_tokens: int,
    role: str,
    *,
    pricing_table: Mapping[str, ModelPricing] | None = None,
    allow_unverified_catalog_ref: bool = True,
    safety_margin: Decimal | int | float = Decimal("1.0"),
) -> int:
    """Fail-closed conservative upper-bound reservation estimator in integer picodollars.

    Reads ONLY explicit admin-injected ``pricing_table`` or ``config_catalog`` reference pricing.
    Raises ``UnpricedModelError`` if model pricing is missing, unknown, or unverified when disallowed.
    Never invents prices or defaults to $0.
    """
    if not isinstance(model_id, str) or not model_id.strip():
        raise UnpricedModelError("model_id is required for cost estimation")
    if role not in PAID_OPERATION_KINDS and role not in ROLES:
        raise LedgerValidationError(f"Invalid role/operation_kind: {role!r}")
    if isinstance(max_input_tokens, bool) or not isinstance(max_input_tokens, int) or max_input_tokens < 0:
        raise LedgerValidationError("max_input_tokens must be a non-negative integer")
    if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int) or max_output_tokens < 0:
        raise LedgerValidationError("max_output_tokens must be a non-negative integer")

    margin = _to_finite_non_neg_decimal(safety_margin, "safety_margin", allow_zero=False)
    if margin < Decimal("1"):
        raise LedgerValidationError("safety_margin must be >= 1.0")

    is_embedding = role in ("embedding", "re_embedding", "migration_embed")

    in_rate: Decimal
    out_rate: Decimal

    if pricing_table is not None and model_id in pricing_table:
        entry = pricing_table[model_id]
        if not isinstance(entry, ModelPricing):
            raise UnpricedModelError(f"Invalid pricing entry for model {model_id!r}")
        if not entry.verified:
            raise UnpricedModelError(f"Pricing for model {model_id!r} is marked unverified")
        in_rate = _to_finite_non_neg_decimal(entry.input_usd_per_1m, "input_usd_per_1m", allow_zero=False)
        out_rate = _to_finite_non_neg_decimal(
            entry.output_usd_per_1m,
            "output_usd_per_1m",
            allow_zero=is_embedding,
        )
    else:
        cat_entry = catalog.find_model(model_id)
        if cat_entry is None:
            raise UnpricedModelError(f"No pricing found for unknown model {model_id!r}")
        if not allow_unverified_catalog_ref and not cat_entry.ref_price_verified:
            raise UnpricedModelError(
                f"Reference pricing for model {model_id!r} is not verified"
            )
        if cat_entry.ref_input_usd_per_1m is None:
            raise UnpricedModelError(f"Missing input reference price for model {model_id!r}")
        if not is_embedding and cat_entry.ref_output_usd_per_1m is None:
            raise UnpricedModelError(f"Missing output reference price for model {model_id!r}")
        # An estimate that reserves money: the higher of today's and any announced price.
        bound = catalog.price_bound(cat_entry) if cat_entry.ref_price_verified else None
        bound_in, bound_out = bound or (cat_entry.ref_input_usd_per_1m, cat_entry.ref_output_usd_per_1m)
        in_rate = _to_finite_non_neg_decimal(
            bound_in, "ref_input_usd_per_1m", allow_zero=False
        )
        out_rate = _to_finite_non_neg_decimal(
            0 if bound_out is None else bound_out,
            "ref_output_usd_per_1m",
            allow_zero=is_embedding,
        )

    input_usd = (Decimal(max_input_tokens) / _TOKENS_PER_MILLION) * in_rate
    output_usd = (Decimal(max_output_tokens) / _TOKENS_PER_MILLION) * out_rate
    total_pico = (input_usd + output_usd) * margin * Decimal(UNITS_PER_USD)
    return int(total_pico.to_integral_value(rounding=ROUND_CEILING))


# ---------------------------------------------------------------------------
# SpendingBridge
# ---------------------------------------------------------------------------


class SpendingBridge:
    """Single safe interface connecting all Release B paid AI operations to SpendingLedger."""

    def __init__(
        self,
        ledger: SpendingLedger,
        *,
        alerts: AlertDispatcher | None = None,
        alert_sink: AlertSink | None = None,
        pricing_table: Mapping[str, ModelPricing] | None = None,
        allow_unverified_catalog_ref: bool | None = None,
        env: str | None = None,
        default_thresholds_pct: Sequence[int] = (80, 95, 100),
        default_channels: Sequence[str] = (),
        safety_margin: Decimal | int | float = Decimal("1.0"),
    ) -> None:
        self._ledger = ledger
        if alerts is not None:
            self._alerts = alerts
        elif alert_sink is not None:
            self._alerts = AlertDispatcher(ledger, sink=alert_sink)
        else:
            self._alerts = AlertDispatcher(ledger)

        self._pricing_table: dict[str, ModelPricing] = dict(pricing_table) if pricing_table else {}
        resolved_env = (
            env
            if env is not None
            else (
                os.environ.get("ANRIL_ENV")
                or os.environ.get("ENV")
                or os.environ.get("ENVIRONMENT")
                or "development"
            )
        ).strip().casefold()
        self._is_prod = resolved_env in _PROD_ENVS
        if allow_unverified_catalog_ref is None:
            # Production fails closed unless catalog pricing is verified or explicitly injected.
            self._allow_unverified_catalog_ref = not self._is_prod
        else:
            self._allow_unverified_catalog_ref = bool(allow_unverified_catalog_ref)

        margin = _to_finite_non_neg_decimal(safety_margin, "safety_margin", allow_zero=False)
        if margin < Decimal("1"):
            raise LedgerValidationError("safety_margin must be >= 1.0")
        self._safety_margin = margin
        self._default_thresholds_pct = tuple(int(t) for t in default_thresholds_pct)
        self._default_channels = tuple(str(c) for c in default_channels)

    def _emit_alerts_safely(
        self,
        tenant_id: str,
        *,
        thresholds_pct: Sequence[int] | None = None,
        channels: Sequence[str] | None = None,
    ) -> None:
        try:
            self._alerts.evaluate_and_dispatch(
                tenant_id,
                thresholds_pct=self._default_thresholds_pct if thresholds_pct is None else thresholds_pct,
                channels=self._default_channels if channels is None else channels,
            )
        except Exception as exc:
            logger.warning("spending bridge alert dispatch suppressed (%s)", type(exc).__name__)

    def estimate_max_cost_pico(
        self,
        model_id: str,
        max_input_tokens: int,
        max_output_tokens: int,
        role: str,
    ) -> int:
        """Estimate conservative upper-bound reservation cost using verified/known pricing."""
        return estimate_max_cost_pico(
            model_id,
            max_input_tokens,
            max_output_tokens,
            role,
            pricing_table=self._pricing_table,
            allow_unverified_catalog_ref=self._allow_unverified_catalog_ref,
            safety_margin=self._safety_margin,
        )

    def check_budget_available(
        self,
        *,
        tenant_id: str,
        estimated_pico: int,
        allow_emergency: bool = False,
        is_credit_fallback: bool = False,
        at_ts: float | None = None,
    ) -> BudgetCheckResult:
        """Non-mutating pre-flight check against halt, unresolved holds, caps, emergency, and fallback."""
        est = _validate_strict_non_neg_int(estimated_pico, "estimated_pico", allow_none=False)
        assert est is not None
        if not isinstance(allow_emergency, bool):
            raise LedgerValidationError("allow_emergency must be a bool")
        if not isinstance(is_credit_fallback, bool):
            raise LedgerValidationError("is_credit_fallback must be a bool")

        snap = self._ledger.summary(tenant_id, at_ts=at_ts)
        rem_daily = snap["daily_remaining_pico"]
        rem_monthly = snap["monthly_remaining_pico"]
        rem_global = snap["tenant_global_remaining_pico"]
        rem_emerg = snap["emergency_remaining_pico"]
        rem_cfb = snap["credit_fallback_remaining_pico"]
        unres_pico = int(snap["unresolved_exposure_pico"])
        unres_count = int(snap["unresolved_count"])
        halted = bool(snap["halted"])
        halt_on_unresolved = bool(snap.get("halt_on_unresolved", True))

        def _deny(reason: str) -> BudgetCheckResult:
            return BudgetCheckResult(
                allowed=False,
                reason=reason,
                allowance_bucket=None,
                remaining_daily_pico=rem_daily,
                remaining_monthly_pico=rem_monthly,
                remaining_global_pico=rem_global,
                remaining_emergency_pico=rem_emerg,
                remaining_credit_fallback_pico=rem_cfb,
                unresolved_exposure_pico=unres_pico,
                unresolved_count=unres_count,
                halted=halted,
            )

        if halted:
            return _deny("unresolved_exposure" if snap.get("halt_reason") == "unresolved_billing" and unres_count > 0 else "ledger_halted")
        if halt_on_unresolved and unres_count > 0:
            return _deny("unresolved_exposure")
        sys_rem = snap["system_global_remaining_pico"]
        if sys_rem is not None and est > int(sys_rem):
            return _deny("system_global_cap_exceeded")
        if is_credit_fallback and snap["credit_fallback_limit_pico"] is not None and est > int(rem_cfb):
            return _deny("credit_fallback_limit_exceeded")

        ordinary_reason: str | None = None
        if rem_daily is not None and est > int(rem_daily):
            ordinary_reason = "daily_limit_exceeded"
        elif rem_monthly is not None and est > int(rem_monthly):
            ordinary_reason = "monthly_limit_exceeded"
        elif rem_global is not None and est > int(rem_global):
            ordinary_reason = "global_limit_exceeded"

        bucket: Literal["ordinary", "emergency"] = "ordinary"
        if ordinary_reason is not None:
            emerg_cap = int(snap["emergency_allowance_pico"])
            if not allow_emergency or emerg_cap <= 0:
                return _deny(ordinary_reason)
            if est > int(rem_emerg):
                return _deny("emergency_allowance_exceeded")
            bucket = "emergency"

        return BudgetCheckResult(
            allowed=True,
            reason=None,
            allowance_bucket=bucket,
            remaining_daily_pico=rem_daily,
            remaining_monthly_pico=rem_monthly,
            remaining_global_pico=rem_global,
            remaining_emergency_pico=rem_emerg,
            remaining_credit_fallback_pico=rem_cfb,
            unresolved_exposure_pico=unres_pico,
            unresolved_count=unres_count,
            halted=halted,
        )

    def reserve_before_dispatch(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        operation_kind: str,
        request_id: str,
        model_id: str,
        route_id: str,
        provider: str,
        funding_source: str,
        owner_type: str | None = None,
        attempt: int = 1,
        estimated_pico: int | None = None,
        max_input_tokens: int | None = None,
        max_output_tokens: int | None = None,
        ledger_role: str | None = None,
        worker_id: str | None = None,
        batch_key: str | None = None,
        allow_emergency: bool = False,
        is_credit_fallback: bool = False,
        fx_rule: FxConversionRule | None = None,
        engine: str | None = None,
        config_mode: str | None = None,
        config_present: bool | None = None,
        thresholds_pct: Sequence[int] | None = None,
        channels: Sequence[str] | None = None,
    ) -> LedgerReservation:
        """Atomically reserve funds before dispatching any Release B paid AI operation."""
        if is_legacy_exempt(engine=engine, mode=config_mode, config_present=config_present):
            raise LegacyExemptError(
                f"Operation for agent={agent_id!r} is legacy-exempt and must not use Release B funding"
            )
        if operation_kind not in PAID_OPERATION_KINDS:
            raise LedgerValidationError(f"Unsupported operation_kind: {operation_kind!r}")
        if funding_source not in FUNDING_SOURCES:
            raise LedgerValidationError(f"Invalid funding_source: {funding_source!r}")
        resolved_owner = funding_source if owner_type is None else owner_type
        if resolved_owner not in FUNDING_SOURCES:
            raise LedgerValidationError(f"Invalid owner_type: {resolved_owner!r}")

        idem_key = build_idempotency_key(
            tenant_id=tenant_id,
            agent_id=agent_id,
            operation_kind=operation_kind,
            request_id=request_id,
            attempt=attempt,
        )
        role = _infer_ledger_role(operation_kind, ledger_role)

        if estimated_pico is None:
            if max_input_tokens is None or max_output_tokens is None:
                raise UnpricedModelError(
                    "Either estimated_pico or both max_input_tokens and max_output_tokens are required"
                )
            est = self.estimate_max_cost_pico(model_id, max_input_tokens, max_output_tokens, operation_kind)
        else:
            est_val = _validate_strict_non_neg_int(estimated_pico, "estimated_pico", allow_none=False)
            assert est_val is not None
            est = est_val

        reservation = self._ledger.reserve(
            idempotency_key=idem_key,
            tenant_id=tenant_id,
            agent_id=agent_id,
            worker_id=worker_id,
            request_id=request_id,
            batch_key=batch_key,
            operation_kind=operation_kind,
            role=role,
            provider=provider,
            route_id=route_id,
            model_id=model_id,
            owner_type=resolved_owner,
            funding_source=funding_source,
            estimated_pico=est,
            is_credit_fallback=is_credit_fallback,
            allow_emergency=allow_emergency,
            fx_rule=fx_rule,
        )
        if reservation.already_existed:
            raise DuplicateDispatchOnResumeError(
                f"Duplicate dispatch blocked for reservation_id={reservation.reservation_id!r}",
                reservation_id=reservation.reservation_id,
                idempotency_key=idem_key,
            )
        self._emit_alerts_safely(tenant_id, thresholds_pct=thresholds_pct, channels=channels)
        return reservation

    def settle_from_usage(
        self,
        reservation_id: str,
        *,
        usage: Any = None,
        actual_pico: Any = None,
        upstream_byok_cost_pico: Any = 0,
        gateway_fee_pico: Any = 0,
        cache_cost_pico: Any = 0,
        cached_input_tokens: Any = None,
        http_status: Any = 200,
        embedded_error: bool = False,
        error_code: str | None = None,
        event_id: str | None = None,
        actor_id: str | None = None,
        thresholds_pct: Sequence[int] | None = None,
        channels: Sequence[str] | None = None,
    ) -> SettlementResult:
        """Settle strictly from validated numeric usage, or HOLD as ``unresolved`` on any invalid/malformed value."""
        def _hold(reason: str, status_val: int | None = None) -> SettlementResult:
            res = self._ledger.mark_unresolved(
                reservation_id,
                error_code=reason,
                http_status=status_val,
                event_id=event_id,
            )
            self._emit_alerts_safely(res.tenant_id, thresholds_pct=thresholds_pct, channels=channels)
            return res

        # Strict http_status check (never release or crash on malformed status).
        if isinstance(http_status, bool) or not isinstance(http_status, int):
            return _hold("invalid_http_status", None)

        if not isinstance(embedded_error, bool):
            return _hold("malformed_embedded_error_flag", http_status)

        # Strict numeric validation on every monetary/token argument: hold unresolved on failure.
        try:
            act_val = _validate_strict_non_neg_int(actual_pico, "actual_pico", allow_none=True)
            byok_val = _validate_strict_non_neg_int(upstream_byok_cost_pico, "upstream_byok_cost_pico", allow_none=False)
            fee_val = _validate_strict_non_neg_int(gateway_fee_pico, "gateway_fee_pico", allow_none=False)
            cache_val = _validate_strict_non_neg_int(cache_cost_pico, "cache_cost_pico", allow_none=False)
            cached_tok_val = _validate_strict_non_neg_int(cached_input_tokens, "cached_input_tokens", allow_none=True)
        except LedgerValidationError:
            return _hold("invalid_numeric_usage", http_status)

        if cached_tok_val is None:
            cached_tok_val = _extract_cached_input_tokens(usage)

        res = self._ledger.settle(
            reservation_id,
            usage=usage,
            actual_pico=act_val,
            cached_input_tokens=cached_tok_val,
            upstream_byok_cost_pico=byok_val or 0,
            gateway_fee_pico=fee_val or 0,
            cache_cost_pico=cache_val or 0,
            http_status=http_status,
            embedded_error=embedded_error,
            error_code=error_code,
            event_id=event_id,
            actor_id=actor_id,
        )
        self._emit_alerts_safely(res.tenant_id, thresholds_pct=thresholds_pct, channels=channels)
        return res

    def hold_uncertain(
        self,
        reservation_id: str,
        *,
        error_code: str = "unknown_billing",
        http_status: int | None = None,
        event_id: str | None = None,
        thresholds_pct: Sequence[int] | None = None,
        channels: Sequence[str] | None = None,
    ) -> SettlementResult:
        """Hold full reservation as ``unresolved`` (never resets at midnight)."""
        res = self._ledger.mark_unresolved(
            reservation_id,
            error_code=error_code,
            http_status=http_status,
            event_id=event_id,
        )
        self._emit_alerts_safely(res.tenant_id, thresholds_pct=thresholds_pct, channels=channels)
        return res

    def release_unbilled(
        self,
        reservation_id: str,
        *,
        mode: Literal["pre_dispatch_cancelled", "http_429_unbilled"] = "pre_dispatch_cancelled",
        http_status: int = 429,
        has_charge: bool = False,
        embedded_error: bool = False,
        reason_code: str = "pre_dispatch_cancelled",
        event_id: str | None = None,
        actor_id: str | None = None,
    ) -> SettlementResult:
        """Release strictly when never dispatched or confirmed unbilled HTTP 429 with zero charge."""
        if mode == "pre_dispatch_cancelled":
            return self._ledger.release_pre_dispatch_cancelled(
                reservation_id,
                reason_code=reason_code,
                event_id=event_id,
            )
        if mode == "http_429_unbilled":
            return self._ledger.release_unbilled_429(
                reservation_id,
                http_status=http_status,
                has_charge=has_charge,
                embedded_error=embedded_error,
                event_id=event_id,
                actor_id=actor_id,
            )
        raise LedgerValidationError(f"Unsupported release mode: {mode!r}")

    def reconcile_admin(
        self,
        reservation_id: str,
        *,
        action: Literal["accept_full", "reconcile_actual", "release_unbilled_429"],
        actor_id: str,
        reason_code: str,
        actor_role: str | None = None,
        actual_pico: int | None = None,
        upstream_byok_cost_pico: int = 0,
        gateway_fee_pico: int = 0,
        cache_cost_pico: int = 0,
        http_status: int | None = None,
        has_charge: bool = False,
        embedded_error: bool = False,
        event_id: str | None = None,
        thresholds_pct: Sequence[int] | None = None,
        channels: Sequence[str] | None = None,
    ) -> SettlementResult:
        """Admin-only idempotent reconciliation for unresolved reservations."""
        if actor_role is not None and actor_role != "system_admin":
            raise BridgePermissionError(
                f"reconcile_admin requires system_admin role, got {actor_role!r}"
            )
        _validate_strict_non_neg_int(actual_pico, "actual_pico", allow_none=True)
        _validate_strict_non_neg_int(upstream_byok_cost_pico, "upstream_byok_cost_pico", allow_none=False)
        _validate_strict_non_neg_int(gateway_fee_pico, "gateway_fee_pico", allow_none=False)
        _validate_strict_non_neg_int(cache_cost_pico, "cache_cost_pico", allow_none=False)
        if http_status is not None and (isinstance(http_status, bool) or not isinstance(http_status, int)):
            raise LedgerValidationError("http_status must be an integer or None")

        res = self._ledger.reconcile(
            reservation_id,
            action=action,
            actor_id=actor_id,
            reason_code=reason_code,
            actual_pico=actual_pico,
            upstream_byok_cost_pico=upstream_byok_cost_pico,
            gateway_fee_pico=gateway_fee_pico,
            cache_cost_pico=cache_cost_pico,
            http_status=http_status,
            has_charge=has_charge,
            embedded_error=embedded_error,
            event_id=event_id,
        )
        self._emit_alerts_safely(res.tenant_id, thresholds_pct=thresholds_pct, channels=channels)
        return res
