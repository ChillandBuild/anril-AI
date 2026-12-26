"""Shared spending guard wrapping the single persistent ``SpendLedger``.

Provides:
- Explicit, fresh ``RunApproval`` validation per run (never reuses prior approvals,
  rejects missing/empty/zero/non-finite/expired/disallowed-model approvals).
- Pre-dispatch reservation helpers for both writer and embedding calls.
- Strict post-dispatch settlement/uncertainty/rate-limit transitions:
  * confirmed HTTP 429 with zero charge -> ``release_rate_limited`` (``released_unbilled``)
  * any ambiguous, timeout, HTTP != 200, embedded error, mismatch, truncated,
    malformed-output, invalid-vector, or bad-usage outcome -> ``mark_uncertain``
    (keeps full reservation held; never releases!)
- Conservative picodollar-ceiling USD estimators (never invents pricing).
- Plaintext-free audit event log (IDs, states, amounts, reason codes only).

Performs NO network calls and creates NO second SQLite DB or second ledger.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any

from .registry import ModelSpec
from .spend_ledger import (
    GLOBAL_BUDGET_KEY,
    UNITS_PER_USD,
    BudgetCapError,
    InvalidRequestError,
    SettlementResult,
    SpendLedger,
    SpendLedgerError,
)

SAFETY_MARGIN = Decimal("1.1")
DEFAULT_MAX_APPROVAL_AGE_SECONDS = 86_400.0  # 24 hours
DEFAULT_FUTURE_SKEW_SECONDS = 60.0
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:/@-]{1,160}$")


class ApprovalRequiredError(SpendLedgerError):
    """Paid dispatch refused because no valid fresh RunApproval authorizes it."""


# ---------------------------------------------------------------------------
# Numeric & timestamp helpers
# ---------------------------------------------------------------------------


def ceil_usd(value: float | int | Decimal) -> float:
    """Validate finite non-negative USD amount and round UP to picodollars."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise InvalidRequestError("USD amount must be a finite non-negative number")
    if isinstance(value, float) and not math.isfinite(value):
        raise InvalidRequestError("USD amount must be finite")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise InvalidRequestError("USD amount is not a valid decimal") from exc
    if not dec.is_finite() or dec < 0:
        raise InvalidRequestError("USD amount must be finite and non-negative")
    pico = int((dec * UNITS_PER_USD).to_integral_value(rounding=ROUND_CEILING))
    return float(Decimal(pico) / Decimal(UNITS_PER_USD))


def _parse_iso_ts(raw: Any, field_name: str) -> float:
    if not isinstance(raw, str) or not raw.strip():
        raise ApprovalRequiredError(f"{field_name} must be a non-empty ISO-8601 timestamp")
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ApprovalRequiredError(f"{field_name} is not a valid ISO-8601 timestamp") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _estimate_tokens_local(text: str) -> int:
    """Reserve by UTF-8 bytes plus framing, rather than average characters per token."""
    return len(text.encode("utf-8")) + 32


def estimate_writer_usd(
    spec: ModelSpec,
    messages: Sequence[dict[str, Any]],
    max_output_tokens: int | None = None,
) -> float | None:
    """Conservative upper-bound USD estimate for a writer call, or ``None`` if unpriced.

    Never invents pricing when ``spec.pricing`` lacks input or output rates.
    """
    in_rate = spec.pricing.input_usd_per_1m
    out_rate = spec.pricing.output_usd_per_1m
    if in_rate is None or out_rate is None:
        return None
    in_dec = _validate_rate(in_rate, "input_usd_per_1m")
    out_dec = _validate_rate(out_rate, "output_usd_per_1m")

    raw_out = max_output_tokens if max_output_tokens is not None else (spec.max_output_tokens or 800)
    if isinstance(raw_out, bool) or not isinstance(raw_out, int) or raw_out < 0:
        raise InvalidRequestError("max_output_tokens must be a non-negative int")

    serialized = json.dumps(list(messages), ensure_ascii=False, default=str)
    base_tokens = _estimate_tokens_local(serialized)
    in_tokens = int((Decimal(base_tokens) * SAFETY_MARGIN).to_integral_value(rounding=ROUND_CEILING)) + 1
    total = (Decimal(in_tokens) * in_dec + Decimal(raw_out) * out_dec) / Decimal(1_000_000)
    return ceil_usd(total)


def compute_writer_actual_usd(
    spec: ModelSpec,
    input_tokens: int,
    output_tokens: int,
) -> float | None:
    """Exact picodollar-ceiling USD cost from validated provider token counts."""
    in_rate = spec.pricing.input_usd_per_1m
    out_rate = spec.pricing.output_usd_per_1m
    if in_rate is None or out_rate is None:
        return None
    if isinstance(input_tokens, bool) or not isinstance(input_tokens, int) or input_tokens < 0:
        raise InvalidRequestError("input_tokens must be a non-negative int")
    if isinstance(output_tokens, bool) or not isinstance(output_tokens, int) or output_tokens < 0:
        raise InvalidRequestError("output_tokens must be a non-negative int")
    in_dec = _validate_rate(in_rate, "input_usd_per_1m")
    out_dec = _validate_rate(out_rate, "output_usd_per_1m")
    total = (Decimal(input_tokens) * in_dec + Decimal(output_tokens) * out_dec) / Decimal(1_000_000)
    return ceil_usd(total)


def estimate_embedding_usd(
    text: str,
    usd_per_1m_tokens: float | int | Decimal | None,
) -> float | None:
    """Conservative upper-bound USD estimate for an embedding call, or ``None`` if unpriced."""
    if usd_per_1m_tokens is None:
        return None
    rate_dec = _validate_rate(usd_per_1m_tokens, "usd_per_1m_tokens")
    tokens = estimate_embedding_tokens(text)
    total = (Decimal(tokens) * rate_dec) / Decimal(1_000_000)
    return ceil_usd(total)


def estimate_embedding_tokens(text: str) -> int:
    """Conservative token count for an embedding input."""
    base = _estimate_tokens_local(str(text or ""))
    return int((Decimal(base) * SAFETY_MARGIN).to_integral_value(rounding=ROUND_CEILING)) + 1


def _validate_rate(value: Any, field_name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise InvalidRequestError(f"{field_name} must be a finite non-negative number")
    if isinstance(value, float) and not math.isfinite(value):
        raise InvalidRequestError(f"{field_name} must be finite")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise InvalidRequestError(f"{field_name} is not a valid decimal") from exc
    if not dec.is_finite() or dec < 0:
        raise InvalidRequestError(f"{field_name} must be finite and non-negative")
    return dec


# ---------------------------------------------------------------------------
# RunApproval
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RunApproval:
    """Explicit fresh approval authorizing paid dispatch for a single run."""

    run_id: str
    approved_by: str
    budget_key: str
    max_usd: float
    approved_at: str
    allow_paid_dispatch: bool = False
    allowed_models: tuple[str, ...] = ()
    expires_at: str | None = None

    def validate(
        self,
        *,
        expected_budget_key: str,
        model_id: str,
        estimated_usd: float,
        now: float,
        max_age_seconds: float = DEFAULT_MAX_APPROVAL_AGE_SECONDS,
        expected_run_id: str | None = None,
    ) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ApprovalRequiredError("RunApproval.run_id must be a non-empty string")
        if not _IDENTIFIER_RE.match(self.run_id.strip()):
            raise ApprovalRequiredError("RunApproval.run_id contains invalid characters")
        if expected_run_id is not None and self.run_id != expected_run_id:
            raise ApprovalRequiredError(
                f"Stale or mismatched RunApproval.run_id {self.run_id!r} (expected {expected_run_id!r})"
            )
        if not isinstance(self.approved_by, str) or not self.approved_by.strip():
            raise ApprovalRequiredError("RunApproval.approved_by must be a non-empty string")
        if not isinstance(self.budget_key, str) or self.budget_key != expected_budget_key:
            raise ApprovalRequiredError(
                f"RunApproval.budget_key {self.budget_key!r} does not match guard budget_key {expected_budget_key!r}"
            )
        if isinstance(self.max_usd, bool) or not isinstance(self.max_usd, (int, float, Decimal)):
            raise ApprovalRequiredError("RunApproval.max_usd must be a finite positive number")
        if isinstance(self.max_usd, float) and not math.isfinite(self.max_usd):
            raise ApprovalRequiredError("RunApproval.max_usd must be finite")
        try:
            max_dec = Decimal(str(self.max_usd))
        except (InvalidOperation, ValueError) as exc:
            raise ApprovalRequiredError("RunApproval.max_usd is not a valid decimal") from exc
        if not max_dec.is_finite() or max_dec <= 0:
            raise ApprovalRequiredError("RunApproval.max_usd must be finite and positive")

        approved_ts = _parse_iso_ts(self.approved_at, "RunApproval.approved_at")
        if approved_ts - now > DEFAULT_FUTURE_SKEW_SECONDS:
            raise ApprovalRequiredError("RunApproval.approved_at is in the future")
        if self.expires_at is not None:
            expires_ts = _parse_iso_ts(self.expires_at, "RunApproval.expires_at")
            if now > expires_ts:
                raise ApprovalRequiredError("RunApproval has expired")
        elif now - approved_ts > max_age_seconds:
            raise ApprovalRequiredError("RunApproval has expired (exceeded max approval age)")

        if self.allow_paid_dispatch is not True:
            raise ApprovalRequiredError("RunApproval.allow_paid_dispatch must be True")

        if self.allowed_models:
            if not isinstance(self.allowed_models, tuple) or not all(
                isinstance(m, str) and m.strip() for m in self.allowed_models
            ):
                raise ApprovalRequiredError("RunApproval.allowed_models must be a tuple of non-empty model IDs")
            if model_id not in self.allowed_models:
                raise ApprovalRequiredError(f"Model {model_id!r} is not permitted by RunApproval.allowed_models")

        if Decimal(str(estimated_usd)) > max_dec:
            raise ApprovalRequiredError(
                f"Reservation {estimated_usd} USD exceeds RunApproval.max_usd ({self.max_usd} USD)"
            )


# ---------------------------------------------------------------------------
# SpendGuard
# ---------------------------------------------------------------------------


class SpendGuard:
    """Single shared spending guard delegating persistence to ``SpendLedger``."""

    def __init__(
        self,
        ledger: SpendLedger,
        *,
        budget_key: str = GLOBAL_BUDGET_KEY,
        approval: RunApproval | None = None,
        default_embed_usd_per_1m_tokens: float | None = None,
        expected_run_id: str | None = None,
        max_approval_age_seconds: float = DEFAULT_MAX_APPROVAL_AGE_SECONDS,
        clock=time.time,
    ) -> None:
        if not isinstance(ledger, SpendLedger):
            raise TypeError(f"SpendGuard requires a real SpendLedger instance, got {type(ledger).__name__}")
        if not isinstance(budget_key, str) or not _IDENTIFIER_RE.match(budget_key):
            raise InvalidRequestError(f"Invalid budget_key: {budget_key!r}")
        if default_embed_usd_per_1m_tokens is not None:
            _validate_rate(default_embed_usd_per_1m_tokens, "default_embed_usd_per_1m_tokens")
        if not isinstance(max_approval_age_seconds, (int, float)) or isinstance(max_approval_age_seconds, bool):
            raise InvalidRequestError("max_approval_age_seconds must be a positive finite number")
        if not math.isfinite(max_approval_age_seconds) or max_approval_age_seconds <= 0:
            raise InvalidRequestError("max_approval_age_seconds must be positive and finite")

        self.ledger = ledger
        self.budget_key = budget_key
        self.approval = approval
        self.default_embed_usd_per_1m_tokens = default_embed_usd_per_1m_tokens
        self.expected_run_id = expected_run_id
        self.max_approval_age_seconds = float(max_approval_age_seconds)
        self.clock = clock
        self._lock = threading.Lock()
        self.events: list[dict[str, Any]] = []  # IDs, states, amounts, reason codes only — never text

    def _audit(self, stage: str, **fields: Any) -> None:
        entry: dict[str, Any] = {
            "stage": stage,
            "at": float(self.clock()),
            "budget_key": self.budget_key,
        }
        if self.approval is not None:
            entry["run_id"] = self.approval.run_id
        entry.update(fields)
        with self._lock:
            self.events.append(entry)

    def _check_approval(self, *, model_id: str, estimated_usd: float | int | Decimal | None) -> float:
        if self.approval is None:
            raise ApprovalRequiredError("Missing RunApproval: explicit fresh approval is required before dispatch")
        if estimated_usd is None:
            raise InvalidRequestError("Unpriced call rejected: estimated_usd is required")
        est_val = ceil_usd(estimated_usd)
        self.approval.validate(
            expected_budget_key=self.budget_key,
            model_id=model_id,
            estimated_usd=est_val,
            now=float(self.clock()),
            max_age_seconds=self.max_approval_age_seconds,
            expected_run_id=self.expected_run_id,
        )
        # Also ensure cumulative committed + est_val stays within approval.max_usd when budget exists.
        try:
            snap = self.ledger.summary(self.budget_key)
        except BudgetCapError:
            # Let ledger.reserve raise the canonical BudgetCapError.
            return est_val
        committed = Decimal(str(snap["committed_usd"]))
        if committed + Decimal(str(est_val)) > Decimal(str(self.approval.max_usd)):
            raise ApprovalRequiredError(
                f"Committed {committed} + reservation {est_val} USD exceeds "
                f"RunApproval.max_usd ({self.approval.max_usd} USD)"
            )
        return est_val

    def reserve_writer(
        self,
        *,
        idempotency_key: str,
        engine: str,
        category: str,
        provider: str,
        model_id: str,
        estimated_usd: float | int | Decimal | None,
        batch_id: str | None = None,
        operation_id: str | None = None,
        worker_id: str | None = None,
    ) -> str:
        """Reserve writer spending atomically BEFORE calling any provider transport."""
        try:
            est_val = self._check_approval(model_id=model_id, estimated_usd=estimated_usd)
            reservation = self.ledger.reserve(
                idempotency_key=idempotency_key,
                budget_key=self.budget_key,
                kind="writer",
                engine=engine,
                category=category,
                provider=provider,
                model_id=model_id,
                estimated_usd=est_val,
                approval_cap_usd=self.approval.max_usd,
                batch_id=batch_id,
                operation_id=operation_id,
                worker_id=worker_id,
            )
        except Exception as exc:
            self._audit(
                "reservation_rejected",
                idempotency_key=idempotency_key,
                kind="writer",
                engine=engine,
                category=category,
                provider=provider,
                model_id=model_id,
                error_code=type(exc).__name__,
            )
            raise
        if reservation.already_existed:
            self._audit("duplicate_dispatch_blocked", reservation_id=reservation.reservation_id)
            raise ApprovalRequiredError("An existing reservation cannot authorise a second dispatch")
        self._audit(
            "reserved",
            reservation_id=reservation.reservation_id,
            idempotency_key=idempotency_key,
            kind="writer",
            engine=engine,
            category=category,
            provider=provider,
            model_id=model_id,
            estimated_usd=reservation.estimated_usd,
            batch_id=batch_id,
            operation_id=operation_id,
            already_existed=reservation.already_existed,
        )
        return reservation.reservation_id

    def reserve_embedding(
        self,
        *,
        idempotency_key: str,
        engine: str,
        provider: str,
        model_id: str,
        estimated_usd: float | int | Decimal | None,
        action: str = "document",
        operation_id: str | None = None,
        worker_id: str | None = None,
    ) -> str:
        """Reserve embedding spending atomically BEFORE calling any embedder callable."""
        norm_action = (action or "document").strip().lower()
        if norm_action not in ("document", "query"):
            raise InvalidRequestError(f"Invalid embedding action {action!r}; expected 'document' or 'query'")
        category = "native" if engine in ("mem0_native", "mem0_custom") else "all"
        try:
            est_val = self._check_approval(model_id=model_id, estimated_usd=estimated_usd)
            reservation = self.ledger.reserve(
                idempotency_key=idempotency_key,
                budget_key=self.budget_key,
                kind="embedding",
                engine=engine,
                category=category,
                provider=provider,
                model_id=model_id,
                estimated_usd=est_val,
                approval_cap_usd=self.approval.max_usd,
                operation_id=operation_id,
                worker_id=worker_id,
            )
        except Exception as exc:
            self._audit(
                "reservation_rejected",
                idempotency_key=idempotency_key,
                kind="embedding",
                engine=engine,
                category=category,
                provider=provider,
                model_id=model_id,
                action=norm_action,
                error_code=type(exc).__name__,
            )
            raise
        if reservation.already_existed:
            self._audit("duplicate_dispatch_blocked", reservation_id=reservation.reservation_id)
            raise ApprovalRequiredError("An existing reservation cannot authorise a second dispatch")
        self._audit(
            "reserved",
            reservation_id=reservation.reservation_id,
            idempotency_key=idempotency_key,
            kind="embedding",
            engine=engine,
            category=category,
            provider=provider,
            model_id=model_id,
            action=norm_action,
            estimated_usd=reservation.estimated_usd,
            operation_id=operation_id,
            already_existed=reservation.already_existed,
        )
        return reservation.reservation_id

    def claim_dispatch(self, reservation_id: str, *, provider: str, model_id: str, kind: str) -> None:
        """Only explicitly approved, run-scoped reservations may reach HTTPS."""
        if not self.expected_run_id or self.budget_key != self.expected_run_id or not self.approval:
            raise ApprovalRequiredError("Live dispatch requires a dedicated approved run budget")
        reservation = self.ledger.get_reservation(reservation_id)
        self.approval.validate(
            expected_budget_key=self.budget_key, model_id=model_id, estimated_usd=reservation.estimated_usd,
            now=float(self.clock()), max_age_seconds=self.max_approval_age_seconds,
            expected_run_id=self.expected_run_id,
        )
        if not self.approval.allowed_models:
            raise ApprovalRequiredError("Live dispatch requires an explicit model list")
        self.ledger.claim_dispatch(
            reservation_id, run_id=self.expected_run_id, budget_key=self.budget_key,
            provider=provider, model_id=model_id, kind=kind, maximum=self.approval.max_usd,
        )

    def record_dispatched(
        self,
        reservation_id: str,
        *,
        kind: str | None = None,
        engine: str | None = None,
        model_id: str | None = None,
    ) -> None:
        self._audit(
            "dispatched",
            reservation_id=reservation_id,
            kind=kind,
            engine=engine,
            model_id=model_id,
        )

    def record_validated(
        self,
        reservation_id: str,
        *,
        ok: bool,
        reason: str | None = None,
    ) -> None:
        self._audit(
            "validated",
            reservation_id=reservation_id,
            ok=bool(ok),
            reason=reason,
        )

    def settle_call(
        self,
        reservation_id: str,
        *,
        actual_usd: float | int | Decimal | None = None,
        usage: Any = None,
        http_status: int = 200,
        embedded_error: bool = False,
        provider: str | None = None,
        model_id: str | None = None,
        error_code: str | None = None,
        event_id: str | None = None,
    ) -> SettlementResult:
        """Settle a completed call idempotently on the underlying ``SpendLedger``."""
        res = self.ledger.settle(
            reservation_id,
            actual_usd=actual_usd,
            usage=usage,
            http_status=http_status,
            embedded_error=embedded_error,
            provider=provider,
            model_id=model_id,
            error_code=error_code,
            event_id=event_id,
        )
        self._audit(
            res.state,
            reservation_id=res.reservation_id,
            status=res.status,
            estimated_usd=res.estimated_usd,
            actual_usd=res.actual_usd,
            error_code=res.error_code,
            halted=res.halted,
            cap_breached=res.cap_breached,
            event_id=res.event_id,
        )
        return res

    def mark_uncertain(
        self,
        reservation_id: str,
        *,
        error_code: str = "unknown_billing",
        http_status: int | None = None,
        event_id: str | None = None,
    ) -> SettlementResult:
        """Keep the full reservation held as ``unresolved`` (never release)."""
        res = self.ledger.mark_unresolved(
            reservation_id,
            error_code=error_code,
            http_status=http_status,
            event_id=event_id,
        )
        self._audit(
            res.state,
            reservation_id=res.reservation_id,
            status=res.status,
            estimated_usd=res.estimated_usd,
            actual_usd=res.actual_usd,
            error_code=res.error_code,
            halted=res.halted,
            cap_breached=res.cap_breached,
            event_id=res.event_id,
        )
        return res

    def release_rate_limited(
        self,
        reservation_id: str,
        *,
        http_status: int = 429,
        event_id: str | None = None,
    ) -> SettlementResult:
        """Release a reservation ONLY for confirmed unbilled HTTP 429 responses."""
        if http_status != 429:
            raise InvalidRequestError(
                f"release_rate_limited requires http_status=429, got {http_status!r}; "
                "use mark_uncertain() for unknown/post-dispatch failures"
            )
        res = self.ledger.release_unbilled(
            reservation_id,
            reason="http_429",
            http_status=429,
            event_id=event_id,
        )
        self._audit(
            res.state,
            reservation_id=res.reservation_id,
            status=res.status,
            estimated_usd=res.estimated_usd,
            actual_usd=res.actual_usd,
            error_code=res.error_code,
            halted=res.halted,
            cap_breached=res.cap_breached,
            event_id=res.event_id,
        )
        return res

    def summary(self, budget_key: str | None = None) -> dict[str, Any]:
        return self.ledger.summary(self.budget_key if budget_key is None else budget_key)

    def recover_on_restart(
        self,
        budget_key: str | None = None,
        *,
        stale_after_seconds: float = 0.0,
        active_worker_ids: Iterable[str] = (),
    ) -> list[str]:
        return self.ledger.recover_on_restart(
            self.budget_key if budget_key is None else budget_key,
            stale_after_seconds=stale_after_seconds,
            active_worker_ids=active_worker_ids,
        )


__all__ = [
    "ApprovalRequiredError",
    "DEFAULT_MAX_APPROVAL_AGE_SECONDS",
    "RunApproval",
    "SpendGuard",
    "ceil_usd",
    "compute_writer_actual_usd",
    "estimate_embedding_tokens",
    "estimate_embedding_usd",
    "estimate_writer_usd",
]
