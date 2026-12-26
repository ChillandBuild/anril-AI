"""Durable SQLite client spending ledger for Release B Gateway.

Enforces Decisions 02, 03, 08:
- SQLite ``WAL``, ``synchronous=FULL``, ``secure_delete=ON``, ``BEGIN IMMEDIATE``.
- Exact integer picodollars (``UNITS_PER_USD = 10**12``) rounded UP (``ROUND_CEILING``).
- Shared across agents, workers, and restarts.
- Atomic pre-dispatch reservation checking daily limit, monthly limit, global cap,
  and optional separately-bounded emergency allowance (explicit, capped, visible,
  separate from ordinary funds) respecting configurable ``budget_timezone``.
- Tracks actual provider usage, cache costs, gateway fee vs upstream BYOK cost
  separately, FX conversion rule, funding source, request ID, remaining budget,
  and unresolved exposure.
- Does not double-count batched operations.
- On timeout, missing usage, or HTTP 200 embedded error: holds full reservation as
  ``unresolved``, halts dependent retries, and NEVER resets holds at midnight.
- Idempotent reconciliation (``accept_full``, ``reconcile_actual``,
  ``release_unbilled_429`` strictly when no charge and no embedded error).
- ``recover_on_restart()`` moves orphaned ``reserved`` rows to ``unresolved``.
- Hard-stop pending write metadata queue (no plaintext, no silent loss, no duplicate
  unbounded replay when funds return).
"""

from __future__ import annotations

import functools
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg

from app.companion import playground_ids

from .. import release_b_pg
from ..agent_config import UNITS_PER_USD
from ..release_b_pg import PgTarget
from .credentials import scrub_secrets

STATES = frozenset({"reserved", "settled", "released_unbilled", "unresolved", "overrun"})
_OWNER_LOCK_NAMESPACE = 0x414E524C  # Distinct two-integer advisory lock namespace for ledger owners.
TERMINAL_STATES = frozenset({"settled", "released_unbilled", "overrun"})
logger = logging.getLogger(__name__)
# What one reservation counts for: its real cost once booked, its full hold until then, nothing when released.
_COMMITTED_SQL = ("CASE WHEN state IN ('settled', 'overrun') THEN COALESCE(actual_pico, 0) "
                  "WHEN state IN ('reserved', 'unresolved') THEN estimated_pico ELSE 0 END")
ROLES = frozenset({"reply", "writer", "embedding", "small_talk"})
OPERATION_KINDS = frozenset({
    "reply", "small_talk", "tools", "writer", "specialist_writer",
    "embedding", "re_embedding", "retry", "fallback", "background_job",
    "migration_embed", "migration_write",
    "auxiliary",        # Release B turn's knowledge search, rewrite, judge and chip calls (release_b_aux_spend)
})
FUNDING_SOURCES = frozenset({"anril_managed", "customer_byok"})
ALLOWANCE_BUCKETS = frozenset({"ordinary", "emergency"})
RECONCILE_ACTIONS = frozenset({"accept_full", "reconcile_actual", "release_unbilled_429"})

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:/@-]{1,180}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,80}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

_FORBIDDEN_TEXT_KEYS = frozenset({
    "content", "text", "message", "messages", "prompt", "reply", "response",
    "quote", "transcript", "body", "input", "output", "api_key", "apikey",
    "secret", "token", "password", "authorization", "raw_key", "plaintext_key",
})
_ALLOWED_USAGE_INT_KEYS = frozenset({
    "input_tokens", "output_tokens", "cached_tokens", "cached_input_tokens", "cache_write_tokens",
    "prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens",
    "thoughts_tokens", "prompt_token_count", "candidates_token_count",
    "cached_content_token_count", "embedding_tokens", "token_count",
})
_ALLOWED_USAGE_COST_KEYS = frozenset({
    "cost", "cost_usd", "actual_usd", "upstream_inference_cost",
    "gateway_fee_usd", "cache_cost_usd",
})
_ALLOWED_USAGE_BOOL_KEYS = frozenset({"is_byok"})
_ALLOWED_USAGE_NESTED_KEYS = frozenset({
    "prompt_tokens_details", "cost_details", "completion_tokens_details",
})

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{12,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE),
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tenant_budgets (
    tenant_id                      TEXT PRIMARY KEY,
    daily_limit_pico               INTEGER CHECK (daily_limit_pico IS NULL OR daily_limit_pico >= 0),
    monthly_limit_pico             INTEGER CHECK (monthly_limit_pico IS NULL OR monthly_limit_pico >= 0),
    global_cap_pico                INTEGER CHECK (global_cap_pico IS NULL OR global_cap_pico >= 0),
    emergency_allowance_pico       INTEGER NOT NULL DEFAULT 0 CHECK (emergency_allowance_pico >= 0),
    credit_fallback_limit_pico     INTEGER CHECK (credit_fallback_limit_pico IS NULL OR credit_fallback_limit_pico >= 0),
    budget_timezone                TEXT NOT NULL DEFAULT 'UTC',
    halt_on_unresolved             INTEGER NOT NULL DEFAULT 1 CHECK (halt_on_unresolved IN (0, 1)),
    halted                         INTEGER NOT NULL DEFAULT 0 CHECK (halted IN (0, 1)),
    halt_reason                    TEXT,
    updated_at                     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS global_budget_meta (
    id                             INTEGER PRIMARY KEY CHECK (id = 1),
    global_cap_pico                INTEGER CHECK (global_cap_pico IS NULL OR global_cap_pico >= 0),
    updated_at                     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS gateway_reservations (
    reservation_id                 TEXT PRIMARY KEY,
    idempotency_key                TEXT NOT NULL UNIQUE,
    tenant_id                      TEXT NOT NULL REFERENCES tenant_budgets(tenant_id),
    agent_id                       TEXT NOT NULL,
    worker_id                      TEXT,
    request_id                     TEXT NOT NULL,
    batch_key                      TEXT,
    operation_kind                 TEXT NOT NULL DEFAULT 'reply',
    role                           TEXT NOT NULL CHECK (role IN ('reply', 'writer', 'embedding', 'small_talk')),
    provider                       TEXT NOT NULL,
    route_id                       TEXT NOT NULL,
    model_id                       TEXT NOT NULL,
    owner_type                     TEXT NOT NULL DEFAULT 'anril_managed' CHECK (owner_type IN ('anril_managed', 'customer_byok')),
    funding_source                 TEXT NOT NULL CHECK (funding_source IN ('anril_managed', 'customer_byok')),
    allowance_bucket               TEXT NOT NULL CHECK (allowance_bucket IN ('ordinary', 'emergency')),
    is_credit_fallback             INTEGER NOT NULL DEFAULT 0 CHECK (is_credit_fallback IN (0, 1)),
    budget_timezone                TEXT NOT NULL,
    day_key                        TEXT NOT NULL,
    month_key                      TEXT NOT NULL,
    estimated_pico                 INTEGER NOT NULL CHECK (estimated_pico >= 0),
    actual_pico                    INTEGER CHECK (actual_pico IS NULL OR actual_pico >= 0),
    cached_input_tokens            INTEGER NOT NULL DEFAULT 0 CHECK (cached_input_tokens >= 0),
    upstream_byok_cost_pico        INTEGER NOT NULL DEFAULT 0 CHECK (upstream_byok_cost_pico >= 0),
    gateway_fee_pico               INTEGER NOT NULL DEFAULT 0 CHECK (gateway_fee_pico >= 0),
    cache_cost_pico                INTEGER NOT NULL DEFAULT 0 CHECK (cache_cost_pico >= 0),
    fx_currency                    TEXT NOT NULL DEFAULT 'USD',
    fx_rate_to_usd                 TEXT NOT NULL DEFAULT '1',
    fx_source                      TEXT NOT NULL DEFAULT 'identity',
    fx_effective_at                TEXT,
    state                          TEXT NOT NULL CHECK (state IN ('reserved', 'settled', 'released_unbilled', 'unresolved', 'overrun')),
    usage_json                     TEXT,
    error_code                     TEXT,
    http_status                    INTEGER,
    reconciliation_action          TEXT,
    created_at                     REAL NOT NULL,
    updated_at                     REAL NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_gw_res_batch_key
    ON gateway_reservations(tenant_id, batch_key) WHERE batch_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_gw_res_tenant_state
    ON gateway_reservations(tenant_id, state);
CREATE INDEX IF NOT EXISTS idx_gw_res_tenant_day
    ON gateway_reservations(tenant_id, day_key, state);
CREATE INDEX IF NOT EXISTS idx_gw_res_tenant_month
    ON gateway_reservations(tenant_id, month_key, state);
CREATE INDEX IF NOT EXISTS idx_gw_res_state
    ON gateway_reservations(state);

CREATE TABLE IF NOT EXISTS gateway_settlement_events (
    event_id                       TEXT PRIMARY KEY,
    reservation_id                 TEXT NOT NULL REFERENCES gateway_reservations(reservation_id),
    tenant_id                      TEXT NOT NULL,
    prior_state                    TEXT NOT NULL,
    new_state                      TEXT NOT NULL,
    reconciliation_action          TEXT,
    actual_pico                    INTEGER,
    upstream_byok_cost_pico        INTEGER,
    gateway_fee_pico               INTEGER,
    cache_cost_pico                INTEGER,
    http_status                    INTEGER,
    error_code                     TEXT,
    actor_id                       TEXT,
    reason_code                    TEXT,
    created_at                     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_write_queue (
    operation_id                   TEXT PRIMARY KEY,
    tenant_id                      TEXT NOT NULL,
    agent_id                       TEXT NOT NULL,
    request_id                     TEXT NOT NULL,
    batch_key                      TEXT,
    role                           TEXT NOT NULL,
    model_id                       TEXT NOT NULL,
    reason_code                    TEXT NOT NULL,
    status                         TEXT NOT NULL CHECK (status IN ('queued', 'replaying', 'completed', 'discarded')),
    created_at                     REAL NOT NULL,
    updated_at                     REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pwq_tenant_status
    ON pending_write_queue(tenant_id, status);

CREATE TABLE IF NOT EXISTS alert_dedup_log (
    tenant_id                      TEXT NOT NULL,
    period_scope                   TEXT NOT NULL,
    period_key                     TEXT NOT NULL,
    threshold_pct                  INTEGER NOT NULL,
    used_pct                       REAL NOT NULL,
    delivery_status                TEXT NOT NULL CHECK (delivery_status IN ('sent', 'failed')),
    error_code                     TEXT,
    created_at                     REAL NOT NULL,
    PRIMARY KEY (tenant_id, period_scope, period_key, threshold_pct)
);

-- Who resumed a halted client, when and why (a halt protects money; lifting it is always on record).
CREATE TABLE IF NOT EXISTS budget_admin_events (
    seq                            INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id                      TEXT NOT NULL,
    actor_id                       TEXT NOT NULL,
    action                         TEXT NOT NULL,
    reason_code                    TEXT NOT NULL,
    previous_reason                TEXT,
    created_at                     REAL NOT NULL
);
"""


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class LedgerError(RuntimeError):
    """Base error for Release B spending ledger."""


class LedgerValidationError(LedgerError, ValueError):
    """Invalid amount, identifier, timezone, usage payload, or secret detected."""


class IdempotencyConflictError(LedgerError, ValueError):
    """Reused idempotency key with conflicting parameters."""


class BudgetNotConfiguredError(LedgerError):
    """Tenant budget has not been configured."""


class BudgetExceededError(LedgerError):
    """Atomic reservation refused because limit (daily/monthly/global/emergency) would be exceeded."""


class UnresolvedExposureError(LedgerError):
    """Dependent calls halted because unresolved billing exposure exists (never resets at midnight)."""


class LedgerHaltedError(LedgerError):
    """Budget is halted (e.g. overrun or manual operator halt)."""


class _OwnershipLostError(LedgerHaltedError):
    """This server's ownership connection dropped, so its reservations look like a crashed server's."""


def _heals_ownership(reserve):
    """Nothing was written when ownership turned out lost: take it back and try once more."""
    @functools.wraps(reserve)
    def attempt(self, *args, **kwargs):
        try:
            return reserve(self, *args, **kwargs)
        except _OwnershipLostError:
            if self._owner_closed:
                raise
            self._keep_ownership()
            return reserve(self, *args, **kwargs)
    return attempt


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FxConversionRule:
    """Explicit FX conversion rule to USD picodollars (ROUND_CEILING)."""

    currency: str = "USD"
    usd_per_unit: str = "1"
    source: str = "identity"
    effective_at: str | None = None

    def validate(self) -> Decimal:
        if not _CURRENCY_RE.match(self.currency or ""):
            raise LedgerValidationError(f"Invalid ISO currency code: {self.currency!r}")
        try:
            rate = Decimal(str(self.usd_per_unit))
        except (InvalidOperation, ValueError) as exc:
            raise LedgerValidationError("Invalid FX rate") from exc
        if not rate.is_finite() or rate <= 0:
            raise LedgerValidationError("FX rate must be finite and positive")
        if self.currency == "USD" and rate != Decimal("1"):
            raise LedgerValidationError("USD FX conversion rate must be exactly 1")
        if not self.source or not _CODE_RE.match(self.source):
            raise LedgerValidationError("FX source must be a short safe code")
        return rate

    def convert_to_pico(self, amount: int | float | Decimal) -> int:
        rate = self.validate()
        if isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal)):
            raise LedgerValidationError("Amount must be numeric")
        if isinstance(amount, float) and not math.isfinite(amount):
            raise LedgerValidationError("Amount must be finite")
        dec = Decimal(str(amount))
        if not dec.is_finite() or dec < 0:
            raise LedgerValidationError("Amount must be finite and non-negative")
        return int((dec * rate * UNITS_PER_USD).to_integral_value(rounding=ROUND_CEILING))


@dataclass(frozen=True)
class LedgerReservation:
    reservation_id: str
    idempotency_key: str
    tenant_id: str
    agent_id: str
    worker_id: str | None
    request_id: str
    batch_key: str | None
    role: str
    provider: str
    route_id: str
    model_id: str
    funding_source: str
    allowance_bucket: str
    budget_timezone: str
    day_key: str
    month_key: str
    estimated_pico: int
    actual_pico: int | None
    upstream_byok_cost_pico: int
    gateway_fee_pico: int
    cache_cost_pico: int
    fx_currency: str
    fx_rate_to_usd: str
    fx_source: str
    state: str
    error_code: str | None
    http_status: int | None
    reconciliation_action: str | None
    created_at: float
    updated_at: float
    already_existed: bool = False
    operation_kind: str = "reply"
    owner_type: str = "anril_managed"
    is_credit_fallback: bool = False
    cached_input_tokens: int = 0


@dataclass(frozen=True)
class SettlementResult:
    reservation_id: str
    tenant_id: str
    status: str
    state: str
    estimated_pico: int
    actual_pico: int | None
    upstream_byok_cost_pico: int
    gateway_fee_pico: int
    cache_cost_pico: int
    error_code: str | None
    halted: bool
    event_id: str | None = None


@dataclass(frozen=True)
class PendingWriteEntry:
    operation_id: str
    tenant_id: str
    agent_id: str
    request_id: str
    batch_key: str | None
    role: str
    model_id: str
    reason_code: str
    status: str
    created_at: float
    updated_at: float


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def usd_to_pico_ceil(value: int | float | Decimal) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise LedgerValidationError("USD amount must be a finite non-negative number")
    if isinstance(value, float) and not math.isfinite(value):
        raise LedgerValidationError("USD amount must be finite")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise LedgerValidationError("USD amount is not a valid decimal") from exc
    if not dec.is_finite() or dec < 0:
        raise LedgerValidationError("USD amount must be finite and non-negative")
    return int((dec * UNITS_PER_USD).to_integral_value(rounding=ROUND_CEILING))


def pico_to_usd_str(pico: int | None) -> str | None:
    if pico is None:
        return None
    return format(Decimal(pico) / Decimal(UNITS_PER_USD), "f")


def _check_no_secret(value: str, field_name: str) -> str:
    for pat in _SECRET_PATTERNS:
        if pat.search(value):
            raise LedgerValidationError(f"Secret pattern rejected in {field_name}")
    return value


def _check_id(value: str | None, field_name: str, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise LedgerValidationError(f"{field_name} is required")
        return None
    if not isinstance(value, str) or not _IDENTIFIER_RE.match(value):
        raise LedgerValidationError(f"Invalid {field_name}")
    return _check_no_secret(value, field_name)


def _check_code(value: str | None, field_name: str, *, default: str | None = None) -> str | None:
    if value is None:
        return default
    if not isinstance(value, str) or not _CODE_RE.match(value):
        raise LedgerValidationError(f"{field_name} must be a short safe ASCII code")
    return _check_no_secret(value, field_name)


def _check_pico(value: int | None, field_name: str, *, allow_none: bool = True) -> int | None:
    if value is None:
        if allow_none:
            return None
        raise LedgerValidationError(f"{field_name} is required")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LedgerValidationError(f"{field_name} must be a non-negative integer (picodollars)")
    return value


def _validate_tz(tz_name: str) -> ZoneInfo:
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise LedgerValidationError("budget_timezone must be a non-empty IANA timezone name")
    try:
        return ZoneInfo(tz_name.strip())
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise LedgerValidationError(f"Unknown budget_timezone: {tz_name!r}") from exc


def period_keys_for_ts(ts: float, tz_name: str) -> tuple[str, str]:
    tz = _validate_tz(tz_name)
    dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(tz)
    return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m")


def sanitize_usage(raw: Any, *, depth: int = 0) -> tuple[dict[str, Any] | None, str | None]:
    """Strictly validate usage metadata: numeric/bool only, zero plaintext or secrets."""
    if depth > 2:
        return None, "malformed_usage"
    if not isinstance(raw, dict):
        return None, "malformed_usage"
    if not raw:
        return None, "missing_usage"
    if "error" in raw and raw["error"] is not None:
        return None, "http_200_embedded_error"

    clean: dict[str, Any] = {}
    has_metric = False
    for k, v in raw.items():
        if not isinstance(k, str):
            return None, "malformed_usage"
        lk = k.casefold()
        if lk in _FORBIDDEN_TEXT_KEYS:
            return None, "usage_plaintext_rejected"
        if lk in _ALLOWED_USAGE_NESTED_KEYS:
            if not isinstance(v, dict):
                return None, "malformed_usage"
            if not v:
                clean[lk] = {}
                continue
            nested, err = sanitize_usage(v, depth=depth + 1)
            if err is not None:
                return None, err
            clean[lk] = nested
            has_metric = True
        elif lk in _ALLOWED_USAGE_INT_KEYS:
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                return None, "invalid_usage_value"
            clean[lk] = v
            has_metric = True
        elif lk in _ALLOWED_USAGE_COST_KEYS:
            try:
                clean[lk] = usd_to_pico_ceil(v)
            except LedgerValidationError:
                return None, "invalid_usage_value"
            has_metric = True
        elif lk in _ALLOWED_USAGE_BOOL_KEYS:
            if not isinstance(v, bool):
                return None, "invalid_usage_value"
            clean[lk] = v
        else:
            if isinstance(v, str):
                return None, "usage_plaintext_rejected"
            if isinstance(v, bool):
                return None, "invalid_usage_value"
            if isinstance(v, (int, float, Decimal)):
                try:
                    if isinstance(v, float) and not math.isfinite(v):
                        return None, "invalid_usage_value"
                    if isinstance(v, Decimal) and not v.is_finite():
                        return None, "invalid_usage_value"
                    if v < 0:
                        return None, "invalid_usage_value"
                except (TypeError, InvalidOperation):
                    return None, "invalid_usage_value"
                clean[lk] = str(v) if isinstance(v, Decimal) else v
                has_metric = True
            else:
                return None, "malformed_usage"
    if not has_metric:
        return None, "missing_usage"
    return clean, None


def _row_to_reservation(row: sqlite3.Row, *, already_existed: bool = False) -> LedgerReservation:
    keys = set(row.keys())
    return LedgerReservation(
        reservation_id=row["reservation_id"],
        idempotency_key=row["idempotency_key"],
        tenant_id=row["tenant_id"],
        agent_id=row["agent_id"],
        worker_id=row["worker_id"],
        request_id=row["request_id"],
        batch_key=row["batch_key"],
        role=row["role"],
        provider=row["provider"],
        route_id=row["route_id"],
        model_id=row["model_id"],
        funding_source=row["funding_source"],
        allowance_bucket=row["allowance_bucket"],
        budget_timezone=row["budget_timezone"],
        day_key=row["day_key"],
        month_key=row["month_key"],
        estimated_pico=int(row["estimated_pico"]),
        actual_pico=int(row["actual_pico"]) if row["actual_pico"] is not None else None,
        upstream_byok_cost_pico=int(row["upstream_byok_cost_pico"]),
        gateway_fee_pico=int(row["gateway_fee_pico"]),
        cache_cost_pico=int(row["cache_cost_pico"]),
        fx_currency=row["fx_currency"],
        fx_rate_to_usd=row["fx_rate_to_usd"],
        fx_source=row["fx_source"],
        state=row["state"],
        error_code=row["error_code"],
        http_status=row["http_status"],
        reconciliation_action=row["reconciliation_action"],
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        already_existed=already_existed,
        operation_kind=row["operation_kind"] if "operation_kind" in keys and row["operation_kind"] else row["role"],
        owner_type=row["owner_type"] if "owner_type" in keys and row["owner_type"] else row["funding_source"],
        is_credit_fallback=bool(row["is_credit_fallback"]) if "is_credit_fallback" in keys else False,
        cached_input_tokens=int(row["cached_input_tokens"]) if "cached_input_tokens" in keys and row["cached_input_tokens"] is not None else 0,
    )


def _row_to_pending(row: sqlite3.Row) -> PendingWriteEntry:
    return PendingWriteEntry(
        operation_id=row["operation_id"],
        tenant_id=row["tenant_id"],
        agent_id=row["agent_id"],
        request_id=row["request_id"],
        batch_key=row["batch_key"],
        role=row["role"],
        model_id=row["model_id"],
        reason_code=row["reason_code"],
        status=row["status"],
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )


# ---------------------------------------------------------------------------
# Ledger Implementation
# ---------------------------------------------------------------------------


class SpendingLedger:
    """Durable, crash-safe, multi-tenant spending ledger."""

    def __init__(
        self,
        db_path: str | Path | PgTarget,
        *,
        global_cap_pico: int | None = None,
        clock=time.time,
        busy_timeout_ms: int = 10_000,
    ) -> None:
        self.clock = clock
        self._reservation_owner: int | None = None
        self._owner_connection: psycopg.Connection | None = None
        self._owner_guard = threading.Lock()
        self._owner_closed = False
        self.busy_timeout_ms = int(busy_timeout_ms)
        if isinstance(db_path, PgTarget):
            # Postgres (release_b schema, built by DRAFT_release_b_postgres_10_ledger.sql): no local file, no DDL.
            self._db = release_b_pg.open_db(db_path)
            self._conn = self._db
            self.path = None
        else:
            release_b_pg.require_local_allowed("SpendingLedger")
            self._db = None
            self.path = Path(db_path)
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not self.path.exists():
                self.path.touch(mode=0o600)
            else:
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
            self._init_db()
        if global_cap_pico is not None:
            self.configure_global_cap(global_cap_pico)

    def start_reservation_ownership(self) -> None:
        """Give this runtime a PostgreSQL session lock whose lifetime marks its reservations as live."""
        if not self._pg or self._reservation_owner is not None:
            return
        sequence = f"{self._db.target.schema}.gateway_reservation_owner_seq"
        owner = self._db.execute("SELECT nextval(?)", (sequence,)).fetchone()[0]
        connection = self._hold_ownership(owner)
        try:
            with self._tx() as conn:
                if self._claim_reservation_owner(conn, owner):
                    raise LedgerHaltedError("PostgreSQL reservation ownership could not be established")
        except Exception:
            connection.close()
            raise
        self._owner_connection = connection
        self._reservation_owner = owner

    def _hold_ownership(self, owner: int) -> psycopg.Connection:
        connection = psycopg.connect(
            self._db.target.dsn, autocommit=True, application_name="anril_release_b_ledger_owner",
            connect_timeout=5, keepalives_idle=30, keepalives_interval=10, keepalives_count=3,
        )
        try:
            for _ in range(20):         # a server checking for orphans holds this lock for a moment
                if connection.execute("SELECT pg_try_advisory_lock(%s, %s)", (_OWNER_LOCK_NAMESPACE, owner)).fetchone()[0]:
                    return connection
                time.sleep(0.1)
            raise LedgerHaltedError("PostgreSQL reservation ownership could not be established")
        except BaseException:
            connection.close()
            raise

    def _keep_ownership(self) -> None:
        """Take the same owner number back if its connection dropped (a database restart, a network blip).
        Without this one blip would refuse every paid call until the server restarts."""
        if not self._pg or self._reservation_owner is None or self._owner_closed:
            return
        with self._owner_guard:
            try:
                self._owner_connection.execute("SELECT 1")
                return
            except psycopg.Error:
                self._owner_connection.close()
            try:
                self._owner_connection = self._hold_ownership(self._reservation_owner)
            except psycopg.Error as exc:
                raise LedgerHaltedError("PostgreSQL reservation ownership was lost") from exc

    def close(self) -> None:
        self._owner_closed = True
        if self._owner_connection is not None:
            self._owner_connection.close()

    @staticmethod
    def _claim_reservation_owner(conn, owner: int) -> bool:
        return conn.execute(
            "SELECT pg_try_advisory_xact_lock(?, ?)", (_OWNER_LOCK_NAMESPACE, owner)
        ).fetchone()[0]

    @property
    def _pg(self) -> bool:
        return self._db is not None

    @property
    def _claim_tail(self) -> str:
        """Lock the rows being moved, in one fixed order (two servers recovering at once cannot deadlock)."""
        return " ORDER BY reservation_id FOR UPDATE" if self._pg else ""

    @property
    def _tie(self) -> str:
        """Insertion-order tie-break for rows stamped with the same time."""
        return "seq" if self._pg else "rowid"

    def _connect(self):
        if self._pg:
            return self._db      # autocommit statements; closing() is a no-op on it
        conn = sqlite3.connect(
            self.path,
            timeout=max(1.0, self.busy_timeout_ms / 1000.0),
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            self._ensure_columns(conn)
            now = float(self.clock())
            conn.execute(
                "INSERT OR IGNORE INTO global_budget_meta(id, global_cap_pico, updated_at) VALUES (1, NULL, ?)",
                (now,),
            )

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection) -> None:
        """Idempotently add new Release B columns when opening an older SQLite ledger DB."""
        migrations = (
            ("tenant_budgets", "credit_fallback_limit_pico", "INTEGER CHECK (credit_fallback_limit_pico IS NULL OR credit_fallback_limit_pico >= 0)"),
            ("gateway_reservations", "operation_kind", "TEXT NOT NULL DEFAULT 'reply'"),
            ("gateway_reservations", "owner_type", "TEXT NOT NULL DEFAULT 'anril_managed' CHECK (owner_type IN ('anril_managed', 'customer_byok'))"),
            ("gateway_reservations", "is_credit_fallback", "INTEGER NOT NULL DEFAULT 0 CHECK (is_credit_fallback IN (0, 1))"),
            ("gateway_reservations", "cached_input_tokens", "INTEGER NOT NULL DEFAULT 0 CHECK (cached_input_tokens >= 0)"),
        )
        for table, col, ddl in migrations:
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    @contextmanager
    def _tx(self, tenant: str | None = None, lock: str | None = None):
        if self._pg:
            with self._db.tx(tenant=tenant, lock=lock) as tx:
                yield tx
            return
        deadline = time.monotonic() + max(2.0, self.busy_timeout_ms / 1000.0)
        conn = self._connect()
        try:
            while True:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).casefold() or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.005)
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def _record_event(
        self,
        conn: sqlite3.Connection,
        *,
        event_id: str | None,
        reservation_id: str,
        tenant_id: str,
        prior_state: str,
        new_state: str,
        reconciliation_action: str | None = None,
        actual_pico: int | None = None,
        upstream_byok_cost_pico: int | None = None,
        gateway_fee_pico: int | None = None,
        cache_cost_pico: int | None = None,
        http_status: int | None = None,
        error_code: str | None = None,
        actor_id: str | None = None,
        reason_code: str | None = None,
        now: float,
    ) -> str:
        eid = _check_id(event_id, "event_id") if event_id else uuid4().hex
        conn.execute(
            """INSERT INTO gateway_settlement_events (
                   event_id, reservation_id, tenant_id, prior_state, new_state,
                   reconciliation_action, actual_pico, upstream_byok_cost_pico,
                   gateway_fee_pico, cache_cost_pico, http_status, error_code,
                   actor_id, reason_code, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                eid,
                reservation_id,
                tenant_id,
                prior_state,
                new_state,
                reconciliation_action,
                actual_pico,
                upstream_byok_cost_pico,
                gateway_fee_pico,
                cache_cost_pico,
                http_status,
                error_code,
                actor_id,
                reason_code,
                now,
            ),
        )
        return eid

    # ------------------------------------------------------------------
    # Budget configuration
    # ------------------------------------------------------------------

    def configure_global_cap(self, global_cap_pico: int | None) -> None:
        cap = _check_pico(global_cap_pico, "global_cap_pico", allow_none=True)
        now = float(self.clock())
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO global_budget_meta(id, global_cap_pico, updated_at) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET global_cap_pico=excluded.global_cap_pico, "
                "updated_at=excluded.updated_at",
                (cap, now),
            )

    def configure_budget(
        self,
        tenant_id: str,
        *,
        daily_limit_pico: int | None = None,
        monthly_limit_pico: int | None = None,
        global_cap_pico: int | None = None,
        emergency_allowance_pico: int = 0,
        credit_fallback_limit_pico: int | None = None,
        budget_timezone: str = "UTC",
        halt_on_unresolved: bool = True,
    ) -> dict[str, Any]:
        tid = _check_id(tenant_id, "tenant_id", required=True)
        daily = _check_pico(daily_limit_pico, "daily_limit_pico", allow_none=True)
        monthly = _check_pico(monthly_limit_pico, "monthly_limit_pico", allow_none=True)
        gcap = _check_pico(global_cap_pico, "global_cap_pico", allow_none=True)
        emerg = _check_pico(emergency_allowance_pico, "emergency_allowance_pico", allow_none=False)
        cfb_cap = _check_pico(credit_fallback_limit_pico, "credit_fallback_limit_pico", allow_none=True)
        _validate_tz(budget_timezone)
        now = float(self.clock())
        with self._tx(tenant=tid) as conn:
            conn.execute(
                """INSERT INTO tenant_budgets (
                       tenant_id, daily_limit_pico, monthly_limit_pico, global_cap_pico,
                       emergency_allowance_pico, credit_fallback_limit_pico, budget_timezone,
                       halt_on_unresolved, halted, halt_reason, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
                   ON CONFLICT(tenant_id) DO UPDATE SET
                       daily_limit_pico=excluded.daily_limit_pico,
                       monthly_limit_pico=excluded.monthly_limit_pico,
                       global_cap_pico=excluded.global_cap_pico,
                       emergency_allowance_pico=excluded.emergency_allowance_pico,
                       credit_fallback_limit_pico=excluded.credit_fallback_limit_pico,
                       budget_timezone=excluded.budget_timezone,
                       halt_on_unresolved=excluded.halt_on_unresolved,
                       updated_at=excluded.updated_at""",
                (tid, daily, monthly, gcap, emerg, cfb_cap, budget_timezone.strip(), int(bool(halt_on_unresolved)), now),
            )
            row = conn.execute("SELECT * FROM tenant_budgets WHERE tenant_id=?", (tid,)).fetchone()
        return dict(row)

    def get_budget(self, tenant_id: str) -> dict[str, Any] | None:
        tid = _check_id(tenant_id, "tenant_id", required=True)
        with self._tx(tenant=tid) as conn:
            row = conn.execute("SELECT * FROM tenant_budgets WHERE tenant_id=?", (tid,)).fetchone()
        return dict(row) if row else None

    def halt_state(self, tenant_id: str) -> dict[str, Any]:
        """{"halted": bool, "reason": str | None} for one client (no budget row: not halted)."""
        tid = _check_id(tenant_id, "tenant_id", required=True)
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT halted, halt_reason FROM tenant_budgets WHERE tenant_id=?", (tid,)).fetchone()
        return {"halted": bool(row and row[0]), "reason": (row[1] if row else None)}

    def admin_events(self, tenant_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        tid = _check_id(tenant_id, "tenant_id", required=True)
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT seq, actor_id, action, reason_code, previous_reason, created_at FROM "
                                "budget_admin_events WHERE tenant_id=? ORDER BY seq DESC LIMIT ?",
                                (tid, int(limit))).fetchall()
        return [{"seq": r[0], "actor_id": r[1], "action": r[2], "reason_code": r[3], "previous_reason": r[4],
                 "created_at": r[5]} for r in rows]

    def spend_block(self, tenant_id: str) -> tuple[str, ...]:
        """Why this client may not spend right now: () when it may. A halt or any held charge stops every
        Release B call for the client, the auxiliary ones (knowledge search, rewrite, chips) included."""
        reasons: list[str] = []
        halt = self.halt_state(tenant_id)
        if halt["halted"]:
            reasons.append(f"spending_halted:{halt['reason'] or 'unknown'}")
        held = len(self.list_unresolved(tenant_id))
        if held:
            reasons.append(f"charges_held:{held}")
        return tuple(reasons)

    def is_halted(self, tenant_id: str) -> bool:
        return self.halt_state(tenant_id)["halted"]

    def clear_halt(self, tenant_id: str, *, actor_id: str, reason_code: str) -> None:
        """Manually clear halt ONLY when no unresolved holds remain."""
        tid = _check_id(tenant_id, "tenant_id", required=True)
        _check_id(actor_id, "actor_id", required=True)
        _check_code(reason_code, "reason_code")
        with self._tx(tenant=tid) as conn:
            unresolved = int(
                conn.execute(
                    "SELECT COUNT(*) FROM gateway_reservations WHERE tenant_id=? AND state='unresolved'",
                    (tid,),
                ).fetchone()[0]
            )
            if unresolved > 0:
                raise UnresolvedExposureError(
                    f"Cannot clear halt for tenant={tid!r} with {unresolved} unresolved reservation(s)"
                )
            prev = conn.execute("SELECT halted, halt_reason FROM tenant_budgets WHERE tenant_id=?" +
                                (" FOR UPDATE" if self._pg else ""), (tid,)).fetchone()
            conn.execute(
                "UPDATE tenant_budgets SET halted=0, halt_reason=NULL, updated_at=? WHERE tenant_id=?",
                (float(self.clock()), tid),
            )
            if prev is not None and prev[0]:
                conn.execute("INSERT INTO budget_admin_events (tenant_id, actor_id, action, reason_code, "
                             "previous_reason, created_at) VALUES (?, ?, 'clear_halt', ?, ?, ?)",
                             (tid, actor_id, reason_code, prev[1], float(self.clock())))

    # ------------------------------------------------------------------
    # Committed-spend math (holds NEVER reset at midnight!)
    # ------------------------------------------------------------------

    def _compute_totals(
        self,
        conn: sqlite3.Connection,
        tenant_id: str,
        *,
        day_key: str,
        month_key: str,
        system: bool = True,
    ) -> dict[str, int]:
        """What one client has committed, added up by the database (this runs inside every reservation).
        An active hold (reserved / unresolved) ALWAYS counts toward today and this month, whichever day it began:
        it never resets at midnight. ``system`` also adds up every client, for the system-wide cap."""
        row = conn.execute(
            f"""SELECT
                  SUM(CASE WHEN allowance_bucket <> 'emergency' AND (held = 1 OR day_key = ?) THEN c ELSE 0 END)
                      AS daily_ordinary_pico,
                  SUM(CASE WHEN allowance_bucket <> 'emergency' AND (held = 1 OR month_key = ?) THEN c ELSE 0 END)
                      AS monthly_ordinary_pico,
                  SUM(CASE WHEN allowance_bucket <> 'emergency' THEN c ELSE 0 END) AS tenant_global_ordinary_pico,
                  SUM(CASE WHEN allowance_bucket = 'emergency' THEN c ELSE 0 END) AS emergency_committed_pico,
                  SUM(CASE WHEN is_credit_fallback <> 0 THEN c ELSE 0 END) AS credit_fallback_committed_pico,
                  SUM(CASE WHEN state = 'unresolved' THEN c ELSE 0 END) AS unresolved_exposure_pico,
                  SUM(CASE WHEN state = 'unresolved' THEN 1 ELSE 0 END) AS unresolved_count,
                  SUM(CASE WHEN state = 'reserved' THEN c ELSE 0 END) AS reserved_pico,
                  SUM(CASE WHEN booked = 1 THEN cached_input_tokens ELSE 0 END) AS cached_input_tokens,
                  SUM(CASE WHEN booked = 1 THEN upstream_byok_cost_pico ELSE 0 END) AS upstream_byok_cost_pico,
                  SUM(CASE WHEN booked = 1 THEN gateway_fee_pico ELSE 0 END) AS gateway_fee_pico,
                  SUM(CASE WHEN booked = 1 THEN cache_cost_pico ELSE 0 END) AS cache_cost_pico
                FROM (SELECT g.*, {_COMMITTED_SQL} AS c,
                             CASE WHEN state IN ('reserved', 'unresolved') THEN 1 ELSE 0 END AS held,
                             CASE WHEN state IN ('settled', 'overrun') THEN 1 ELSE 0 END AS booked
                      FROM gateway_reservations g WHERE tenant_id = ?) AS mine""",
            (day_key, month_key, tenant_id),
        ).fetchone()
        totals = {name: int(row[name] or 0) for name in row.keys()}
        # Distinguish live unresolved exposure from Playground-only test failures so a broken
        # Playground call never halts production chats (while still counting in ALL spending caps).
        if totals["unresolved_count"] > 0:
            urows = conn.execute(
                "SELECT agent_id FROM gateway_reservations WHERE tenant_id = ? AND state = 'unresolved'",
                (tenant_id,),
            ).fetchall()
            totals["live_unresolved_count"] = sum(
                1 for r in urows if not playground_ids.is_test_agent_id(r["agent_id"])
            )
        else:
            totals["live_unresolved_count"] = 0
        # System-wide global cap across all tenants (ordinary + emergency exposure).
        totals["system_global_pico"] = int(conn.execute(
            f"SELECT SUM({_COMMITTED_SQL}) FROM gateway_reservations").fetchone()[0] or 0) if system else 0
        return totals

    # ------------------------------------------------------------------
    # Atomic pre-dispatch reservation
    # ------------------------------------------------------------------

    @_heals_ownership
    def reserve(
        self,
        *,
        idempotency_key: str,
        tenant_id: str,
        agent_id: str,
        request_id: str,
        role: str,
        provider: str,
        route_id: str,
        model_id: str,
        funding_source: str,
        estimated_pico: int,
        worker_id: str | None = None,
        batch_key: str | None = None,
        operation_kind: str | None = None,
        owner_type: str | None = None,
        is_credit_fallback: bool = False,
        allow_emergency: bool = False,
        fx_rule: FxConversionRule | None = None,
    ) -> LedgerReservation:
        idem = _check_id(idempotency_key, "idempotency_key", required=True)
        tid = _check_id(tenant_id, "tenant_id", required=True)
        aid = _check_id(agent_id, "agent_id", required=True)
        rid = _check_id(request_id, "request_id", required=True)
        wid = _check_id(worker_id, "worker_id")
        bkey = _check_id(batch_key, "batch_key")
        _check_id(provider, "provider", required=True)
        _check_id(route_id, "route_id", required=True)
        _check_id(model_id, "model_id", required=True)
        if role not in ROLES:
            raise LedgerValidationError(f"Invalid role: {role!r}")
        op_kind = role if operation_kind is None else operation_kind
        if op_kind not in OPERATION_KINDS:
            raise LedgerValidationError(f"Invalid operation_kind: {op_kind!r}")
        if funding_source not in FUNDING_SOURCES:
            raise LedgerValidationError(f"Invalid funding_source: {funding_source!r}")
        resolved_owner = funding_source if owner_type is None else owner_type
        if resolved_owner not in FUNDING_SOURCES:
            raise LedgerValidationError(f"Invalid owner_type: {resolved_owner!r}")
        if not isinstance(is_credit_fallback, bool):
            raise LedgerValidationError("is_credit_fallback must be a bool")
        est_pico = _check_pico(estimated_pico, "estimated_pico", allow_none=False)
        fx = fx_rule or FxConversionRule()
        fx.validate()

        now = float(self.clock())
        # Postgres: two servers may reserve at once, so (1) one idempotency key at a time, (2) one reservation at a
        # time per client (its budget row is locked), (3) one at a time system-wide while a system cap exists (the
        # global row is locked). Always in that order, so they cannot deadlock. SQLite's BEGIN IMMEDIATE did all of it.
        with self._tx(lock=f"ledger:idem:{idem}" if self._pg else None) as conn:
            budget = conn.execute("SELECT * FROM tenant_budgets WHERE tenant_id=?" +
                                  (" FOR UPDATE" if self._pg else ""), (tid,)).fetchone()
            # 1. Exact idempotency lookup
            existing = conn.execute(
                "SELECT * FROM gateway_reservations WHERE idempotency_key=?", (idem,)
            ).fetchone()
            if existing is not None:
                expected = (
                    existing["tenant_id"],
                    existing["agent_id"],
                    existing["role"],
                    existing["operation_kind"],
                    existing["provider"],
                    existing["route_id"],
                    existing["model_id"],
                    existing["owner_type"],
                    existing["funding_source"],
                    bool(existing["is_credit_fallback"]),
                    int(existing["estimated_pico"]),
                    existing["batch_key"],
                )
                given = (
                    tid, aid, role, op_kind, provider, route_id, model_id,
                    resolved_owner, funding_source, is_credit_fallback, est_pico, bkey,
                )
                if expected != given:
                    raise IdempotencyConflictError(
                        f"Idempotency key {idem!r} already exists with different parameters"
                    )
                return _row_to_reservation(existing, already_existed=True)

            # 2. Batch de-duplication (never double-count batched operations)
            if bkey is not None:
                existing_batch = conn.execute(
                    "SELECT * FROM gateway_reservations WHERE tenant_id=? AND batch_key=?",
                    (tid, bkey),
                ).fetchone()
                if existing_batch is not None:
                    return _row_to_reservation(existing_batch, already_existed=True)

            if budget is None:
                raise BudgetNotConfiguredError(f"No budget configured for tenant={tid!r}")

            # The system cap is read (and, on Postgres, its row locked) BEFORE the totals are summed, so the sum
            # sees every reservation another process committed before it released that lock.
            gmeta = conn.execute("SELECT global_cap_pico FROM global_budget_meta WHERE id=1").fetchone()
            if self._pg and gmeta is not None and gmeta["global_cap_pico"] is not None:
                gmeta = conn.execute("SELECT global_cap_pico FROM global_budget_meta WHERE id=1 FOR UPDATE").fetchone()

            tz_name = budget["budget_timezone"]
            day_key, month_key = period_keys_for_ts(now, tz_name)
            totals = self._compute_totals(conn, tid, day_key=day_key, month_key=month_key,
                                          system=gmeta is not None and gmeta["global_cap_pico"] is not None)

            # 3. Halt & unresolved exposure guards (never reset at midnight).
            # Playground unresolved exposures still count in total spending caps above,
            # but only halt Playground test calls — never live customer chats.
            is_playground = playground_ids.is_test_agent_id(aid)
            blocking_unresolved = totals["unresolved_count"] if is_playground else totals["live_unresolved_count"]
            if budget["halted"]:
                reason = budget["halt_reason"] or "halted"
                if reason == "unresolved_billing":
                    if blocking_unresolved > 0:
                        raise UnresolvedExposureError(
                            f"Tenant {tid!r} halted due to {blocking_unresolved} unresolved exposure(s)"
                        )
                else:
                    raise LedgerHaltedError(f"Tenant {tid!r} budget is halted ({reason})")

            if budget["halt_on_unresolved"] and blocking_unresolved > 0:
                raise UnresolvedExposureError(
                    f"Tenant {tid!r} has {blocking_unresolved} unresolved reservation(s) "
                    f"({totals['unresolved_exposure_pico']} pico held); dependent retries halted"
                )

            # 4. Global system cap (always enforced — emergency cannot breach system global cap)
            sys_global_cap = gmeta["global_cap_pico"] if gmeta else None
            if sys_global_cap is not None and totals["system_global_pico"] + est_pico > int(sys_global_cap):
                raise BudgetExceededError("system_global_cap_exceeded")

            # 4b. Credit fallback cap (always enforced on credit-fallback reservations)
            cfb_cap = budget["credit_fallback_limit_pico"]
            if is_credit_fallback and cfb_cap is not None:
                if totals["credit_fallback_committed_pico"] + est_pico > int(cfb_cap):
                    raise BudgetExceededError("credit_fallback_limit_exceeded")

            # 5. Ordinary limits check
            daily_cap = budget["daily_limit_pico"]
            monthly_cap = budget["monthly_limit_pico"]
            tenant_gcap = budget["global_cap_pico"]
            emerg_cap = int(budget["emergency_allowance_pico"])

            ordinary_exceeded_reason: str | None = None
            if daily_cap is not None and totals["daily_ordinary_pico"] + est_pico > int(daily_cap):
                ordinary_exceeded_reason = "daily_limit_exceeded"
            elif monthly_cap is not None and totals["monthly_ordinary_pico"] + est_pico > int(monthly_cap):
                ordinary_exceeded_reason = "monthly_limit_exceeded"
            elif tenant_gcap is not None and totals["tenant_global_ordinary_pico"] + est_pico > int(tenant_gcap):
                ordinary_exceeded_reason = "global_limit_exceeded"

            allowance_bucket = "ordinary"
            if ordinary_exceeded_reason is not None:
                if not allow_emergency or emerg_cap <= 0:
                    raise BudgetExceededError(ordinary_exceeded_reason)
                if totals["emergency_committed_pico"] + est_pico > emerg_cap:
                    raise BudgetExceededError("emergency_allowance_exceeded")
                allowance_bucket = "emergency"

            res_id = f"res-{uuid4().hex}"
            owner = self._reservation_owner
            if owner is not None and self._claim_reservation_owner(conn, owner):
                raise _OwnershipLostError("PostgreSQL reservation ownership was lost")
            owner_column, owner_placeholder = (", startup_owner", ", ?") if owner is not None else ("", "")
            conn.execute(
                f"""INSERT INTO gateway_reservations (
                       reservation_id, idempotency_key, tenant_id, agent_id, worker_id,
                       request_id, batch_key, operation_kind, role, provider, route_id, model_id,
                       owner_type, funding_source, allowance_bucket, is_credit_fallback,
                       budget_timezone, day_key, month_key, estimated_pico, actual_pico,
                       cached_input_tokens, upstream_byok_cost_pico, gateway_fee_pico,
                       cache_cost_pico, fx_currency, fx_rate_to_usd, fx_source, fx_effective_at,
                       state, usage_json, error_code, http_status, reconciliation_action,
                       created_at, updated_at{owner_column}
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, 0, 0, 0, ?, ?, ?, ?, 'reserved', NULL, NULL, NULL, NULL, ?, ?{owner_placeholder})""",
                (
                    res_id,
                    idem,
                    tid,
                    aid,
                    wid,
                    rid,
                    bkey,
                    op_kind,
                    role,
                    provider,
                    route_id,
                    model_id,
                    resolved_owner,
                    funding_source,
                    allowance_bucket,
                    int(is_credit_fallback),
                    tz_name,
                    day_key,
                    month_key,
                    est_pico,
                    fx.currency,
                    fx.usd_per_unit,
                    fx.source,
                    fx.effective_at,
                    now,
                    now,
                    *((owner,) if owner is not None else ()),
                ),
            )
            self._record_event(
                conn,
                event_id=None,
                reservation_id=res_id,
                tenant_id=tid,
                prior_state="none",
                new_state="reserved",
                reason_code=f"bucket_{allowance_bucket}",
                now=now,
            )
            row = conn.execute(
                "SELECT * FROM gateway_reservations WHERE reservation_id=?", (res_id,)
            ).fetchone()
            return _row_to_reservation(row, already_existed=False)

    # ------------------------------------------------------------------
    # Settlement / Hold / Unbilled 429 / Reconciliation
    # ------------------------------------------------------------------

    def _find(self, conn: sqlite3.Connection, reservation_id: str) -> sqlite3.Row:
        # Inside a Postgres transaction the row is locked, so two processes settling one reservation take turns
        # (the second then sees the first one's state: "already_settled"), as BEGIN IMMEDIATE made them in SQLite.
        lock = " FOR UPDATE" if isinstance(conn, release_b_pg.PgTx) else ""
        row = conn.execute(
            "SELECT * FROM gateway_reservations WHERE reservation_id=? OR idempotency_key=?" + lock,
            (reservation_id, reservation_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown reservation: {reservation_id!r}")
        return row

    def _event_exists(self, conn: sqlite3.Connection, event_id: str | None) -> bool:
        if not event_id:
            return False
        return (
            conn.execute(
                "SELECT 1 FROM gateway_settlement_events WHERE event_id=?", (event_id,)
            ).fetchone()
            is not None
        )

    def _result_from_row(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        status: str,
        event_id: str | None = None,
    ) -> SettlementResult:
        b = conn.execute(
            "SELECT halted FROM tenant_budgets WHERE tenant_id=?", (row["tenant_id"],)
        ).fetchone()
        return SettlementResult(
            reservation_id=row["reservation_id"],
            tenant_id=row["tenant_id"],
            status=status,
            state=row["state"],
            estimated_pico=int(row["estimated_pico"]),
            actual_pico=int(row["actual_pico"]) if row["actual_pico"] is not None else None,
            upstream_byok_cost_pico=int(row["upstream_byok_cost_pico"]),
            gateway_fee_pico=int(row["gateway_fee_pico"]),
            cache_cost_pico=int(row["cache_cost_pico"]),
            error_code=row["error_code"],
            halted=bool(b["halted"]) if b else False,
            event_id=event_id,
        )

    def mark_unresolved(
        self,
        reservation_id: str,
        *,
        error_code: str = "unknown_billing",
        http_status: int | None = None,
        event_id: str | None = None,
    ) -> SettlementResult:
        code = _check_code(error_code, "error_code", default="unknown_billing")
        now = float(self.clock())
        with self._tx() as conn:
            row = self._find(conn, reservation_id)
            if self._event_exists(conn, event_id):
                return self._result_from_row(conn, row, status=f"already_{row['state']}", event_id=event_id)
            prior = row["state"]
            if prior in TERMINAL_STATES:
                return self._result_from_row(conn, row, status=f"already_{prior}")
            if prior == "unresolved":
                return self._result_from_row(conn, row, status="already_unresolved")
            conn.execute(
                """UPDATE gateway_reservations
                   SET state='unresolved', error_code=?, http_status=?, updated_at=?
                   WHERE reservation_id=?""",
                (code, http_status, now, row["reservation_id"]),
            )
            eid = self._record_event(
                conn,
                event_id=event_id,
                reservation_id=row["reservation_id"],
                tenant_id=row["tenant_id"],
                prior_state=prior,
                new_state="unresolved",
                http_status=http_status,
                error_code=code,
                now=now,
            )
            updated = self._find(conn, row["reservation_id"])
            return self._result_from_row(conn, updated, status="unresolved", event_id=eid)

    def settle(
        self,
        reservation_id: str,
        *,
        usage: dict[str, Any] | None = None,
        actual_pico: int | None = None,
        cached_input_tokens: int = 0,
        upstream_byok_cost_pico: int = 0,
        gateway_fee_pico: int = 0,
        cache_cost_pico: int = 0,
        http_status: int = 200,
        embedded_error: bool = False,
        error_code: str | None = None,
        event_id: str | None = None,
        actor_id: str | None = None,
        reconciliation_action: str | None = None,
    ) -> SettlementResult:
        now = float(self.clock())
        with self._tx() as conn:
            row = self._find(conn, reservation_id)
            if self._event_exists(conn, event_id):
                return self._result_from_row(conn, row, status=f"already_{row['state']}", event_id=event_id)
            prior = row["state"]
            if prior in TERMINAL_STATES and reconciliation_action is None:
                return self._result_from_row(conn, row, status=f"already_{prior}")

            # Fail closed on non-200, embedded error, or missing/invalid usage.
            if embedded_error or http_status != 200:
                code = _check_code(
                    error_code,
                    "error_code",
                    default="http_200_embedded_error" if embedded_error else f"http_{http_status}",
                )
                if prior == "unresolved":
                    return self._result_from_row(conn, row, status="already_unresolved")
                conn.execute(
                    """UPDATE gateway_reservations
                       SET state='unresolved', error_code=?, http_status=?, updated_at=?
                       WHERE reservation_id=?""",
                    (code, http_status, now, row["reservation_id"]),
                )
                eid = self._record_event(
                    conn,
                    event_id=event_id,
                    reservation_id=row["reservation_id"],
                    tenant_id=row["tenant_id"],
                    prior_state=prior,
                    new_state="unresolved",
                    http_status=http_status,
                    error_code=code,
                    actor_id=actor_id,
                    now=now,
                )
                return self._result_from_row(conn, self._find(conn, row["reservation_id"]), status="unresolved", event_id=eid)

            clean_usage = None
            if usage is not None:
                clean_usage, usage_err = sanitize_usage(usage)
                if usage_err is not None:
                    conn.execute(
                        """UPDATE gateway_reservations
                           SET state='unresolved', error_code=?, http_status=?, updated_at=?
                           WHERE reservation_id=?""",
                        (usage_err, http_status, now, row["reservation_id"]),
                    )
                    eid = self._record_event(
                        conn,
                        event_id=event_id,
                        reservation_id=row["reservation_id"],
                        tenant_id=row["tenant_id"],
                        prior_state=prior,
                        new_state="unresolved",
                        http_status=http_status,
                        error_code=usage_err,
                        actor_id=actor_id,
                        now=now,
                    )
                    return self._result_from_row(conn, self._find(conn, row["reservation_id"]), status="unresolved", event_id=eid)

            cached_toks = _check_pico(cached_input_tokens, "cached_input_tokens", allow_none=False) or 0
            byok_pico = _check_pico(upstream_byok_cost_pico, "upstream_byok_cost_pico", allow_none=False) or 0
            gfee_pico = _check_pico(gateway_fee_pico, "gateway_fee_pico", allow_none=False) or 0
            cache_pico = _check_pico(cache_cost_pico, "cache_cost_pico", allow_none=False) or 0
            if actual_pico is None:
                if row["funding_source"] == "customer_byok" and (byok_pico > 0 or gfee_pico > 0):
                    total_pico = byok_pico + gfee_pico
                else:
                    # Missing explicit cost on HTTP 200 -> hold full reservation unresolved!
                    conn.execute(
                        """UPDATE gateway_reservations
                           SET state='unresolved', error_code='missing_cost', http_status=?, usage_json=?, updated_at=?
                           WHERE reservation_id=?""",
                        (http_status, json.dumps(clean_usage) if clean_usage else None, now, row["reservation_id"]),
                    )
                    eid = self._record_event(
                        conn,
                        event_id=event_id,
                        reservation_id=row["reservation_id"],
                        tenant_id=row["tenant_id"],
                        prior_state=prior,
                        new_state="unresolved",
                        http_status=http_status,
                        error_code="missing_cost",
                        actor_id=actor_id,
                        now=now,
                    )
                    return self._result_from_row(conn, self._find(conn, row["reservation_id"]), status="unresolved", event_id=eid)
            else:
                total_pico = _check_pico(actual_pico, "actual_pico", allow_none=False) or 0

            est_pico = int(row["estimated_pico"])
            new_state = "overrun" if total_pico > est_pico else "settled"
            code = "actual_exceeded_estimate" if new_state == "overrun" else _check_code(error_code, "error_code")

            conn.execute(
                """UPDATE gateway_reservations
                   SET state=?, actual_pico=?, cached_input_tokens=?, upstream_byok_cost_pico=?,
                       gateway_fee_pico=?, cache_cost_pico=?, usage_json=?, error_code=?,
                       http_status=?, reconciliation_action=?, updated_at=?
                   WHERE reservation_id=?""",
                (
                    new_state,
                    total_pico,
                    cached_toks,
                    byok_pico,
                    gfee_pico,
                    cache_pico,
                    json.dumps(clean_usage) if clean_usage else row["usage_json"],
                    code,
                    http_status,
                    reconciliation_action,
                    now,
                    row["reservation_id"],
                ),
            )
            if new_state == "overrun" and not playground_ids.is_test_agent_id(row["agent_id"]):
                conn.execute(
                    "UPDATE tenant_budgets SET halted=1, halt_reason='overrun', updated_at=? WHERE tenant_id=?",
                    (now, row["tenant_id"]),
                )
            eid = self._record_event(
                conn,
                event_id=event_id,
                reservation_id=row["reservation_id"],
                tenant_id=row["tenant_id"],
                prior_state=prior,
                new_state=new_state,
                reconciliation_action=reconciliation_action,
                actual_pico=total_pico,
                upstream_byok_cost_pico=byok_pico,
                gateway_fee_pico=gfee_pico,
                cache_cost_pico=cache_pico,
                http_status=http_status,
                error_code=code,
                actor_id=actor_id,
                now=now,
            )
            return self._result_from_row(conn, self._find(conn, row["reservation_id"]), status=new_state, event_id=eid)

    def release_unbilled_429(
        self,
        reservation_id: str,
        *,
        http_status: int = 429,
        has_charge: bool = False,
        embedded_error: bool = False,
        event_id: str | None = None,
        actor_id: str | None = None,
        reconciliation_action: str | None = None,
    ) -> SettlementResult:
        """Release ONLY on confirmed unbilled HTTP 429 with zero charge and no embedded error."""
        now = float(self.clock())
        with self._tx() as conn:
            row = self._find(conn, reservation_id)
            if self._event_exists(conn, event_id):
                return self._result_from_row(conn, row, status=f"already_{row['state']}", event_id=event_id)
            prior = row["state"]
            if prior == "released_unbilled":
                return self._result_from_row(conn, row, status="already_released_unbilled")
            if prior in ("settled", "overrun"):
                return self._result_from_row(conn, row, status=f"already_{prior}")

            if http_status != 429 or has_charge or embedded_error:
                reason = (
                    "rate_limited_embedded_error"
                    if embedded_error
                    else "rate_limited_with_charge"
                    if has_charge
                    else f"invalid_release_status_{http_status}"
                )
                conn.execute(
                    """UPDATE gateway_reservations
                       SET state='unresolved', error_code=?, http_status=?, updated_at=?
                       WHERE reservation_id=?""",
                    (reason, http_status, now, row["reservation_id"]),
                )
                eid = self._record_event(
                    conn,
                    event_id=event_id,
                    reservation_id=row["reservation_id"],
                    tenant_id=row["tenant_id"],
                    prior_state=prior,
                    new_state="unresolved",
                    reconciliation_action=reconciliation_action,
                    http_status=http_status,
                    error_code=reason,
                    actor_id=actor_id,
                    now=now,
                )
                return self._result_from_row(conn, self._find(conn, row["reservation_id"]), status="unresolved", event_id=eid)

            conn.execute(
                """UPDATE gateway_reservations
                   SET state='released_unbilled', actual_pico=0, error_code='http_429_unbilled',
                       http_status=429, reconciliation_action=?, updated_at=?
                   WHERE reservation_id=?""",
                (reconciliation_action, now, row["reservation_id"]),
            )
            eid = self._record_event(
                conn,
                event_id=event_id,
                reservation_id=row["reservation_id"],
                tenant_id=row["tenant_id"],
                prior_state=prior,
                new_state="released_unbilled",
                reconciliation_action=reconciliation_action,
                actual_pico=0,
                http_status=429,
                error_code="http_429_unbilled",
                actor_id=actor_id,
                now=now,
            )
            return self._result_from_row(conn, self._find(conn, row["reservation_id"]), status="released_unbilled", event_id=eid)

    def release_pre_dispatch_cancelled(
        self,
        reservation_id: str,
        *,
        reason_code: str = "pre_dispatch_cancelled",
        event_id: str | None = None,
    ) -> SettlementResult:
        """Release a reservation that was NEVER dispatched to a provider transport."""
        code = _check_code(reason_code, "reason_code", default="pre_dispatch_cancelled")
        now = float(self.clock())
        with self._tx() as conn:
            row = self._find(conn, reservation_id)
            if self._event_exists(conn, event_id):
                return self._result_from_row(conn, row, status=f"already_{row['state']}", event_id=event_id)
            prior = row["state"]
            if prior == "released_unbilled":
                return self._result_from_row(conn, row, status="already_released_unbilled")
            if prior != "reserved":
                raise LedgerValidationError(
                    f"Cannot cancel reservation in state={prior!r}; only 'reserved' pre-dispatch rows allowed"
                )
            conn.execute(
                """UPDATE gateway_reservations
                   SET state='released_unbilled', actual_pico=0, error_code=?, updated_at=?
                   WHERE reservation_id=?""",
                (code, now, row["reservation_id"]),
            )
            eid = self._record_event(
                conn,
                event_id=event_id,
                reservation_id=row["reservation_id"],
                tenant_id=row["tenant_id"],
                prior_state=prior,
                new_state="released_unbilled",
                actual_pico=0,
                error_code=code,
                reason_code=code,
                now=now,
            )
            return self._result_from_row(conn, self._find(conn, row["reservation_id"]), status="released_unbilled", event_id=eid)

    def reconcile(
        self,
        reservation_id: str,
        *,
        action: Literal["accept_full", "reconcile_actual", "release_unbilled_429"],
        actor_id: str,
        reason_code: str,
        actual_pico: int | None = None,
        cached_input_tokens: int = 0,
        upstream_byok_cost_pico: int = 0,
        gateway_fee_pico: int = 0,
        cache_cost_pico: int = 0,
        http_status: int | None = None,
        has_charge: bool = False,
        embedded_error: bool = False,
        event_id: str | None = None,
    ) -> SettlementResult:
        if action not in RECONCILE_ACTIONS:
            raise LedgerValidationError(f"Unsupported reconciliation action: {action!r}")
        _check_id(actor_id, "actor_id", required=True)
        _check_code(reason_code, "reason_code")

        if action == "accept_full":
            res = self.get_reservation(reservation_id)
            if res.state in TERMINAL_STATES:
                return SettlementResult(
                    reservation_id=res.reservation_id,
                    tenant_id=res.tenant_id,
                    status=f"already_{res.state}",
                    state=res.state,
                    estimated_pico=res.estimated_pico,
                    actual_pico=res.actual_pico,
                    upstream_byok_cost_pico=res.upstream_byok_cost_pico,
                    gateway_fee_pico=res.gateway_fee_pico,
                    cache_cost_pico=res.cache_cost_pico,
                    error_code=res.error_code,
                    halted=False,
                    event_id=event_id,
                )
            return self.settle(
                reservation_id,
                actual_pico=res.estimated_pico,
                upstream_byok_cost_pico=res.estimated_pico if res.funding_source == "customer_byok" else 0,
                gateway_fee_pico=0,
                cache_cost_pico=cache_cost_pico,
                http_status=200,
                embedded_error=False,
                error_code=reason_code,
                event_id=event_id,
                actor_id=actor_id,
                reconciliation_action="accept_full",
            )
        if action == "reconcile_actual":
            if actual_pico is None and upstream_byok_cost_pico == 0 and gateway_fee_pico == 0:
                raise LedgerValidationError("reconcile_actual requires actual_pico or BYOK/fee breakdown")
            res = self.get_reservation(reservation_id)
            if res.state in TERMINAL_STATES:
                return SettlementResult(
                    reservation_id=res.reservation_id,
                    tenant_id=res.tenant_id,
                    status=f"already_{res.state}",
                    state=res.state,
                    estimated_pico=res.estimated_pico,
                    actual_pico=res.actual_pico,
                    upstream_byok_cost_pico=res.upstream_byok_cost_pico,
                    gateway_fee_pico=res.gateway_fee_pico,
                    cache_cost_pico=res.cache_cost_pico,
                    error_code=res.error_code,
                    halted=False,
                    event_id=event_id,
                )
            return self.settle(
                reservation_id,
                actual_pico=actual_pico,
                upstream_byok_cost_pico=upstream_byok_cost_pico,
                gateway_fee_pico=gateway_fee_pico,
                cache_cost_pico=cache_cost_pico,
                http_status=200,
                embedded_error=False,
                error_code=reason_code,
                event_id=event_id,
                actor_id=actor_id,
                reconciliation_action="reconcile_actual",
            )
        return self.release_unbilled_429(
            reservation_id,
            http_status=429 if http_status is None else http_status,
            has_charge=has_charge,
            embedded_error=embedded_error,
            event_id=event_id,
            actor_id=actor_id,
            reconciliation_action="release_unbilled_429",
        )

    # ------------------------------------------------------------------
    # Crash / Restart recovery
    # ------------------------------------------------------------------

    def recover_on_restart(
        self,
        *,
        tenant_id: str | None = None,
        stale_after_seconds: float = 0.0,
        active_worker_ids: Iterable[str] = (),
        skip_unowned: bool = False,
        skip_locked: bool = False,
    ) -> list[str]:
        """Hold orphaned reservations. At a rolling upgrade, unowned rows may still be live."""
        try:
            self._keep_ownership()
        except LedgerHaltedError:
            logger.warning("release_b ledger: could not take reservation ownership back; the next pass tries again")
        now = float(self.clock())
        cutoff = now - max(0.0, float(stale_after_seconds))
        active = frozenset(active_worker_ids)
        moved: list[str] = []
        query = "SELECT * FROM gateway_reservations WHERE state='reserved' AND created_at<=?"
        params = (cutoff,)
        if tenant_id is not None:
            query += " AND tenant_id=?"
            params += (tenant_id,)
        if self._pg and skip_unowned:
            query += " AND startup_owner IS NOT NULL"
        query += self._claim_tail
        if self._pg and skip_locked:
            query += " SKIP LOCKED"
        with self._tx() as conn:
            rows = conn.execute(query, params).fetchall()
            orphaned: dict[int, bool] = {}
            for r in rows:
                if r["worker_id"] and r["worker_id"] in active:
                    continue
                if self._pg:
                    owner = r["startup_owner"]
                    if owner is not None:
                        if owner == self._reservation_owner and not self._owner_closed:
                            continue            # this server is running, so its own calls are not orphans
                        if owner not in orphaned:
                            orphaned[owner] = self._claim_reservation_owner(conn, owner)
                        if not orphaned[owner]:
                            continue
                conn.execute(
                    """UPDATE gateway_reservations
                       SET state='unresolved', error_code='orphaned_on_restart', updated_at=?
                       WHERE reservation_id=?""",
                    (now, r["reservation_id"]),
                )
                self._record_event(
                    conn,
                    event_id=None,
                    reservation_id=r["reservation_id"],
                    tenant_id=r["tenant_id"],
                    prior_state="reserved",
                    new_state="unresolved",
                    error_code="orphaned_on_restart",
                    now=now,
                )
                moved.append(r["reservation_id"])
        return moved

    # ------------------------------------------------------------------
    # Hard-stop pending write queue metadata (no plaintext, no dup replay)
    # ------------------------------------------------------------------

    def enqueue_pending_write(
        self,
        *,
        operation_id: str,
        tenant_id: str,
        agent_id: str,
        request_id: str,
        role: str,
        model_id: str,
        reason_code: str,
        batch_key: str | None = None,
    ) -> tuple[PendingWriteEntry, bool]:
        """Persist queued write metadata during hard stop. Returns ``(entry, created)``."""
        oid = _check_id(operation_id, "operation_id", required=True)
        tid = _check_id(tenant_id, "tenant_id", required=True)
        aid = _check_id(agent_id, "agent_id", required=True)
        rid = _check_id(request_id, "request_id", required=True)
        bkey = _check_id(batch_key, "batch_key")
        _check_id(model_id, "model_id", required=True)
        rc = _check_code(reason_code, "reason_code", default="hard_stop")
        if role not in ROLES:
            raise LedgerValidationError(f"Invalid role: {role!r}")
        now = float(self.clock())
        with self._tx(tenant=tid, lock=f"ledger:pwq:{oid}" if self._pg else None) as conn:
            existing = conn.execute(
                "SELECT * FROM pending_write_queue WHERE operation_id=?", (oid,)
            ).fetchone()
            if existing is not None:
                return _row_to_pending(existing), False
            conn.execute(
                """INSERT INTO pending_write_queue (
                       operation_id, tenant_id, agent_id, request_id, batch_key,
                       role, model_id, reason_code, status, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)""",
                (oid, tid, aid, rid, bkey, role, model_id, rc, now, now),
            )
            row = conn.execute(
                "SELECT * FROM pending_write_queue WHERE operation_id=?", (oid,)
            ).fetchone()
            return _row_to_pending(row), True

    def list_pending_writes(
        self,
        tenant_id: str,
        *,
        agent_id: str | None = None,
        status: str | None = None,
    ) -> list[PendingWriteEntry]:
        with closing(self._connect()) as conn:
            clauses = ["tenant_id=?"]
            params: list[Any] = [tenant_id]
            if agent_id is not None:
                clauses.append("agent_id=?")
                params.append(agent_id)
            if status is not None:
                clauses.append("status=?")
                params.append(status)
            sql = (f"SELECT * FROM pending_write_queue WHERE {' AND '.join(clauses)} "
                   f"ORDER BY created_at ASC, {self._tie} ASC")
            return [_row_to_pending(r) for r in conn.execute(sql, params).fetchall()]

    # ------------------------------------------------------------------
    # Reads & Summaries
    # ------------------------------------------------------------------

    def list_unresolved(self, tenant_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """Held ('maybe billed') charges of one client, oldest first. While any is held, the client's
        Release B calls stop; an Anril admin settles each with reconcile()."""
        tid = _check_id(tenant_id, "tenant_id", required=True)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT reservation_id, agent_id, role, provider, route_id, model_id, estimated_pico, "
                "error_code, http_status, created_at FROM gateway_reservations "
                "WHERE tenant_id=? AND state='unresolved' ORDER BY created_at, " + self._tie + " LIMIT ?",
                (tid, max(1, min(int(limit), 1000)))).fetchall()
        return [dict(r) for r in rows]

    def list_for_agent(self, tenant_id: str, agent_id: str, *, prefix: bool = False,
                       since: float | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        """Read only: the newest reservations of one agent of a client (prefix=True: of every agent whose
        id starts with agent_id), newest first. since: only those created at or after this Unix time."""
        tid = _check_id(tenant_id, "tenant_id", required=True)
        aid = _check_id(agent_id, "agent_id", required=True)
        where = "agent_id=?"
        if prefix:   # "_" and "%" are LIKE wildcards: match them as written
            where = "agent_id LIKE ? ESCAPE '!'"
            aid = aid.replace("!", "!!").replace("_", "!_").replace("%", "!%") + "%"
        args: list[Any] = [tid, aid]
        if since is not None:
            where += " AND created_at>=?"
            args.append(float(since))
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT reservation_id, agent_id, role, operation_kind, model_id, state, estimated_pico, "
                "actual_pico, cached_input_tokens, usage_json, error_code, created_at, updated_at "
                "FROM gateway_reservations WHERE tenant_id=? AND " + where
                + " ORDER BY created_at DESC, " + self._tie + " DESC LIMIT ?",
                (*args, max(1, min(int(limit), 5000)))).fetchall()
        return [dict(r) for r in rows]

    def get_reservation(self, reservation_id: str) -> LedgerReservation:
        with closing(self._connect()) as conn:
            return _row_to_reservation(self._find(conn, reservation_id))

    def list_events(self, reservation_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT event_id, reservation_id, tenant_id, prior_state, new_state, reconciliation_action, "
                "actual_pico, upstream_byok_cost_pico, gateway_fee_pico, cache_cost_pico, http_status, error_code, "
                "actor_id, reason_code, created_at FROM gateway_settlement_events WHERE reservation_id=? "
                f"ORDER BY created_at ASC, {self._tie} ASC",
                (reservation_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def summary(self, tenant_id: str, *, at_ts: float | None = None) -> dict[str, Any]:
        ts = float(self.clock()) if at_ts is None else float(at_ts)
        with closing(self._connect()) as conn:
            budget = conn.execute("SELECT * FROM tenant_budgets WHERE tenant_id=?", (tenant_id,)).fetchone()
            if budget is None:
                raise BudgetNotConfiguredError(f"No budget configured for tenant={tenant_id!r}")
            gmeta = conn.execute("SELECT global_cap_pico FROM global_budget_meta WHERE id=1").fetchone()
            sys_gcap = int(gmeta["global_cap_pico"]) if gmeta and gmeta["global_cap_pico"] is not None else None
            tz_name = budget["budget_timezone"]
            day_key, month_key = period_keys_for_ts(ts, tz_name)
            t = self._compute_totals(conn, tenant_id, day_key=day_key, month_key=month_key)

            daily_cap = int(budget["daily_limit_pico"]) if budget["daily_limit_pico"] is not None else None
            monthly_cap = int(budget["monthly_limit_pico"]) if budget["monthly_limit_pico"] is not None else None
            tenant_gcap = int(budget["global_cap_pico"]) if budget["global_cap_pico"] is not None else None
            emerg_cap = int(budget["emergency_allowance_pico"])
            cfb_cap = (
                int(budget["credit_fallback_limit_pico"])
                if budget["credit_fallback_limit_pico"] is not None
                else None
            )

            def _rem(cap: int | None, used: int) -> int | None:
                return None if cap is None else max(0, cap - used)

            def _pct(cap: int | None, used: int) -> float | None:
                if cap is None:
                    return None
                if cap == 0:
                    return 100.0 if used > 0 else 0.0
                return round((used / cap) * 100.0, 2)

            return {
                "tenant_id": tenant_id,
                "budget_timezone": tz_name,
                "day_key": day_key,
                "month_key": month_key,
                "daily_limit_pico": daily_cap,
                "daily_committed_pico": t["daily_ordinary_pico"],
                "daily_remaining_pico": _rem(daily_cap, t["daily_ordinary_pico"]),
                "daily_used_pct": _pct(daily_cap, t["daily_ordinary_pico"]),
                "monthly_limit_pico": monthly_cap,
                "monthly_committed_pico": t["monthly_ordinary_pico"],
                "monthly_remaining_pico": _rem(monthly_cap, t["monthly_ordinary_pico"]),
                "monthly_used_pct": _pct(monthly_cap, t["monthly_ordinary_pico"]),
                "tenant_global_limit_pico": tenant_gcap,
                "tenant_global_committed_pico": t["tenant_global_ordinary_pico"],
                "tenant_global_remaining_pico": _rem(tenant_gcap, t["tenant_global_ordinary_pico"]),
                "system_global_limit_pico": sys_gcap,
                "system_global_committed_pico": t["system_global_pico"],
                "system_global_remaining_pico": _rem(sys_gcap, t["system_global_pico"]),
                "emergency_allowance_pico": emerg_cap,
                "emergency_committed_pico": t["emergency_committed_pico"],
                "emergency_remaining_pico": _rem(emerg_cap, t["emergency_committed_pico"]),
                "emergency_used_pct": _pct(emerg_cap, t["emergency_committed_pico"]) if emerg_cap > 0 else None,
                "credit_fallback_limit_pico": cfb_cap,
                "credit_fallback_committed_pico": t["credit_fallback_committed_pico"],
                "credit_fallback_remaining_pico": _rem(cfb_cap, t["credit_fallback_committed_pico"]),
                "credit_fallback_used_pct": _pct(cfb_cap, t["credit_fallback_committed_pico"]) if cfb_cap is not None else None,
                "unresolved_exposure_pico": t["unresolved_exposure_pico"],
                "unresolved_count": t["unresolved_count"],
                "reserved_pico": t["reserved_pico"],
                "cached_input_tokens": t["cached_input_tokens"],
                "upstream_byok_cost_pico": t["upstream_byok_cost_pico"],
                "gateway_fee_pico": t["gateway_fee_pico"],
                "cache_cost_pico": t["cache_cost_pico"],
                "halt_on_unresolved": bool(budget["halt_on_unresolved"]),
                "halted": bool(budget["halted"]),
                "halt_reason": budget["halt_reason"],
            }

    # ------------------------------------------------------------------
    # Internal alert dedup persistence (shared durable SQLite DB)
    # ------------------------------------------------------------------

    def record_alert_once(
        self,
        *,
        tenant_id: str,
        period_scope: str,
        period_key: str,
        threshold_pct: int,
        used_pct: float,
        delivery_status: Literal["sent", "failed"],
        error_code: str | None = None,
    ) -> bool:
        """Insert dedup row atomically. Returns True if newly recorded, False if duplicate."""
        tid = _check_id(tenant_id, "tenant_id", required=True)
        scope = _check_code(period_scope, "period_scope", default="unknown")
        pkey = _check_id(period_key, "period_key", required=True)
        err = _check_code(scrub_secrets(error_code) if error_code else None, "error_code")
        now = float(self.clock())
        with self._tx(tenant=tid) as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO alert_dedup_log (
                       tenant_id, period_scope, period_key, threshold_pct,
                       used_pct, delivery_status, error_code, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (tid, scope, pkey, int(threshold_pct), float(used_pct), delivery_status, err, now),
            )
            return cur.rowcount == 1

    def claim_alert_slot(
        self,
        *,
        tenant_id: str,
        period_scope: str,
        period_key: str,
        threshold_pct: int,
        used_pct: float,
    ) -> bool:
        """Atomically claim a dedup slot before dispatching an alert."""
        return self.record_alert_once(
            tenant_id=tenant_id,
            period_scope=period_scope,
            period_key=period_key,
            threshold_pct=threshold_pct,
            used_pct=used_pct,
            delivery_status="sent",
        )

    def mark_alert_failed(
        self,
        *,
        tenant_id: str,
        period_scope: str,
        period_key: str,
        threshold_pct: int,
        error_code: str,
    ) -> None:
        safe_code = _check_code(scrub_secrets(error_code)[:60], "error_code", default="sink_error")
        with self._tx(tenant=tenant_id) as conn:
            conn.execute(
                """UPDATE alert_dedup_log
                   SET delivery_status='failed', error_code=?
                   WHERE tenant_id=? AND period_scope=? AND period_key=? AND threshold_pct=?""",
                (safe_code, tenant_id, period_scope, period_key, int(threshold_pct)),
            )

    def list_alert_log(self, tenant_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT tenant_id, period_scope, period_key, threshold_pct, used_pct, delivery_status, error_code, "
                f"created_at FROM alert_dedup_log WHERE tenant_id=? ORDER BY created_at ASC, {self._tie} ASC",
                (tenant_id,),
            ).fetchall()
            return [dict(r) for r in rows]
