"""Threshold alert evaluator & deduplicated dispatcher for Release B Gateway.

Deduplicates strictly per ``(tenant_id, period_scope, period_key, threshold_pct)``.
Pluggable sink gracefully tolerates delivery failures without blocking ledger safety
or leaking secrets.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .ledger import SpendingLedger

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlertEvent:
    """Safe metadata-only alert payload (never carries prompts, replies, or secrets)."""

    alert_id: str
    tenant_id: str
    period_scope: str  # daily | monthly | global | emergency
    period_key: str
    threshold_pct: int
    used_pct: float
    committed_pico: int
    limit_pico: int
    unresolved_exposure_pico: int
    channels: tuple[str, ...]
    created_at: float


AlertSink = Callable[[AlertEvent], None]


class AlertDispatcher:
    """Evaluates spending thresholds from SpendingLedger and dispatches deduped alerts."""

    def __init__(
        self,
        ledger: SpendingLedger,
        *,
        sink: AlertSink | None = None,
        clock=time.time,
    ) -> None:
        self._ledger = ledger
        self._sink = sink
        self._clock = clock

    def evaluate_and_dispatch(
        self,
        tenant_id: str,
        *,
        thresholds_pct: Sequence[int] = (80, 95, 100),
        channels: Sequence[str] = (),
        at_ts: float | None = None,
    ) -> list[AlertEvent]:
        """Evaluate current spend against thresholds and emit newly crossed alerts once.

        Never raises on sink failure and never mutates ledger reservation state.
        """
        try:
            snap = self._ledger.summary(tenant_id, at_ts=at_ts)
        except Exception as exc:
            logger.warning("alert evaluation skipped (%s)", type(exc).__name__)
            return []

        sorted_thresholds = sorted({int(t) for t in thresholds_pct if int(t) > 0})
        if not sorted_thresholds:
            return []

        scopes: list[tuple[str, str, int | None, int, float | None]] = [
            ("daily", snap["day_key"], snap["daily_limit_pico"], snap["daily_committed_pico"], snap["daily_used_pct"]),
            ("monthly", snap["month_key"], snap["monthly_limit_pico"], snap["monthly_committed_pico"], snap["monthly_used_pct"]),
            ("global", "global", snap["tenant_global_limit_pico"], snap["tenant_global_committed_pico"], None),
            ("emergency", "emergency", snap["emergency_allowance_pico"] or None, snap["emergency_committed_pico"], snap["emergency_used_pct"]),
        ]

        emitted: list[AlertEvent] = []
        now = float(self._clock())
        chan_tuple = tuple(str(c) for c in channels)

        for scope, period_key, limit_pico, committed_pico, used_pct in scopes:
            if limit_pico is None or limit_pico <= 0:
                continue
            pct = (committed_pico / limit_pico) * 100.0 if used_pct is None else float(used_pct)
            for th in sorted_thresholds:
                if pct < th:
                    continue
                claimed = self._ledger.claim_alert_slot(
                    tenant_id=tenant_id,
                    period_scope=scope,
                    period_key=period_key,
                    threshold_pct=th,
                    used_pct=round(pct, 2),
                )
                if not claimed:
                    continue
                event = AlertEvent(
                    alert_id=f"alt-{uuid.uuid4().hex[:12]}",
                    tenant_id=tenant_id,
                    period_scope=scope,
                    period_key=period_key,
                    threshold_pct=th,
                    used_pct=round(pct, 2),
                    committed_pico=int(committed_pico),
                    limit_pico=int(limit_pico),
                    unresolved_exposure_pico=int(snap["unresolved_exposure_pico"]),
                    channels=chan_tuple,
                    created_at=now,
                )
                if self._sink is not None:
                    try:
                        self._sink(event)
                    except Exception as exc:
                        err_code = type(exc).__name__
                        logger.warning("alert sink delivery failed (%s)", err_code)
                        try:
                            self._ledger.mark_alert_failed(
                                tenant_id=tenant_id,
                                period_scope=scope,
                                period_key=period_key,
                                threshold_pct=th,
                                error_code=err_code,
                            )
                        except Exception:
                            pass
                emitted.append(event)

        return emitted
