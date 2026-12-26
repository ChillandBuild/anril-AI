"""Crash-safe SQLite persistent aggregate spending reservation ledger.

Strictly offline-testable; performs no network calls, never auto-increases a cap,
never substitutes a provider or model, and never stores message text.

Monetary math uses exact integer picodollars (1 USD = 10**12 picodollars) rounded
UP (ROUND_CEILING) inside ``BEGIN IMMEDIATE`` transactions so concurrent workers
can never race past the cap or suffer floating-point drift.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
from collections.abc import Iterable
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

UNITS_PER_USD = 1_000_000_000_000  # picodollars (exact for sub-nanodollar per-token rates)
GLOBAL_BUDGET_KEY = "global"

ALLOWED_KINDS = frozenset({"writer", "embedding"})
ALLOWED_ENGINES = frozenset({"ninai", "mem0_native", "mem0_custom"})
ALLOWED_CATEGORIES = frozenset({"semantic", "episodic", "procedural", "all", "native"})
DEFAULT_ALLOWED_PROVIDERS = frozenset({"openrouter", "google", "openai", "anthropic", "gemini"})

STATES = frozenset({"reserved", "settled", "released_unbilled", "unresolved", "overrun"})
TERMINAL_STATES = frozenset({"settled", "released_unbilled", "overrun"})
CONFIRMED_UNBILLED_REASONS = frozenset(
    {
        "http_429",
        "rate_limited",
        "pre_dispatch_cancelled",
        "pre_dispatch_validation_failed",
        "confirmed_unbilled",
    }
)

# Keys that must never appear in usage payloads (guards against plaintext leaks).
_FORBIDDEN_TEXT_KEYS = frozenset(
    {
        "content",
        "text",
        "message",
        "messages",
        "prompt",
        "reply",
        "response",
        "quote",
        "transcript",
        "body",
        "input",
        "output",
        "user_message",
        "assistant_message",
        "system",
        "raw",
        "payload",
    }
)

# Allowed numeric usage keys (flat or nested in _ALLOWED_USAGE_NESTED_KEYS).
_ALLOWED_USAGE_INT_KEYS = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "cache_write_tokens",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "reasoning_tokens",
        "thoughts_tokens",
        "prompt_token_count",
        "candidates_token_count",
        "thoughts_token_count",
        "cached_content_token_count",
        "embedding_tokens",
        "token_count",
    }
)
_ALLOWED_USAGE_COST_KEYS = frozenset(
    {"cost", "cost_usd", "actual_usd", "upstream_inference_cost"}
)
_ALLOWED_USAGE_BOOL_KEYS = frozenset({"is_byok"})
_ALLOWED_USAGE_NESTED_KEYS = frozenset({"prompt_tokens_details", "cost_details", "completion_tokens_details"})
_ERROR_CODE_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,80}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:/@-]{1,160}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS budgets (
    budget_key          TEXT PRIMARY KEY,
    cap_usd             REAL NOT NULL CHECK (cap_usd >= 0),
    cap_pico            INTEGER NOT NULL CHECK (cap_pico >= 0),
    halt_on_unresolved  INTEGER NOT NULL DEFAULT 1 CHECK (halt_on_unresolved IN (0, 1)),
    halted              INTEGER NOT NULL DEFAULT 0 CHECK (halted IN (0, 1)),
    halt_reason         TEXT,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS reservations (
    reservation_id      TEXT PRIMARY KEY,
    idempotency_key     TEXT NOT NULL UNIQUE,
    budget_key          TEXT NOT NULL REFERENCES budgets(budget_key),
    operation_id        TEXT,
    batch_id            TEXT,
    worker_id           TEXT,
    engine              TEXT NOT NULL CHECK (engine IN ('ninai', 'mem0_native', 'mem0_custom')),
    category            TEXT NOT NULL CHECK (category IN ('semantic', 'episodic', 'procedural', 'all', 'native')),
    kind                TEXT NOT NULL CHECK (kind IN ('writer', 'embedding')),
    provider            TEXT NOT NULL,
    model_id            TEXT NOT NULL,
    estimated_usd       REAL NOT NULL CHECK (estimated_usd >= 0),
    estimated_pico      INTEGER NOT NULL CHECK (estimated_pico >= 0),
    actual_usd          REAL,
    actual_pico         INTEGER,
    state               TEXT NOT NULL CHECK (state IN ('reserved', 'settled', 'released_unbilled', 'unresolved', 'overrun')),
    usage_json          TEXT,
    error_code          TEXT,
    http_status         INTEGER,
    created_at          REAL NOT NULL,
    updated_at          REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_reservations_budget_state
    ON reservations(budget_key, state);
CREATE INDEX IF NOT EXISTS idx_reservations_state
    ON reservations(state);
CREATE INDEX IF NOT EXISTS idx_reservations_worker_state
    ON reservations(worker_id, state);

CREATE TABLE IF NOT EXISTS dispatch_claims (
    reservation_id TEXT PRIMARY KEY REFERENCES reservations(reservation_id),
    run_id TEXT NOT NULL,
    claimed_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS settlement_events (
    event_id            TEXT PRIMARY KEY,
    reservation_id      TEXT NOT NULL REFERENCES reservations(reservation_id),
    budget_key          TEXT NOT NULL REFERENCES budgets(budget_key),
    prior_state         TEXT NOT NULL,
    new_state           TEXT NOT NULL,
    actual_usd          REAL,
    actual_pico         INTEGER,
    error_code          TEXT,
    http_status         INTEGER,
    evidence_code       TEXT,
    created_at          REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_settlement_events_reservation
    ON settlement_events(reservation_id, created_at);
"""


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class SpendLedgerError(RuntimeError):
    """Base exception for spend ledger violations."""


class InvalidRequestError(SpendLedgerError, ValueError):
    """Invalid provider, model, amount, identifier, or plaintext payload."""


class IdempotencyConflictError(SpendLedgerError, ValueError):
    """Reused idempotency key with different reservation parameters."""


class BudgetCapError(SpendLedgerError, ValueError):
    """Missing budget or attempted automatic cap increase."""


class BudgetExceededError(SpendLedgerError):
    """Atomic reservation refused because committed spend would exceed the cap."""


class UnresolvedBillingError(SpendLedgerError):
    """Dispatch refused (or release blocked) due to unresolved billing."""


class LedgerHaltedError(SpendLedgerError):
    """Dispatch refused because the ledger/budget is halted after overrun/breach."""


# ---------------------------------------------------------------------------
# Return types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    idempotency_key: str
    budget_key: str
    operation_id: str | None
    batch_id: str | None
    worker_id: str | None
    engine: str
    category: str
    kind: str
    provider: str
    model_id: str
    estimated_usd: float
    actual_usd: float | None
    state: str
    error_code: str | None
    http_status: int | None
    created_at: float
    updated_at: float
    already_existed: bool = False


@dataclass(frozen=True)
class SettlementResult:
    reservation_id: str
    budget_key: str
    status: str  # settled | released_unbilled | unresolved | overrun | already_settled | already_released | already_unresolved
    state: str
    estimated_usd: float
    actual_usd: float | None
    error_code: str | None
    halted: bool
    cap_breached: bool
    event_id: str | None = None


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _to_pico(value: Any, *, field_name: str, allow_zero: bool = True) -> tuple[float, int]:
    """Validate finite non-negative USD amount (rejecting bool, NaN, Inf, negative)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise InvalidRequestError(f"{field_name} must be a finite non-negative number")
    if isinstance(value, float) and not math.isfinite(value):
        raise InvalidRequestError(f"{field_name} must be finite")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise InvalidRequestError(f"{field_name} is not a valid decimal") from exc
    if not dec.is_finite():
        raise InvalidRequestError(f"{field_name} must be finite")
    if dec < 0 or (not allow_zero and dec == 0):
        raise InvalidRequestError(f"{field_name} must be {'non-negative' if allow_zero else 'positive'}")
    pico = int((dec * UNITS_PER_USD).to_integral_value(rounding=ROUND_CEILING))
    return float(pico / UNITS_PER_USD), pico


def _pico_to_usd(pico: int | None) -> float | None:
    if pico is None:
        return None
    return float(Decimal(pico) / Decimal(UNITS_PER_USD))


def _check_id(value: str | None, field_name: str, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise InvalidRequestError(f"{field_name} is required")
        return None
    if not isinstance(value, str) or not _IDENTIFIER_RE.match(value):
        raise InvalidRequestError(f"Invalid {field_name}: must match {_IDENTIFIER_RE.pattern}")
    return value


def _check_error_code(value: str | None, default: str | None = None) -> str | None:
    if value is None:
        return default
    if not isinstance(value, str) or not _ERROR_CODE_RE.match(value):
        raise InvalidRequestError("error_code must be a short ASCII code, never message text")
    return value


def _validate_usage_dict(raw: Any, *, depth: int = 0) -> tuple[dict[str, Any] | None, str | None, int | None]:
    """Strictly validate provider usage dict without ever persisting plaintext.

    Returns ``(sanitized_dict, error_code, extracted_cost_pico)``.
    If ``error_code`` is not None, ``sanitized_dict`` is None and caller MUST mark unresolved.
    """
    if depth > 2:
        return None, "malformed_usage", None
    if not isinstance(raw, dict):
        return None, "malformed_usage", None
    if not raw:
        return None, "missing_usage", None

    # Embedded error inside an HTTP 200 payload is always unresolved (may have been billed).
    if "error" in raw and raw["error"] is not None:
        return None, "http_200_embedded_error", None

    clean: dict[str, Any] = {}
    extracted_cost_pico: int | None = None
    has_metric = False

    for key, val in raw.items():
        if not isinstance(key, str):
            return None, "malformed_usage", None
        lower = key.casefold()
        if lower in _FORBIDDEN_TEXT_KEYS:
            return None, "usage_plaintext_rejected", None
        if lower in _ALLOWED_USAGE_NESTED_KEYS:
            if not isinstance(val, dict):
                return None, "malformed_usage", None
            if not val:
                clean[lower] = {}
                continue
            nested, err, nested_cost = _validate_usage_dict(val, depth=depth + 1)
            if err is not None:
                return None, err, None
            clean[lower] = nested
            if nested_cost is not None and lower == "cost_details":
                # Preserve upstream cost metadata without inventing charges.
                pass
            has_metric = True
        elif lower in _ALLOWED_USAGE_INT_KEYS:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return None, "invalid_usage_value", None
            if isinstance(val, float) and (not math.isfinite(val) or not val.is_integer()):
                return None, "invalid_usage_value", None
            iv = int(val)
            if iv < 0:
                return None, "invalid_usage_value", None
            clean[lower] = iv
            has_metric = True
        elif lower in _ALLOWED_USAGE_COST_KEYS:
            try:
                cost_usd, cost_pico = _to_pico(val, field_name=lower, allow_zero=True)
            except InvalidRequestError:
                return None, "invalid_usage_value", None
            clean[lower] = cost_usd
            if lower in ("actual_usd", "cost_usd", "cost") and extracted_cost_pico is None:
                extracted_cost_pico = cost_pico
            has_metric = True
        elif lower in _ALLOWED_USAGE_BOOL_KEYS:
            if not isinstance(val, bool):
                return None, "invalid_usage_value", None
            clean[lower] = val
        else:
            # Unknown usage fields: reject strings (could leak text) and non-finite/negative numbers.
            if isinstance(val, str):
                return None, "usage_plaintext_rejected", None
            if isinstance(val, bool):
                return None, "invalid_usage_value", None
            if isinstance(val, (int, float, Decimal)):
                try:
                    _to_pico(val, field_name=lower, allow_zero=True)
                except InvalidRequestError:
                    return None, "invalid_usage_value", None
                clean[lower] = float(val) if isinstance(val, Decimal) else val
                has_metric = True
            else:
                return None, "malformed_usage", None

    if not has_metric:
        return None, "missing_usage", None
    return clean, None, extracted_cost_pico


def _row_to_reservation(row: sqlite3.Row, *, already_existed: bool = False) -> Reservation:
    return Reservation(
        reservation_id=row["reservation_id"],
        idempotency_key=row["idempotency_key"],
        budget_key=row["budget_key"],
        operation_id=row["operation_id"],
        batch_id=row["batch_id"],
        worker_id=row["worker_id"],
        engine=row["engine"],
        category=row["category"],
        kind=row["kind"],
        provider=row["provider"],
        model_id=row["model_id"],
        estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
        actual_usd=_pico_to_usd(row["actual_pico"]),
        state=row["state"],
        error_code=row["error_code"],
        http_status=row["http_status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        already_existed=already_existed,
    )


def _empty_bucket() -> dict[str, Any]:
    return {
        "settled_usd": 0.0,
        "reserved_usd": 0.0,
        "unresolved_usd": 0.0,
        "overrun_usd": 0.0,
        "released_unbilled_usd": 0.0,
        "actual_usd": 0.0,
        "estimated_usd": 0.0,
        "committed_usd": 0.0,
        "count": 0,
    }


def _accumulate_bucket(bucket_pico: dict[str, int], row: sqlite3.Row) -> None:
    state = row["state"]
    est = int(row["estimated_pico"])
    act = int(row["actual_pico"]) if row["actual_pico"] is not None else 0
    bucket_pico["count"] += 1
    bucket_pico["estimated_pico"] += est
    if state == "settled":
        bucket_pico["settled_pico"] += act
        bucket_pico["actual_pico"] += act
        bucket_pico["committed_pico"] += act
    elif state == "overrun":
        bucket_pico["overrun_pico"] += act
        bucket_pico["actual_pico"] += act
        bucket_pico["committed_pico"] += act
    elif state == "reserved":
        bucket_pico["reserved_pico"] += est
        bucket_pico["committed_pico"] += est
    elif state == "unresolved":
        bucket_pico["unresolved_pico"] += est
        bucket_pico["committed_pico"] += est
    elif state == "released_unbilled":
        bucket_pico["released_unbilled_pico"] += est


def _new_bucket_pico() -> dict[str, int]:
    return {
        "settled_pico": 0,
        "reserved_pico": 0,
        "unresolved_pico": 0,
        "overrun_pico": 0,
        "released_unbilled_pico": 0,
        "actual_pico": 0,
        "estimated_pico": 0,
        "committed_pico": 0,
        "count": 0,
    }


def _finalize_bucket(b: dict[str, int]) -> dict[str, Any]:
    return {
        "settled_usd": _pico_to_usd(b["settled_pico"]),
        "reserved_usd": _pico_to_usd(b["reserved_pico"]),
        "unresolved_usd": _pico_to_usd(b["unresolved_pico"]),
        "overrun_usd": _pico_to_usd(b["overrun_pico"]),
        "released_unbilled_usd": _pico_to_usd(b["released_unbilled_pico"]),
        "actual_usd": _pico_to_usd(b["actual_pico"]),
        "estimated_usd": _pico_to_usd(b["estimated_pico"]),
        "committed_usd": _pico_to_usd(b["committed_pico"]),
        "count": b["count"],
    }


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------


class SpendLedger:
    """Persistent, crash-safe aggregate spending reservation ledger backed by SQLite."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        allowed_providers: Iterable[str] = DEFAULT_ALLOWED_PROVIDERS,
        halt_on_unresolved: bool = True,
        clock=time.time,
        busy_timeout_ms: int = 10_000,
    ) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600)
        else:
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        providers = frozenset(p.strip().casefold() for p in allowed_providers if isinstance(p, str) and p.strip())
        if not providers:
            raise InvalidRequestError("allowed_providers must be non-empty")
        self.allowed_providers = providers
        self.halt_on_unresolved = bool(halt_on_unresolved)
        self.clock = clock
        self.busy_timeout_ms = int(busy_timeout_ms)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.path,
            timeout=max(1.0, self.busy_timeout_ms / 1000.0),
            isolation_level=None,  # explicit BEGIN IMMEDIATE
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

    @contextmanager
    def _tx(self):
        """Atomic write transaction using BEGIN IMMEDIATE with bounded lock retries."""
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
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Budget management (never auto-increases!)
    # ------------------------------------------------------------------

    def set_budget(
        self,
        budget_key: str,
        cap_usd: float | int | Decimal,
        *,
        halt_on_unresolved: bool | None = None,
    ) -> dict[str, Any]:
        """Create a budget cap, or tighten (never raise) an existing cap."""
        key = _check_id(budget_key, "budget_key", required=True)
        cap_val, cap_pico = _to_pico(cap_usd, field_name="cap_usd", allow_zero=True)
        halt_flag = int(self.halt_on_unresolved if halt_on_unresolved is None else bool(halt_on_unresolved))
        now = float(self.clock())
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT cap_pico, halted, halt_reason, halt_on_unresolved FROM budgets WHERE budget_key=?",
                (key,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO budgets(budget_key, cap_usd, cap_pico, halt_on_unresolved, halted, halt_reason, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 0, NULL, ?, ?)",
                    (key, cap_val, cap_pico, halt_flag, now, now),
                )
            else:
                if cap_pico > int(existing["cap_pico"]):
                    raise BudgetCapError(
                        f"Refusing to increase budget cap for {key!r} "
                        f"({_pico_to_usd(existing['cap_pico'])} -> {cap_val})"
                    )
                conn.execute(
                    "UPDATE budgets SET cap_usd=?, cap_pico=?, halt_on_unresolved=?, updated_at=? WHERE budget_key=?",
                    (cap_val, cap_pico, halt_flag if halt_on_unresolved is not None else existing["halt_on_unresolved"], now, key),
                )
            row = conn.execute("SELECT * FROM budgets WHERE budget_key=?", (key,)).fetchone()
        return {
            "budget_key": row["budget_key"],
            "cap_usd": _pico_to_usd(row["cap_pico"]),
            "halt_on_unresolved": bool(row["halt_on_unresolved"]),
            "halted": bool(row["halted"]),
            "halt_reason": row["halt_reason"],
        }

    # ------------------------------------------------------------------
    # Internal accounting helpers (must run inside _tx)
    # ------------------------------------------------------------------

    @staticmethod
    def _committed_pico(conn: sqlite3.Connection, budget_key: str | None) -> dict[str, int]:
        if budget_key is None:
            rows = conn.execute(
                "SELECT state, estimated_pico, actual_pico FROM reservations"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT state, estimated_pico, actual_pico FROM reservations WHERE budget_key=?",
                (budget_key,),
            ).fetchall()
        settled = overrun = reserved = unresolved = released = 0
        for r in rows:
            s = r["state"]
            est = int(r["estimated_pico"])
            act = int(r["actual_pico"]) if r["actual_pico"] is not None else 0
            if s == "settled":
                settled += act
            elif s == "overrun":
                overrun += act
            elif s == "reserved":
                reserved += est
            elif s == "unresolved":
                unresolved += est
            elif s == "released_unbilled":
                released += est
        return {
            "settled": settled,
            "overrun": overrun,
            "reserved": reserved,
            "unresolved": unresolved,
            "released_unbilled": released,
            "committed": settled + overrun + reserved + unresolved,
        }

    @staticmethod
    def _unresolved_count(conn: sqlite3.Connection, budget_key: str | None) -> int:
        if budget_key is None:
            return int(conn.execute("SELECT COUNT(*) FROM reservations WHERE state='unresolved'").fetchone()[0])
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM reservations WHERE budget_key=? AND state='unresolved'",
                (budget_key,),
            ).fetchone()[0]
        )

    @staticmethod
    def _overrun_count(conn: sqlite3.Connection, budget_key: str | None) -> int:
        if budget_key is None:
            return int(conn.execute("SELECT COUNT(*) FROM reservations WHERE state='overrun'").fetchone()[0])
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM reservations WHERE budget_key=? AND state='overrun'",
                (budget_key,),
            ).fetchone()[0]
        )

    @staticmethod
    def _record_event(
        conn: sqlite3.Connection,
        *,
        event_id: str | None,
        reservation_id: str,
        budget_key: str,
        prior_state: str,
        new_state: str,
        actual_usd: float | None,
        actual_pico: int | None,
        error_code: str | None,
        http_status: int | None,
        evidence_code: str | None,
        now: float,
    ) -> str:
        eid = _check_id(event_id, "event_id") if event_id else uuid4().hex
        conn.execute(
            "INSERT INTO settlement_events("
            "event_id, reservation_id, budget_key, prior_state, new_state, "
            "actual_usd, actual_pico, error_code, http_status, evidence_code, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                eid,
                reservation_id,
                budget_key,
                prior_state,
                new_state,
                actual_usd,
                actual_pico,
                error_code,
                http_status,
                evidence_code,
                now,
            ),
        )
        return eid

    def _check_budget_allows(self, conn: sqlite3.Connection, budget_key: str, est_pico: int, *, is_global_scope: bool) -> None:
        row = conn.execute("SELECT * FROM budgets WHERE budget_key=?", (budget_key,)).fetchone()
        if row is None:
            raise BudgetCapError(f"Budget {budget_key!r} does not exist; call set_budget() first")
        scope_key = None if is_global_scope else budget_key
        unresolved = self._unresolved_count(conn, scope_key)
        overruns = self._overrun_count(conn, scope_key)
        if row["halted"] or overruns > 0:
            reason = row["halt_reason"] or "overrun"
            if reason == "unresolved_billing" and unresolved > 0:
                raise UnresolvedBillingError(
                    f"Budget {budget_key!r} halted due to {unresolved} unresolved reservation(s)"
                )
            raise LedgerHaltedError(f"Budget {budget_key!r} is halted ({reason})")
        if (bool(row["halt_on_unresolved"]) or self.halt_on_unresolved) and unresolved > 0:
            raise UnresolvedBillingError(
                f"Budget {budget_key!r} blocked: {unresolved} unresolved reservation(s) pending reconciliation"
            )
        totals = self._committed_pico(conn, scope_key)
        if totals["committed"] + est_pico > int(row["cap_pico"]):
            raise BudgetExceededError(
                f"Reservation of {_pico_to_usd(est_pico)} USD would exceed cap "
                f"{_pico_to_usd(row['cap_pico'])} USD for budget {budget_key!r} "
                f"(committed={_pico_to_usd(totals['committed'])} USD)"
            )

    def _find_reservation(self, conn: sqlite3.Connection, reservation_id: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM reservations WHERE reservation_id=? OR idempotency_key=?",
            (reservation_id, reservation_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown reservation: {reservation_id!r}")
        return row

    # ------------------------------------------------------------------
    # Atomic pre-dispatch reservation
    # ------------------------------------------------------------------

    def reserve(
        self,
        *,
        idempotency_key: str,
        budget_key: str = GLOBAL_BUDGET_KEY,
        kind: str,
        engine: str,
        category: str,
        provider: str,
        model_id: str,
        estimated_usd: float | int | Decimal | None,
        operation_id: str | None = None,
        batch_id: str | None = None,
        worker_id: str | None = None,
        approval_cap_usd: float | None = None,
    ) -> Reservation:
        """Atomically validate and reserve spending before dispatching any paid call."""
        idem = _check_id(idempotency_key, "idempotency_key", required=True)
        bkey = _check_id(budget_key, "budget_key", required=True)
        op_id = _check_id(operation_id, "operation_id")
        bat_id = _check_id(batch_id, "batch_id")
        wrk_id = _check_id(worker_id, "worker_id")

        if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
            raise InvalidRequestError(f"Invalid kind {kind!r}; expected one of {sorted(ALLOWED_KINDS)}")
        if not isinstance(engine, str) or engine not in ALLOWED_ENGINES:
            raise InvalidRequestError(f"Invalid engine {engine!r}; expected one of {sorted(ALLOWED_ENGINES)}")
        if not isinstance(category, str) or category not in ALLOWED_CATEGORIES:
            raise InvalidRequestError(f"Invalid category {category!r}; expected one of {sorted(ALLOWED_CATEGORIES)}")
        if not isinstance(provider, str) or not provider.strip():
            raise InvalidRequestError("provider must be a non-empty string")
        norm_provider = provider.strip().casefold()
        if norm_provider not in self.allowed_providers:
            raise InvalidRequestError(
                f"Disallowed or unknown provider {provider!r}; allowed={sorted(self.allowed_providers)}"
            )
        if not isinstance(model_id, str) or not model_id.strip():
            raise InvalidRequestError("model_id must be a non-empty string")
        norm_model = model_id.strip()
        if not _IDENTIFIER_RE.match(norm_model):
            raise InvalidRequestError("model_id contains invalid characters")

        if estimated_usd is None:
            raise InvalidRequestError("Unpriced call rejected: estimated_usd is required")
        est_val, est_pico = _to_pico(estimated_usd, field_name="estimated_usd", allow_zero=True)
        approval_cap_pico = None if approval_cap_usd is None else _to_pico(approval_cap_usd, field_name="approval_cap_usd")[1]

        now = float(self.clock())
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM reservations WHERE idempotency_key=?", (idem,)
            ).fetchone()
            if existing is not None:
                expected = (
                    existing["budget_key"],
                    existing["kind"],
                    existing["engine"],
                    existing["category"],
                    existing["provider"],
                    existing["model_id"],
                    int(existing["estimated_pico"]),
                    existing["operation_id"],
                    existing["batch_id"],
                    existing["worker_id"],
                )
                given = (
                    bkey, kind, engine, category, norm_provider, norm_model, est_pico,
                    operation_id, batch_id, worker_id,
                )
                if expected != given:
                    raise IdempotencyConflictError(
                        f"Idempotency key {idem!r} already exists with different parameters"
                    )
                return _row_to_reservation(existing, already_existed=True)

            if approval_cap_pico is not None:
                committed = self._committed_pico(conn, None if bkey == GLOBAL_BUDGET_KEY else bkey)
                if committed["committed"] + est_pico > approval_cap_pico:
                    raise BudgetExceededError("Reservation exceeds approved run cap")

            # Enforce target budget AND aggregate global cap if a global budget exists.
            global_row = conn.execute(
                "SELECT 1 FROM budgets WHERE budget_key=?", (GLOBAL_BUDGET_KEY,)
            ).fetchone()
            if bkey == GLOBAL_BUDGET_KEY:
                self._check_budget_allows(conn, GLOBAL_BUDGET_KEY, est_pico, is_global_scope=True)
            else:
                self._check_budget_allows(conn, bkey, est_pico, is_global_scope=False)
                if global_row is not None:
                    self._check_budget_allows(conn, GLOBAL_BUDGET_KEY, est_pico, is_global_scope=True)

            rid = uuid4().hex
            conn.execute(
                "INSERT INTO reservations("
                "reservation_id, idempotency_key, budget_key, operation_id, batch_id, worker_id, "
                "engine, category, kind, provider, model_id, estimated_usd, estimated_pico, "
                "actual_usd, actual_pico, state, usage_json, error_code, http_status, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 'reserved', NULL, NULL, NULL, ?, ?)",
                (
                    rid,
                    idem,
                    bkey,
                    op_id,
                    bat_id,
                    wrk_id,
                    engine,
                    category,
                    kind,
                    norm_provider,
                    norm_model,
                    est_val,
                    est_pico,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM reservations WHERE reservation_id=?", (rid,)).fetchone()
        return _row_to_reservation(row, already_existed=False)

    # ------------------------------------------------------------------
    # Idempotent settlement & transitions
    # ------------------------------------------------------------------

    def _duplicate_status(self, state: str) -> str:
        if state in ("settled", "overrun"):
            return "already_settled"
        if state == "released_unbilled":
            return "already_released"
        return "already_unresolved"

    def _mark_unresolved_tx(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        error_code: str,
        http_status: int | None,
        event_id: str | None,
        now: float,
    ) -> SettlementResult:
        rid = row["reservation_id"]
        bkey = row["budget_key"]
        conn.execute(
            "UPDATE reservations SET state='unresolved', actual_usd=NULL, actual_pico=NULL, "
            "usage_json=NULL, error_code=?, http_status=?, updated_at=? WHERE reservation_id=?",
            (error_code, http_status, now, rid),
        )
        eid = self._record_event(
            conn,
            event_id=event_id,
            reservation_id=rid,
            budget_key=bkey,
            prior_state=row["state"],
            new_state="unresolved",
            actual_usd=None,
            actual_pico=None,
            error_code=error_code,
            http_status=http_status,
            evidence_code=error_code,
            now=now,
        )
        halted = False
        b_row = conn.execute("SELECT halt_on_unresolved, halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
        if b_row and (bool(b_row["halt_on_unresolved"]) or self.halt_on_unresolved):
            if not b_row["halted"]:
                conn.execute(
                    "UPDATE budgets SET halted=1, halt_reason='unresolved_billing', updated_at=? WHERE budget_key=?",
                    (now, bkey),
                )
            halted = True
        elif b_row:
            halted = bool(b_row["halted"])
        return SettlementResult(
            reservation_id=rid,
            budget_key=bkey,
            status="unresolved",
            state="unresolved",
            estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
            actual_usd=None,
            error_code=error_code,
            halted=halted,
            cap_breached=False,
            event_id=eid,
        )

    def _release_unbilled_tx(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        error_code: str,
        http_status: int | None,
        event_id: str | None,
        now: float,
    ) -> SettlementResult:
        rid = row["reservation_id"]
        bkey = row["budget_key"]
        conn.execute(
            "UPDATE reservations SET state='released_unbilled', actual_usd=0.0, actual_pico=0, "
            "usage_json=NULL, error_code=?, http_status=?, updated_at=? WHERE reservation_id=?",
            (error_code, http_status, now, rid),
        )
        eid = self._record_event(
            conn,
            event_id=event_id,
            reservation_id=rid,
            budget_key=bkey,
            prior_state=row["state"],
            new_state="released_unbilled",
            actual_usd=0.0,
            actual_pico=0,
            error_code=error_code,
            http_status=http_status,
            evidence_code=error_code,
            now=now,
        )
        b_row = conn.execute("SELECT halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
        return SettlementResult(
            reservation_id=rid,
            budget_key=bkey,
            status="released_unbilled",
            state="released_unbilled",
            estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
            actual_usd=0.0,
            error_code=error_code,
            halted=bool(b_row["halted"]) if b_row else False,
            cap_breached=False,
            event_id=eid,
        )

    def settle(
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
        """Idempotently settle a reservation based on provider outcome.

        - HTTP 429 -> released_unbilled (confirmed unbilled).
        - HTTP 200 with embedded error, non-200/429, provider/model mismatch,
          missing/malformed/negative/non-finite usage or cost -> unresolved (hold kept).
        - actual_usd > estimated_usd or total > cap_usd -> overrun (actual recorded accurately,
          budget halted immediately).
        """
        safe_err = _check_error_code(error_code)
        now = float(self.clock())
        with self._tx() as conn:
            row = self._find_reservation(conn, reservation_id)
            rid = row["reservation_id"]
            bkey = row["budget_key"]

            if event_id is not None:
                prior_ev = conn.execute(
                    "SELECT event_id, reservation_id FROM settlement_events WHERE event_id=?", (event_id,)
                ).fetchone()
                if prior_ev is not None:
                    if prior_ev["reservation_id"] != rid:
                        raise IdempotencyConflictError(
                            f"Settlement event_id {event_id!r} already belongs to another reservation"
                        )
                    b_row = conn.execute("SELECT halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
                    return SettlementResult(
                        reservation_id=rid,
                        budget_key=bkey,
                        status=self._duplicate_status(row["state"]),
                        state=row["state"],
                        estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
                        actual_usd=_pico_to_usd(row["actual_pico"]),
                        error_code=row["error_code"],
                        halted=bool(b_row["halted"]) if b_row else False,
                        cap_breached=row["state"] == "overrun",
                        event_id=prior_ev["event_id"],
                    )

            if row["state"] != "reserved":
                b_row = conn.execute("SELECT halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
                return SettlementResult(
                    reservation_id=rid,
                    budget_key=bkey,
                    status=self._duplicate_status(row["state"]),
                    state=row["state"],
                    estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
                    actual_usd=_pico_to_usd(row["actual_pico"]),
                    error_code=row["error_code"],
                    halted=bool(b_row["halted"]) if b_row else False,
                    cap_breached=row["state"] == "overrun",
                )

            if embedded_error:
                return self._mark_unresolved_tx(
                    conn,
                    row,
                    error_code=safe_err or "http_200_embedded_error",
                    http_status=http_status,
                    event_id=event_id,
                    now=now,
                )

            if http_status == 429:
                if actual_usd is not None:
                    try:
                        _, supplied_pico = _to_pico(actual_usd, field_name="actual_usd", allow_zero=True)
                    except InvalidRequestError:
                        supplied_pico = 1
                    if supplied_pico > 0:
                        return self._mark_unresolved_tx(
                            conn,
                            row,
                            error_code=safe_err or "http_429_with_charge",
                            http_status=429,
                            event_id=event_id,
                            now=now,
                        )
                return self._release_unbilled_tx(
                    conn, row, error_code=safe_err or "http_429", http_status=429, event_id=event_id, now=now
                )

            if http_status != 200:
                return self._mark_unresolved_tx(
                    conn,
                    row,
                    error_code=safe_err or f"http_{http_status}",
                    http_status=http_status,
                    event_id=event_id,
                    now=now,
                )

            if safe_err is not None:
                return self._mark_unresolved_tx(
                    conn, row, error_code=safe_err, http_status=http_status, event_id=event_id, now=now
                )

            # Reject silent provider/model substitution (may have been billed -> hold as unresolved).
            if provider is not None:
                if not isinstance(provider, str) or provider.strip().casefold() != row["provider"]:
                    return self._mark_unresolved_tx(
                        conn,
                        row,
                        error_code="provider_mismatch",
                        http_status=http_status,
                        event_id=event_id,
                        now=now,
                    )
            if model_id is not None:
                if not isinstance(model_id, str) or model_id.strip() != row["model_id"]:
                    return self._mark_unresolved_tx(
                        conn,
                        row,
                        error_code="model_mismatch",
                        http_status=http_status,
                        event_id=event_id,
                        now=now,
                    )

            # Missing usage is always unresolved.
            if usage is None:
                return self._mark_unresolved_tx(
                    conn, row, error_code="missing_usage", http_status=http_status, event_id=event_id, now=now
                )

            clean_usage, usage_err, usage_cost_pico = _validate_usage_dict(usage)
            if usage_err is not None:
                return self._mark_unresolved_tx(
                    conn, row, error_code=usage_err, http_status=http_status, event_id=event_id, now=now
                )

            if actual_usd is not None:
                try:
                    act_val, act_pico = _to_pico(actual_usd, field_name="actual_usd", allow_zero=True)
                except InvalidRequestError:
                    return self._mark_unresolved_tx(
                        conn,
                        row,
                        error_code="invalid_actual_usd",
                        http_status=http_status,
                        event_id=event_id,
                        now=now,
                    )
            elif usage_cost_pico is not None:
                act_pico = usage_cost_pico
                act_val = _pico_to_usd(act_pico) or 0.0
            else:
                return self._mark_unresolved_tx(
                    conn, row, error_code="missing_cost", http_status=http_status, event_id=event_id, now=now
                )

            # Compute post-settlement totals against BOTH target budget and optional global cap.
            est_pico = int(row["estimated_pico"])
            b_row = conn.execute("SELECT cap_pico, halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
            target_totals = self._committed_pico(conn, bkey)
            projected_target = target_totals["committed"] - est_pico + act_pico
            target_cap_breach = b_row is not None and projected_target > int(b_row["cap_pico"])

            global_cap_breach = False
            g_row = conn.execute("SELECT cap_pico, halted FROM budgets WHERE budget_key=?", (GLOBAL_BUDGET_KEY,)).fetchone()
            if g_row is not None and bkey != GLOBAL_BUDGET_KEY:
                global_totals = self._committed_pico(conn, None)
                projected_global = global_totals["committed"] - est_pico + act_pico
                global_cap_breach = projected_global > int(g_row["cap_pico"])

            is_overrun = act_pico > est_pico or target_cap_breach or global_cap_breach
            new_state = "overrun" if is_overrun else "settled"
            reason = (
                "cap_exceeded"
                if (target_cap_breach or global_cap_breach)
                else ("billing_exceeded_reservation" if act_pico > est_pico else None)
            )
            usage_json = json.dumps(clean_usage, sort_keys=True, separators=(",", ":"))
            conn.execute(
                "UPDATE reservations SET state=?, actual_usd=?, actual_pico=?, usage_json=?, "
                "error_code=?, http_status=?, updated_at=? WHERE reservation_id=?",
                (new_state, act_val, act_pico, usage_json, reason, http_status, now, rid),
            )
            eid = self._record_event(
                conn,
                event_id=event_id,
                reservation_id=rid,
                budget_key=bkey,
                prior_state="reserved",
                new_state=new_state,
                actual_usd=act_val,
                actual_pico=act_pico,
                error_code=reason,
                http_status=http_status,
                evidence_code="provider_usage",
                now=now,
            )
            halted = bool(b_row["halted"]) if b_row else False
            if is_overrun:
                conn.execute(
                    "UPDATE budgets SET halted=1, halt_reason=?, updated_at=? WHERE budget_key=?",
                    (reason, now, bkey),
                )
                if global_cap_breach or (g_row is not None and bkey == GLOBAL_BUDGET_KEY):
                    conn.execute(
                        "UPDATE budgets SET halted=1, halt_reason=?, updated_at=? WHERE budget_key=?",
                        (reason, now, GLOBAL_BUDGET_KEY),
                    )
                halted = True

            return SettlementResult(
                reservation_id=rid,
                budget_key=bkey,
                status=new_state,
                state=new_state,
                estimated_usd=_pico_to_usd(est_pico) or 0.0,
                actual_usd=act_val,
                error_code=reason,
                halted=halted,
                cap_breached=target_cap_breach or global_cap_breach,
                event_id=eid,
            )

    def release_unbilled(
        self,
        reservation_id: str,
        *,
        reason: str = "http_429",
        http_status: int | None = 429,
        event_id: str | None = None,
    ) -> SettlementResult:
        """Release a reservation ONLY when confirmed unbilled (e.g. HTTP 429 or pre-dispatch cancel)."""
        safe_reason = _check_error_code(reason, default="http_429")
        if safe_reason not in CONFIRMED_UNBILLED_REASONS:
            raise InvalidRequestError(
                f"Cannot release reservation for unconfirmed reason {safe_reason!r}; "
                "use mark_unresolved() for unknown/post-dispatch failures"
            )
        now = float(self.clock())
        with self._tx() as conn:
            row = self._find_reservation(conn, reservation_id)
            rid = row["reservation_id"]
            bkey = row["budget_key"]
            if row["state"] == "released_unbilled":
                b_row = conn.execute("SELECT halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
                return SettlementResult(
                    reservation_id=rid,
                    budget_key=bkey,
                    status="already_released",
                    state="released_unbilled",
                    estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
                    actual_usd=0.0,
                    error_code=row["error_code"],
                    halted=bool(b_row["halted"]) if b_row else False,
                    cap_breached=False,
                )
            if row["state"] in ("settled", "overrun"):
                b_row = conn.execute("SELECT halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
                return SettlementResult(
                    reservation_id=rid,
                    budget_key=bkey,
                    status="already_settled",
                    state=row["state"],
                    estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
                    actual_usd=_pico_to_usd(row["actual_pico"]),
                    error_code=row["error_code"],
                    halted=bool(b_row["halted"]) if b_row else False,
                    cap_breached=row["state"] == "overrun",
                )
            if row["state"] == "unresolved":
                raise UnresolvedBillingError(
                    f"Cannot silently release unresolved reservation {rid!r}; "
                    "use resolve_unresolved() with explicit evidence"
                )
            return self._release_unbilled_tx(
                conn, row, error_code=safe_reason, http_status=http_status, event_id=event_id, now=now
            )

    def mark_unresolved(
        self,
        reservation_id: str,
        *,
        error_code: str = "timeout_after_dispatch",
        http_status: int | None = None,
        event_id: str | None = None,
    ) -> SettlementResult:
        """Hold a reservation as unresolved after timeout or ambiguous failure. Never releases it."""
        safe_err = _check_error_code(error_code, default="timeout_after_dispatch")
        now = float(self.clock())
        with self._tx() as conn:
            row = self._find_reservation(conn, reservation_id)
            rid = row["reservation_id"]
            bkey = row["budget_key"]
            if row["state"] != "reserved":
                b_row = conn.execute("SELECT halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
                return SettlementResult(
                    reservation_id=rid,
                    budget_key=bkey,
                    status=self._duplicate_status(row["state"]),
                    state=row["state"],
                    estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
                    actual_usd=_pico_to_usd(row["actual_pico"]),
                    error_code=row["error_code"],
                    halted=bool(b_row["halted"]) if b_row else False,
                    cap_breached=row["state"] == "overrun",
                )
            return self._mark_unresolved_tx(
                conn, row, error_code=safe_err, http_status=http_status, event_id=event_id, now=now
            )

    def resolve_unresolved(
        self,
        reservation_id: str,
        *,
        evidence_code: str,
        confirmed_actual_usd: float | int | Decimal | None = None,
        confirmed_unbilled: bool = False,
        event_id: str | None = None,
    ) -> SettlementResult:
        """Explicit operator reconciliation of an unresolved reservation. Never called automatically."""
        ev_code = _check_error_code(evidence_code)
        if not ev_code:
            raise InvalidRequestError("evidence_code is required to resolve an unresolved reservation")
        if confirmed_unbilled == (confirmed_actual_usd is not None):
            raise InvalidRequestError("Specify exactly one of confirmed_unbilled=True or confirmed_actual_usd")
        now = float(self.clock())
        with self._tx() as conn:
            row = self._find_reservation(conn, reservation_id)
            rid = row["reservation_id"]
            bkey = row["budget_key"]
            if row["state"] != "unresolved":
                b_row = conn.execute("SELECT halted FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
                return SettlementResult(
                    reservation_id=rid,
                    budget_key=bkey,
                    status=self._duplicate_status(row["state"]),
                    state=row["state"],
                    estimated_usd=_pico_to_usd(row["estimated_pico"]) or 0.0,
                    actual_usd=_pico_to_usd(row["actual_pico"]),
                    error_code=row["error_code"],
                    halted=bool(b_row["halted"]) if b_row else False,
                    cap_breached=row["state"] == "overrun",
                )
            est_pico = int(row["estimated_pico"])
            cap_breached = False
            if confirmed_unbilled:
                new_state, act_val, act_pico = "released_unbilled", 0.0, 0
            else:
                act_val, act_pico = _to_pico(confirmed_actual_usd, field_name="confirmed_actual_usd", allow_zero=True)
                b_row = conn.execute("SELECT cap_pico FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
                totals = self._committed_pico(conn, bkey)
                projected = totals["committed"] - est_pico + act_pico
                cap_breached = b_row is not None and projected > int(b_row["cap_pico"])
                global_breached = False
                if bkey != GLOBAL_BUDGET_KEY:
                    g_row = conn.execute("SELECT cap_pico FROM budgets WHERE budget_key=?", (GLOBAL_BUDGET_KEY,)).fetchone()
                    if g_row is not None:
                        g_totals = self._committed_pico(conn, None)
                        g_projected = g_totals["committed"] - est_pico + act_pico
                        global_breached = g_projected > int(g_row["cap_pico"])
                cap_breached = cap_breached or global_breached
                new_state = "overrun" if (act_pico > est_pico or cap_breached) else "settled"
                if cap_breached:
                    ev_code = "cap_exceeded"
                    if global_breached:
                        conn.execute(
                            "UPDATE budgets SET halted=1, halt_reason='cap_exceeded', updated_at=? WHERE budget_key=?",
                            (now, GLOBAL_BUDGET_KEY),
                        )

            conn.execute(
                "UPDATE reservations SET state=?, actual_usd=?, actual_pico=?, error_code=?, updated_at=? "
                "WHERE reservation_id=?",
                (new_state, act_val, act_pico, ev_code, now, rid),
            )
            eid = self._record_event(
                conn,
                event_id=event_id,
                reservation_id=rid,
                budget_key=bkey,
                prior_state="unresolved",
                new_state=new_state,
                actual_usd=act_val,
                actual_pico=act_pico,
                error_code=ev_code,
                http_status=row["http_status"],
                evidence_code=ev_code,
                now=now,
            )
            # Clear unresolved halt only if no unresolved entries AND no overruns remain.
            b_row = conn.execute("SELECT halted, halt_reason FROM budgets WHERE budget_key=?", (bkey,)).fetchone()
            if new_state == "overrun":
                conn.execute(
                    "UPDATE budgets SET halted=1, halt_reason='overrun', updated_at=? WHERE budget_key=?",
                    (now, bkey),
                )
                halted = True
            elif (
                b_row
                and b_row["halt_reason"] == "unresolved_billing"
                and self._unresolved_count(conn, bkey) == 0
                and self._overrun_count(conn, bkey) == 0
            ):
                conn.execute(
                    "UPDATE budgets SET halted=0, halt_reason=NULL, updated_at=? WHERE budget_key=?",
                    (now, bkey),
                )
                halted = False
            else:
                halted = bool(b_row["halted"]) if b_row else False

            return SettlementResult(
                reservation_id=rid,
                budget_key=bkey,
                status=new_state,
                state=new_state,
                estimated_usd=_pico_to_usd(est_pico) or 0.0,
                actual_usd=act_val,
                error_code=ev_code,
                halted=halted,
                cap_breached=cap_breached,
                event_id=eid,
            )

    # ------------------------------------------------------------------
    # Crash recovery on restart
    # ------------------------------------------------------------------

    def recover_on_restart(
        self,
        budget_key: str | None = None,
        *,
        stale_after_seconds: float = 0.0,
        active_worker_ids: Iterable[str] = (),
    ) -> list[str]:
        """Mark orphaned ``reserved`` rows as ``unresolved`` (never silently released)."""
        if stale_after_seconds < 0 or not math.isfinite(stale_after_seconds):
            raise InvalidRequestError("stale_after_seconds must be finite and non-negative")
        active = set(active_worker_ids)
        now = float(self.clock())
        cutoff = now - stale_after_seconds
        recovered: list[str] = []
        with self._tx() as conn:
            if budget_key is None:
                rows = conn.execute(
                    "SELECT * FROM reservations WHERE state='reserved' AND created_at<=?",
                    (cutoff,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reservations WHERE budget_key=? AND state='reserved' AND created_at<=?",
                    (budget_key, cutoff),
                ).fetchall()
            for row in rows:
                if row["worker_id"] and row["worker_id"] in active:
                    continue
                self._mark_unresolved_tx(
                    conn,
                    row,
                    error_code="worker_restart_orphaned",
                    http_status=row["http_status"],
                    event_id=None,
                    now=now,
                )
                recovered.append(row["reservation_id"])
        return recovered

    # ------------------------------------------------------------------
    # Queries & exact summary
    # ------------------------------------------------------------------

    def claim_dispatch(self, reservation_id, *, run_id, budget_key, provider, model_id, kind, maximum):
        """Consume a reservation exactly once before sending an external request."""
        with self._tx() as conn:
            row = self._find_reservation(conn, reservation_id)
            if (row["state"] != "reserved" or row["estimated_pico"] <= 0
                    or (row["budget_key"], row["provider"], row["model_id"], row["kind"])
                    != (budget_key, provider, model_id, kind)):
                raise InvalidRequestError("Reservation does not match this dispatch")
            if self._committed_pico(conn, budget_key)["committed"] > _to_pico(maximum, field_name="max_usd")[1]:
                raise BudgetExceededError("Run approval exceeded")
            for key in {budget_key, GLOBAL_BUDGET_KEY}:
                self._check_budget_allows(conn, key, 0, is_global_scope=key == GLOBAL_BUDGET_KEY)
            claimed = conn.execute(
                "INSERT OR IGNORE INTO dispatch_claims VALUES (?, ?, ?)",
                (reservation_id, run_id, self.clock()),
            )
            if claimed.rowcount != 1:
                raise IdempotencyConflictError("Reservation already dispatched")

    def get_reservation(self, reservation_id: str) -> Reservation:
        with closing(self._connect()) as conn:
            return _row_to_reservation(self._find_reservation(conn, reservation_id))

    def settlement_events(self, reservation_id: str | None = None) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            if reservation_id is None:
                rows = conn.execute("SELECT * FROM settlement_events ORDER BY created_at, rowid").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM settlement_events WHERE reservation_id=? ORDER BY created_at, rowid",
                    (reservation_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    def summary(self, budget_key: str | None = None) -> dict[str, Any]:
        """Exact breakdown of budget cap, states, kinds, engines, categories, providers, and halt state."""
        with closing(self._connect()) as conn:
            if budget_key is None:
                b_rows = conn.execute("SELECT * FROM budgets ORDER BY budget_key").fetchall()
                r_rows = conn.execute("SELECT * FROM reservations ORDER BY created_at, rowid").fetchall()
                global_row = next((b for b in b_rows if b["budget_key"] == GLOBAL_BUDGET_KEY), None)
                cap_pico = int(global_row["cap_pico"]) if global_row is not None else sum(int(b["cap_pico"]) for b in b_rows)
                halt_reasons = sorted({b["halt_reason"] for b in b_rows if b["halted"] and b["halt_reason"]})
                budget_halted = any(bool(b["halted"]) for b in b_rows)
                halt_on_unresolved = self.halt_on_unresolved or any(bool(b["halt_on_unresolved"]) for b in b_rows)
            else:
                key = _check_id(budget_key, "budget_key", required=True)
                b_row = conn.execute("SELECT * FROM budgets WHERE budget_key=?", (key,)).fetchone()
                if b_row is None:
                    raise BudgetCapError(f"Budget {key!r} does not exist")
                b_rows = [b_row]
                r_rows = conn.execute(
                    "SELECT * FROM reservations WHERE budget_key=? ORDER BY created_at, rowid", (key,)
                ).fetchall()
                cap_pico = int(b_row["cap_pico"])
                halt_reasons = [b_row["halt_reason"]] if b_row["halted"] and b_row["halt_reason"] else []
                budget_halted = bool(b_row["halted"])
                halt_on_unresolved = self.halt_on_unresolved or bool(b_row["halt_on_unresolved"])

        total = _new_bucket_pico()
        counts = {s: 0 for s in sorted(STATES)}
        by_kind: dict[str, dict[str, int]] = {}
        by_engine: dict[str, dict[str, int]] = {}
        by_category: dict[str, dict[str, int]] = {}
        by_provider: dict[str, dict[str, int]] = {}

        for row in r_rows:
            counts[row["state"]] = counts.get(row["state"], 0) + 1
            _accumulate_bucket(total, row)
            _accumulate_bucket(by_kind.setdefault(row["kind"], _new_bucket_pico()), row)
            _accumulate_bucket(by_engine.setdefault(row["engine"], _new_bucket_pico()), row)
            _accumulate_bucket(by_category.setdefault(row["category"], _new_bucket_pico()), row)
            _accumulate_bucket(by_provider.setdefault(row["provider"], _new_bucket_pico()), row)

        committed_pico = total["committed_pico"]
        available_pico = max(0, cap_pico - committed_pico)
        over_cap_pico = max(0, committed_pico - cap_pico)
        cap_breached = over_cap_pico > 0
        if counts["overrun"] > 0 and "overrun" not in halt_reasons and "cap_exceeded" not in halt_reasons:
            halt_reasons.append("overrun")
        if counts["unresolved"] > 0 and halt_on_unresolved and "unresolved_billing" not in halt_reasons:
            halt_reasons.append("unresolved_billing")
        halted = budget_halted or cap_breached or counts["overrun"] > 0 or (halt_on_unresolved and counts["unresolved"] > 0)

        return {
            "budget_key": budget_key,
            "cap_usd": _pico_to_usd(cap_pico),
            "settled_usd": _pico_to_usd(total["settled_pico"]),
            "reserved_usd": _pico_to_usd(total["reserved_pico"]),
            "unresolved_usd": _pico_to_usd(total["unresolved_pico"]),
            "overrun_usd": _pico_to_usd(total["overrun_pico"]),
            "released_unbilled_usd": _pico_to_usd(total["released_unbilled_pico"]),
            "committed_usd": _pico_to_usd(committed_pico),
            "available_usd": _pico_to_usd(available_pico),
            "over_cap_usd": _pico_to_usd(over_cap_pico),
            "counts": counts,
            "by_kind": {k: _finalize_bucket(v) for k, v in sorted(by_kind.items())},
            "by_engine": {k: _finalize_bucket(v) for k, v in sorted(by_engine.items())},
            "by_category": {k: _finalize_bucket(v) for k, v in sorted(by_category.items())},
            "by_provider": {k: _finalize_bucket(v) for k, v in sorted(by_provider.items())},
            "halted": halted,
            "halt_reasons": sorted(set(halt_reasons)),
            "cap_breached": cap_breached,
        }


__all__ = [
    "ALLOWED_CATEGORIES",
    "ALLOWED_ENGINES",
    "ALLOWED_KINDS",
    "CONFIRMED_UNBILLED_REASONS",
    "DEFAULT_ALLOWED_PROVIDERS",
    "GLOBAL_BUDGET_KEY",
    "STATES",
    "TERMINAL_STATES",
    "UNITS_PER_USD",
    "BudgetCapError",
    "BudgetExceededError",
    "IdempotencyConflictError",
    "InvalidRequestError",
    "LedgerHaltedError",
    "Reservation",
    "SettlementResult",
    "SpendLedger",
    "SpendLedgerError",
    "UnresolvedBillingError",
]
