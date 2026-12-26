"""Complete, reproducible, resumable Phase 2 causal-linking evaluation runner.

Compares three Mem0 OSS writer approaches under identical GPT-6 Luna Flex settings:
- Approach A: `bounded_context` (existing baseline, untouched)
- Approach B: `bounded_context_v2` (simplified de-duplicated causal linking)
- Approach C: `structured_context` (single-call structured semantic extraction + deterministic validation)

SAFETY GUARANTEES:
- Strictly offline (`--estimate-all` / `--offline-mock`) by default: ZERO network or paid API calls.
- Live execution requires BOTH `--approve-paid` AND `--cap-inr <positive float>`.
- Shared experiment-wide atomic `ExperimentBudget` cap across concurrent approaches.
- Separate isolated Mem0 Qdrant+SQLite stores, ledgers, and artifact directories per approach.
- Shared exact `SharedEmbeddingCache` keyed by SHA-256 `(model, dims, action, text)` with mismatch checks.
- Zero reuse of generated writer outputs across different approaches.
- Atomic pre-call reservation, safe interruption/resume, duplicate-charge protection, stop on unknown
  billing / missing usage / wrong model or provider / timeout / 429 — zero automatic fallback.
- Exact probe-ID mapping (`probe_id`, `cutoff`, `question`) with strict mismatch rejection.
- Actual final priority-injected handoff (`final_handoff_text`) required — never substitutes retrieved context.
- Two separate review layers:
  - Layer 1 (`build_semantic_blind_packet`): normalised anonymised evidence (no schema/mode/model metadata).
  - Layer 2 (`build_diagnostic_packet`): raw extraction, validation classification/errors, conversion trace.
"""
from __future__ import annotations

import argparse
from decimal import Decimal, ROUND_CEILING
import asyncio
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.companion.memory_v3.mem0_oss_adapter import (  # noqa: E402
    ANRIL_BOUNDED_CONTEXT_RULES,
    ANRIL_WRITER_RULES,
    format_turn_pair_block,
)
from app.companion.memory_v3.structured_writer import (  # noqa: E402
    ANRIL_STRUCTURED_CONTEXT_RULES,
    STRUCTURED_CLASSIFICATIONS,
    STRUCTURED_MAX_TOKENS,
    format_structured_turn_pair_block,
)
from app.companion.memory_v3.writer_modes import (  # noqa: E402
    ANRIL_BOUNDED_CONTEXT_V2_RULES,
    format_turn_pair_v2_block,
)

RESULTS_ROOT = BACKEND_DIR / "evals/companion_memory/results/private"
HOLDOUT_30_V1_DIR = RESULTS_ROOT / "causal-holdout-30-v1"
HOLDOUT_30_V2_DIR = RESULTS_ROOT / "causal-holdout-30-v2-multilingual"
REGRESSION_12_DIR = RESULTS_ROOT / "long-luna-holdout-01"
SEALED_12_DIR = RESULTS_ROOT / "causal-sealed-holdout-12-v2"

APPROACH_TO_MODE = {
    "A": "bounded_context",
    "B": "bounded_context_v2",
    "C": "structured_context",
}
MODEL_ID = "openai/gpt-6-luna"
PROVIDER_ID = "OpenAI"
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
EMBED_MODEL_ID = "gemini-embedding-2"
EMBED_DIMS = 768
UNITS_PER_INR = 10_000_000
FX_REPORT = 96.70
FX_GUARD = 100.0
EMBED_UNITS_PER_TOKEN = 200  # $0.20/1M at the same ₹100/USD guard as writer reservations

# Verified per-token USD rates from long-luna-holdout-01/luna-bounded-context-12-v1/ledger.json
R_IN = 0.05e-6
R_CACHE = 0.005e-6
R_CW = 0.0625e-6
R_OUT = 0.25e-6
R_EMB = 0.20e-6

# Empirical constants calibrated from luna-bounded-context-12-v1 (96 writes, 95 docs, 90.20% cache hit)
BASE_SYS_TOKENS = 7609
EMPIRICAL_BASE_USER_CTX_TOKENS = 950
EMPIRICAL_OUTPUT_TOK_PER_CALL = {
    "A": 180,  # measured 179.5 in luna-bounded-context-12-v1
    "B": 175,  # leaner de-duplicated prompt
    "C": 290,  # structured JSON fields + reasoning (max_tokens=700)
}
EMPIRICAL_DOC_EMB_TOK = 5917 / 95
EMPIRICAL_QUERY_EMB_TOK = 10698 / 288
EMPIRICAL_WRITE_LATENCY_S = 6.35
EMPIRICAL_EMBED_LATENCY_S = 1.066
PARALLELISM = 1.0  # CLI executes sequentially

BLIND_DIMENSIONS = (
    "extraction_accuracy",
    "structured_validation_accuracy",
    "storage_fidelity",
    "retrieval_accuracy",
    "final_handoff_accuracy",
    "unsupported_assumptions",
    "strict_end_to_end_accuracy",
)

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# Errors & Atomic Helpers
# ---------------------------------------------------------------------------


class CapExceededError(RuntimeError):
    """Raised before making a paid call when reservation exceeds ledger or experiment cap."""


class UnknownBillingError(RuntimeError):
    """Raised on missing usage, unapproved model/provider, or unresolved reserved row."""


class ProviderMismatchError(UnknownBillingError):
    """Raised when provider or model in response does not match the pinned route."""


class RateLimitError(RuntimeError):
    """Raised on HTTP 429 — never auto-switches model/provider."""


class EmbeddingCacheMismatchError(ValueError):
    """Raised when a cached embedding entry's metadata or dimensions do not match the request."""


from evals.companion_memory.phase2_artifacts import write_json as _atomic_write_json


def request_digest(*parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def embedding_cache_key(model: str, dims: int, action: str, text: str) -> str:
    return request_digest(model, dims, action, text)


def verify_manifest(dataset_dir: Path, *, required_files: tuple[str, ...] = ("inputs.json", "answer-key.json", "rubric.json")) -> dict[str, Any]:
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    hashes = (
        manifest.get("sha256")
        if isinstance(manifest.get("sha256"), dict)
        else (manifest.get("hashes") if isinstance(manifest.get("hashes"), dict) else manifest)
    )
    for fname in required_files:
        expected = hashes.get(fname)
        if not isinstance(expected, str):
            raise ValueError(f"Missing SHA-256 hash for {fname} in {dataset_dir / 'manifest.json'}")
        actual = hashlib.sha256((dataset_dir / fname).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"Manifest SHA-256 mismatch for {fname}: expected {expected}, got {actual}")
    return manifest


# ---------------------------------------------------------------------------
# Experiment-Wide Budget + Resumable Ledger + Shared Exact Embedding Cache
# ---------------------------------------------------------------------------


class ExperimentBudget:
    """Thread-safe experiment-wide INR spending cap shared across concurrent approaches."""

    def __init__(self, cap_inr: float, state_path: Path | None = None) -> None:
        if not math.isfinite(cap_inr) or cap_inr <= 0:
            raise ValueError(f"cap_inr must be > 0, got {cap_inr!r}")
        self.cap_units = math.floor(cap_inr * UNITS_PER_INR)
        self.state_path = state_path
        self._lock = threading.RLock()
        self._reserved_or_spent_units = 0
        data = {}
        if state_path and state_path.exists():
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if int(data["cap_units"]) != self.cap_units:
                raise CapExceededError("Persisted experiment cap differs")
            self._reserved_or_spent_units = int(data.get("reserved_or_spent_units", 0))
        self.blocked = bool(data.get("blocked", False))
        self.overrun = bool(data.get("overrun", False))

    def _persist(self) -> None:
        if self.state_path is not None:
            _atomic_write_json(
                self.state_path,
                {
                    "cap_units": self.cap_units,
                    "blocked": self.blocked,
                    "overrun": self.overrun,
                    "reserved_or_spent_units": self._reserved_or_spent_units,
                },
            )

    def reserve(self, units: int) -> None:
        if units < 0:
            raise ValueError(f"units must be >= 0, got {units!r}")
        with self._lock:
            if self.overrun:
                raise CapExceededError("A prior charge exceeded its reservation")
            if self.blocked:
                raise UnknownBillingError("Unresolved billing blocks experiment")
            if self._reserved_or_spent_units + units > self.cap_units:
                raise CapExceededError(
                    f"Experiment-wide cap exceeded: "
                    f"{(self._reserved_or_spent_units + units) / UNITS_PER_INR:.4f} INR > "
                    f"cap {self.cap_units / UNITS_PER_INR:.4f} INR"
                )
            self._reserved_or_spent_units += units
            self._persist()

    def settle(self, reserved_units: int, actual_units: int) -> None:
        with self._lock:
            if reserved_units > self._reserved_or_spent_units:
                raise UnknownBillingError("Reservation not present in experiment budget")
            self.overrun |= actual_units > reserved_units
            self._reserved_or_spent_units += actual_units - reserved_units
            self._persist()
            if self.overrun or self._reserved_or_spent_units > self.cap_units:
                raise CapExceededError("Actual charge exceeded experiment cap")

    def spent_inr(self) -> float:
        with self._lock:
            return round(self._reserved_or_spent_units / UNITS_PER_INR, 4)


class ResumableLedger:
    """Atomic, resumable per-approach spending ledger with hard cap & duplicate protection."""

    def __init__(
        self,
        path: Path,
        cap_inr: float,
        *,
        allowed_model: str = MODEL_ID,
        allowed_provider: str = PROVIDER_ID,
        experiment_budget: ExperimentBudget | None = None,
    ) -> None:
        if not math.isfinite(cap_inr) or cap_inr <= 0:
            raise ValueError(f"cap_inr must be > 0, got {cap_inr!r}")
        self.path = path
        self.cap_units = math.floor(cap_inr * UNITS_PER_INR)
        self.allowed_model = allowed_model
        self.allowed_provider = allowed_provider
        self.experiment_budget = experiment_budget
        self._lock = threading.RLock()
        self.rows: list[dict[str, Any]] = []
        if path.exists():
            self.rows = json.loads(path.read_text(encoding="utf-8"))
            unresolved = [r for r in self.rows if r.get("state") in ("reserved", "unknown_billing")]
            if unresolved:
                raise UnknownBillingError(
                    f"Refusing to resume {path}: {len(unresolved)} unresolved 'reserved' row(s). Reconcile manually first."
                )

    def spent_or_reserved_units(self) -> int:
        with self._lock:
            return sum(int(r.get("units", r.get("reserve_units", 0))) for r in self.rows)

    def find_completed(self, req_hash: str) -> dict[str, Any] | None:
        with self._lock:
            for r in self.rows:
                if r.get("hash") == req_hash and r.get("state") == "ok":
                    return dict(r)
            return None

    def reserve(self, *, call_id: str, kind: str, model: str, req_hash: str, reserve_units: int) -> int:
        if model not in (self.allowed_model, EMBED_MODEL_ID):
            raise UnknownBillingError(f"Unapproved model {model!r}; refusing automatic switch or unknown billing.")
        if type(reserve_units) is not int or reserve_units < 0:
            raise ValueError(f"reserve_units must be >= 0, got {reserve_units!r}")
        with self._lock:
            if any(r.get("units", 0) > r["reserve_units"] for r in self.rows):
                raise CapExceededError("Prior charge exceeded reservation")
            if any(r.get("state") == "unknown_billing" for r in self.rows):
                raise UnknownBillingError("Unresolved billing blocks ledger")
            if any(r.get("hash") == req_hash and r.get("state") == "resolved" and not r.get("retry_authorized") for r in self.rows):
                raise UnknownBillingError("Retry requires explicit authorization")
            if any(r.get("hash") == req_hash and r.get("state") in ("reserved", "ok", "resolved") and not r.get("retry_authorized") for r in self.rows):
                raise ValueError(f"Duplicate ledger reservation blocked for hash {req_hash!r}")
            total = sum(int(r.get("units", r.get("reserve_units", 0))) for r in self.rows) + reserve_units
            if total > self.cap_units:
                raise CapExceededError(
                    f"Approach ledger cap exceeded: {total / UNITS_PER_INR:.4f} INR > cap {self.cap_units / UNITS_PER_INR:.4f} INR"
                )
            if self.experiment_budget is not None:
                self.experiment_budget.reserve(reserve_units)
            idx = len(self.rows)
            self.rows.append(
                {
                    "id": call_id,
                    "kind": kind,
                    "model": model,
                    "hash": req_hash,
                    "state": "reserved",
                    "reserve_units": reserve_units,
                    "ts": time.time(),
                }
            )
            try:
                _atomic_write_json(self.path, self.rows)
            except Exception:
                self.rows.pop()
                if self.experiment_budget is not None:
                    self.experiment_budget.settle(reserve_units, 0)
                raise
            return idx

    def reconcile(
        self,
        idx: int,
        *,
        state: str,
        units: int,
        usage: dict[str, Any],
        elapsed_s: float,
        extra: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            row = self.rows[idx]
            if row.get("state") != "reserved":
                raise ValueError("Reservation already reconciled")
            if type(units) is not int or units < 0 or state not in {"unknown_billing","ok","rate_limited"}:
                raise ValueError("Invalid settlement")
            if extra and set(extra) & {"units", "state", "hash", "reserve_units", "retry_authorized"}:
                raise ValueError("Cannot overwrite billing fields")
            if state == "unknown_billing":
                units = int(row["reserve_units"])
                if self.experiment_budget is not None:
                    with self.experiment_budget._lock:
                        self.experiment_budget.blocked = True
            reserved = int(row.get("reserve_units", 0))
            if units > reserved and self.experiment_budget:
                with self.experiment_budget._lock:
                    self.experiment_budget.overrun = True
            row["state"] = state
            row["units"] = int(units)
            row["usage"] = usage
            row["elapsed"] = round(elapsed_s, 4)
            if extra:
                row.update(extra)
            _atomic_write_json(self.path, self.rows)
            if self.experiment_budget is not None:
                self.experiment_budget.settle(reserved, int(units))

    def summary(self) -> dict[str, Any]:
        with self._lock:
            writes = [r for r in self.rows if r.get("kind") == "write" and r.get("state") == "ok"]
            embeds = [
                r for r in self.rows
                if (r.get("kind") in ("query", "document") or str(r.get("kind", "")).startswith("embed_"))
                and r.get("state") == "ok"
            ]
            failures = [r for r in self.rows if r.get("state") != "ok"]
            latencies = sorted(float(r.get("elapsed", 0.0)) for r in writes)

            def _pct(vals: list[float], p: float) -> float:
                if not vals:
                    return 0.0
                i = min(len(vals) - 1, int(round((len(vals) - 1) * p)))
                return round(vals[i], 3)

            pt = sum(int((r.get("usage") or {}).get("prompt_tokens", 0)) for r in writes)
            ct = sum(int(((r.get("usage") or {}).get("prompt_tokens_details") or {}).get("cached_tokens", 0)) for r in writes)
            cwt = sum(int(((r.get("usage") or {}).get("prompt_tokens_details") or {}).get("cache_write_tokens", 0)) for r in writes)
            ot = sum(int((r.get("usage") or {}).get("completion_tokens", 0)) for r in writes)
            spent_units = sum(int(r.get("units", r.get("reserve_units", 0))) for r in self.rows)
            return {
                "writes_ok": len(writes),
                "embeds_ok": len(embeds),
                "failures": len(failures),
                "spent_inr_guard_100": round(spent_units / UNITS_PER_INR, 4),
                "prompt_tokens": pt,
                "cached_tokens": ct,
                "cache_write_tokens": cwt,
                "uncached_tokens": max(0, pt - ct - cwt),
                "cache_hit_pct": round((ct / pt * 100.0) if pt else 0.0, 2),
                "output_tokens": ot,
                "write_latency_p50_s": _pct(latencies, 0.50),
                "write_latency_p95_s": _pct(latencies, 0.95),
                "write_latency_max_s": _pct(latencies, 1.00),
            }


def validate_experiment_ledgers(output_root: Path, budget: ExperimentBudget) -> None:
    with budget._lock:
        paths = sorted(output_root.glob("**/ledger.json"))
        total = 0
        unresolved = False
        for path in paths:
            rows = json.loads(path.read_text(encoding="utf-8"))
            for row in rows:
                total += int(row.get("units", row.get("reserve_units", 0)))
                budget.overrun |= row.get("units", 0) > row["reserve_units"]
                unresolved |= row.get("state") in ("reserved", "unknown_billing")
        if not paths and budget._reserved_or_spent_units:
            raise UnknownBillingError("Budget has charges but ledgers are missing")
        if unresolved:
            budget.blocked = True
            budget._persist()
            raise UnknownBillingError("Unresolved ledger charges")
        budget._reserved_or_spent_units = total
        budget.blocked = False
        budget._persist()
        if budget.overrun or total > budget.cap_units:
            raise CapExceededError("Actual charges exceed experiment cap")


def resolve_uncertain_charge(output_root: Path, budget: ExperimentBudget, path: Path, idx: int, *, evidence: str, confirmed_units: int | None = None, charge_full_reservation: bool = False, authorize_retry: bool = False) -> None:
    if confirmed_units is not None and (type(confirmed_units) is not int or charge_full_reservation):
        raise ValueError("Provide one integer charge or approve full reservation")
    if path.resolve().parent.parent != output_root.resolve() or path.name != "ledger.json":
        raise ValueError("Wrong experiment ledger path")
    if not evidence.strip():
        raise ValueError("Evidence required")
    with budget._lock:
        rows = json.loads(path.read_text(encoding="utf-8"))
        row = rows[idx]
        prior = row.get("state")
        if prior not in ("reserved", "unknown_billing", "resolved"):
            raise ValueError("Charge is not uncertain")
        if prior == "resolved" and (confirmed_units is not None or charge_full_reservation):
            raise ValueError("A resolved charge cannot be settled twice")
        if prior != "resolved" and confirmed_units is None and not charge_full_reservation:
            raise ValueError("Charge evidence required")
        units = int(row.get("units", row.get("reserve_units", 0))) if prior == "resolved" else (int(row["reserve_units"]) if charge_full_reservation else int(confirmed_units))
        if units < 0:
            raise ValueError("Negative charge")
        row.setdefault("history", []).append({
            "prior_state": prior, "evidence": evidence, "ts": time.time(),
            "units": units, "retry_authorized": authorize_retry or units == 0,
        })
        row.update(state="resolved", units=units, retry_authorized=authorize_retry or units == 0)
        _atomic_write_json(path, rows)
        try:
            validate_experiment_ledgers(output_root, budget)
        except UnknownBillingError:
            pass


class SharedEmbeddingCache:
    """Thread-safe exact embedding cache verifying `(model, dims, action, text)` on every lookup."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, Any]] = {}
        self.hits = 0
        self.misses = 0
        if path.exists():
            self._entries = json.loads(path.read_text(encoding="utf-8"))

    def get(self, model: str, dims: int, action: str, text: str) -> list[float] | None:
        key = embedding_cache_key(model, dims, action, text)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self.misses += 1
                return None
            if (
                entry.get("model") != model
                or int(entry.get("dims", -1)) != dims
                or entry.get("action") != action
                or entry.get("text_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest()
                or not isinstance(entry.get("vector"), list)
                or len(entry["vector"]) != dims
            ):
                raise EmbeddingCacheMismatchError(f"Embedding cache metadata/dim mismatch for key {key[:12]}")
            self.hits += 1
            return list(entry["vector"])

    def put(self, model: str, dims: int, action: str, text: str, vector: list[float]) -> None:
        if len(vector) != dims:
            raise EmbeddingCacheMismatchError(f"Refusing to cache vector of dim {len(vector)} (expected {dims})")
        key = embedding_cache_key(model, dims, action, text)
        with self._lock:
            self._entries[key] = {
                "model": model,
                "dims": dims,
                "action": action,
                "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "vector": list(vector),
            }
            _atomic_write_json(self.path, self._entries)


# ---------------------------------------------------------------------------
# Transports (Offline Mock + Gated Live OpenRouter Flex & Gemini Embedding 2)
# ---------------------------------------------------------------------------


ChatTransport = Callable[[list[dict[str, str]], str, float, int], dict[str, Any]]
EmbedTransport = Callable[[str, str], tuple[list[float], int]]


def embedding_reservation_units(text: str, kind: str) -> int:
    from evals.companion_memory.five_way_runner import _gemini_embed_text
    return max(1, len(_gemini_embed_text(text, kind).encode("utf-8"))) * EMBED_UNITS_PER_TOKEN


def chat_reservation_units(messages: list[dict[str, str]], max_tokens: int) -> int:
    count = len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 256
    # At ₹100/USD the maximum input rate costs 62.5 units per byte and output 250 per token.
    return (count * 125 + 1) // 2 + max_tokens * 250


def _units_from_chat_usage(usage: dict[str, Any]) -> int:
    if not isinstance(usage, dict):
        raise UnknownBillingError("Missing usage")
    for key in ("prompt_tokens", "completion_tokens"):
        value = usage.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise UnknownBillingError("Invalid token usage")
    cost = usage.get("cost")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost <= 0:
        raise UnknownBillingError("Invalid cost")
    if not usage["prompt_tokens"]:
        raise UnknownBillingError("Missing prompt tokens")
    details = usage.get("prompt_tokens_details")
    if details is not None:
        if not isinstance(details, dict):
            raise UnknownBillingError("Invalid usage details")
        counts = [details.get(k, 0) for k in ("cached_tokens", "cache_write_tokens")]
        if any(type(x) is not int or x < 0 for x in counts) or sum(counts) > usage["prompt_tokens"]:
            raise UnknownBillingError("Invalid cache accounting")
    return int((Decimal(str(cost)) * int(FX_GUARD) * UNITS_PER_INR).to_integral_value(rounding=ROUND_CEILING))


def make_live_openrouter_flex_transport(api_key: str, *, expected_model: str = MODEL_ID, expected_provider: str = PROVIDER_ID) -> ChatTransport:
    """Strict OpenRouter Flex transport for GPT-6 Luna — zero auto-fallback."""
    import httpx

    def _call(messages: list[dict[str, str]], model: str, temperature: float, max_tokens: int) -> dict[str, Any]:
        if model != expected_model:
            raise ProviderMismatchError(f"Requested model {model!r} does not match pinned {expected_model!r}")
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "service_tier": "flex",
            "provider": {"only": ["openai/flex"], "allow_fallbacks": False, "data_collection": "deny", "max_price": {"prompt": 0.05, "completion": 0.25, "request": 0}},
            "reasoning": {"effort": "minimal", "exclude": True},
        }
        with httpx.Client(timeout=150.0) as client:
            resp = client.post(
                OPENROUTER_CHAT_URL,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
            )
        if resp.status_code == 429:
            raise RateLimitError("OpenRouter HTTP 429 rate-limit rejection (no auto-fallback).")
        if resp.status_code != 200:
            raise RuntimeError(f"OpenRouter HTTP {resp.status_code}: {resp.text[:240]}")
        data = resp.json() or {}
        resp_model = str(data.get("model") or "")
        resp_provider = str(data.get("provider") or "")
        if resp_model not in {expected_model, "openai/gpt-6-luna-20260922"}:
            raise ProviderMismatchError(f"Wrong model returned: {resp_model!r} (expected {expected_model!r})")
        if not resp_provider or resp_provider != expected_provider:
            raise ProviderMismatchError(f"Wrong or missing provider returned: {resp_provider!r} (expected {expected_provider!r})")
        choices = data.get("choices") or []
        content = str(((choices[0] or {}).get("message") or {}).get("content") or "") if choices else ""
        usage = data.get("usage")
        if not isinstance(usage, dict):
            raise UnknownBillingError("OpenRouter response missing usage information.")
        return {
            "raw": content,
            "usage": usage,
            "model": resp_model,
            "provider": resp_provider,
            "finish": str((choices[0] or {}).get("finish_reason") or "") if choices else "",
        }

    return _call


def make_offline_mock_embed_transport(dims: int = EMBED_DIMS) -> EmbedTransport:
    def _embed(text: str, action: str) -> tuple[list[float], int]:
        v = [0.0] * dims
        for tok in re.findall(r"[a-z0-9\u0B80-\u0BFF]+", str(text).lower()):
            v[int(hashlib.sha256(tok.encode()).hexdigest()[:8], 16) % dims] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v], max(1, len(str(text)) // 4)

    return _embed


def make_offline_mock_chat_transport(approach: str) -> ChatTransport:
    def _chat(messages: list[dict[str, str]], model: str, temperature: float, max_tokens: int) -> dict[str, Any]:
        user_txt = str(messages[-1].get("content") or "")
        m_curr = re.search(r"### Current Message[^\n]*\n(?:id: ([^\n]+)\n)?role: [^\n]+\ncontent: (.*?)(?:\n\n# Output:|\Z)", user_txt, re.S)
        turn_id = (m_curr.group(1) or "m-1").strip() if m_curr else "m-1"
        curr_text = (m_curr.group(2) if m_curr else user_txt[:120]).strip()
        short = curr_text[:120]
        if approach == "C":
            raw = json.dumps(
                {
                    "memory": [
                        {
                            "id": "0",
                            "attributed_to": "user",
                            "semantic": {
                                "action": short,
                                "source_message_ids": [turn_id],
                                "evidence_type": "explicit",
                            },
                        }
                    ]
                },
                ensure_ascii=False,
            )
        else:
            raw = json.dumps(
                {"memory": [{"id": "0", "text": short, "attributed_to": "user"}]},
                ensure_ascii=False,
            )
        pt = len(str(messages[0].get("content") or "")) // 4 + len(user_txt) // 4
        ct = len(str(messages[0].get("content") or "")) // 4
        return {
            "raw": raw,
            "model": model,
            "provider": PROVIDER_ID,
            "finish": "stop",
            "usage": {
                "prompt_tokens": pt,
                "completion_tokens": 45,
                "cost": (ct * R_CACHE + max(0, pt - ct) * R_CW + 45 * R_OUT),
                "prompt_tokens_details": {"cached_tokens": ct, "cache_write_tokens": max(0, pt - ct)},
            },
        }

    return _chat


class GuardedPhase2Gateway:
    """Drop-in gateway for `mem0_refined.rebuild()` backed by `ResumableLedger` + `SharedEmbeddingCache`."""

    def __init__(
        self,
        *,
        tenant_id: str,
        ledger: ResumableLedger,
        embed_cache: SharedEmbeddingCache,
        chat_transport: ChatTransport,
        embed_transport: EmbedTransport,
        model: str = MODEL_ID,
        embed_model: str = EMBED_MODEL_ID,
        embed_dims: int = EMBED_DIMS,
    ) -> None:
        self.tenant_id = tenant_id
        self.ledger = ledger
        self.embed_cache = embed_cache
        self.chat_transport = chat_transport
        self.embed_transport = embed_transport
        self.model = model
        self.embed_model = embed_model
        self.embed_dims = embed_dims

    def embed(self, text: str, kind: str = "embed_document", case_id: str = "") -> list[float]:
        with self.embed_cache._lock:
            cached = self.embed_cache.get(self.embed_model, self.embed_dims, kind, text)
            if cached is not None:
                return cached
            req_hash = embedding_cache_key(self.embed_model, self.embed_dims, kind, text)
            reserve_units = embedding_reservation_units(text, kind)
            idx = self.ledger.reserve(call_id=case_id, kind=kind, model=self.embed_model, req_hash=req_hash, reserve_units=reserve_units)
            t0 = time.monotonic()
            try:
                vec, actual_tok = self.embed_transport(text, kind)
            except Exception as exc:
                self.ledger.reconcile(idx, state="unknown_billing", units=reserve_units, usage={}, elapsed_s=time.monotonic() - t0, extra={"error": repr(exc)})
                raise
            if (not isinstance(vec, list) or len(vec) != self.embed_dims
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in vec)):
                self.ledger.reconcile(idx, state="unknown_billing", units=reserve_units, usage={}, elapsed_s=time.monotonic() - t0, extra={"error": "dim_mismatch"})
                raise EmbeddingCacheMismatchError("Malformed provider embedding")
            if isinstance(actual_tok, bool) or not isinstance(actual_tok, int) or actual_tok <= 0:
                self.ledger.reconcile(
                    idx, state="unknown_billing", units=reserve_units, usage={}, elapsed_s=time.monotonic() - t0, extra={"error": "missing_embed_usage"}
                )
                raise UnknownBillingError("Embedding response missing promptTokenCount usage.")
            tok_used = int(actual_tok)
            units = tok_used * EMBED_UNITS_PER_TOKEN
            # Keep the reservation outstanding until a durable vector exists.
            try:
                self.embed_cache.put(self.embed_model, self.embed_dims, kind, text, vec)
            except Exception:
                self.ledger.reconcile(idx, state="unknown_billing", units=reserve_units,
                                      usage={"input_tokens": tok_used}, elapsed_s=time.monotonic() - t0)
                raise
            self.ledger.reconcile(idx, state="ok", units=units, usage={"input_tokens": tok_used}, elapsed_s=time.monotonic() - t0)
            return list(vec)

    def chat(
        self,
        *,
        case_id: str,
        kind: str,
        purpose: str,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        if model != self.model:
            raise ProviderMismatchError(f"Refusing unpinned model {model!r}; pinned is {self.model!r}")
        req_hash = request_digest(self.tenant_id, case_id, model, purpose, messages, temperature, max_tokens)
        done = self.ledger.find_completed(req_hash)
        if done is not None:
            return str(done.get("raw") or "")
        reserve_units = chat_reservation_units(messages, max_tokens)
        idx = self.ledger.reserve(call_id=case_id, kind="write", model=model, req_hash=req_hash, reserve_units=reserve_units)
        t0 = time.monotonic()
        try:
            res = self.chat_transport(messages, model, temperature, max_tokens)
            if not isinstance(res, dict):
                raise UnknownBillingError("Malformed provider response")
        except Exception as exc:
            # HTTP 429 is definitely unbilled; timeouts/unknown post-send errors retain reservation as unknown_billing.
            if isinstance(exc, RateLimitError):
                self.ledger.reconcile(idx, state="rate_limited", units=0, usage={}, elapsed_s=time.monotonic() - t0, extra={"error": repr(exc)})
            else:
                self.ledger.reconcile(idx, state="unknown_billing", units=reserve_units, usage={}, elapsed_s=time.monotonic() - t0, extra={"error": repr(exc)})
            raise
        elapsed = time.monotonic() - t0
        resp_model = str(res.get("model") or "")
        resp_provider = str(res.get("provider") or "")
        if resp_model not in {self.model, "openai/gpt-6-luna-20260922"}:
            self.ledger.reconcile(idx, state="unknown_billing", units=reserve_units, usage={}, elapsed_s=elapsed, extra={"error": f"wrong_model:{resp_model}"})
            raise ProviderMismatchError(f"Wrong model returned: {resp_model!r}")
        if not resp_provider or resp_provider != PROVIDER_ID:
            self.ledger.reconcile(idx, state="unknown_billing", units=reserve_units, usage={}, elapsed_s=elapsed, extra={"error": f"wrong_provider:{resp_provider}"})
            raise ProviderMismatchError(f"Wrong or missing provider returned: {resp_provider!r}")
        try:
            units = _units_from_chat_usage(res.get("usage"))
        except (UnknownBillingError, ValueError, OverflowError) as exc:
            self.ledger.reconcile(idx, state="unknown_billing", units=reserve_units, usage={}, elapsed_s=elapsed, extra={"error": str(exc)})
            raise
        raw = res.get("raw")
        if not isinstance(raw, str) or not raw.strip() or res.get("finish") not in (None, "stop"):
            self.ledger.reconcile(idx, state="unknown_billing", units=reserve_units,
                                  usage=res["usage"], elapsed_s=elapsed, extra={"error": "incomplete response"})
            raise UnknownBillingError("Incomplete result. Review billed usage before retrying.")
        self.ledger.reconcile(
            idx,
            state="ok",
            units=units,
            usage=res["usage"],
            elapsed_s=elapsed,
            extra={"raw": raw, "model": resp_model, "provider": resp_provider or PROVIDER_ID, "finish": res.get("finish", ""), "purpose": purpose},
        )
        return raw


# ---------------------------------------------------------------------------
# Exact Probe Mapping & 2-Layer Blind Review Packets (Issue 2 Fix)
# ---------------------------------------------------------------------------


def _resolve_exact_probe(case_obj: dict[str, Any], probe_id: str, snapshot: dict[str, Any]) -> tuple[str, int, str]:
    """Strictly match `probe_id` against `case_obj['probes']`; reject missing/ambiguous/mismatched."""
    matches = [tuple(p) for p in (case_obj.get("probes") or []) if p[0] == probe_id]
    if not matches:
        raise ValueError(f"Probe ID {probe_id!r} not found in case {case_obj.get('case_id')!r}")
    if len(matches) > 1:
        raise ValueError(f"Ambiguous duplicate probe ID {probe_id!r} in case {case_obj.get('case_id')!r}")
    pid, cutoff, question = str(matches[0][0]), int(matches[0][1]), str(matches[0][2])
    if snapshot.get("probe_id") is not None and str(snapshot["probe_id"]) != pid:
        raise ValueError(f"Snapshot probe_id {snapshot['probe_id']!r} != expected {pid!r}")
    if int(snapshot.get("cutoff", -1)) != cutoff:
        raise ValueError(f"Snapshot cutoff {snapshot.get('cutoff')!r} != probe cutoff {cutoff!r} for {pid!r}")
    if str(snapshot.get("query") or "") != question:
        raise ValueError(f"Snapshot query mismatch for {pid!r}: {snapshot.get('query')!r} != {question!r}")
    return pid, cutoff, question


def _validate_no_future_leak(case_obj: dict[str, Any], cutoff: int, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    visible_turns = [
        {"id": t["id"], "role": t["role"], "content": t["content"], "ts": t["ts"]}
        for t in case_obj["turns"][:cutoff]
    ]
    allowed_ids = {t["id"] for t in visible_turns}
    for src, _ in snapshot.get("stored") or []:
        if src not in allowed_ids:
            raise ValueError(f"Future/foreign memory source {src!r} leaked past cutoff {cutoff}")
    return visible_turns


def build_semantic_blind_packet(
    *,
    anonymous_id: str,
    probe_id: str,
    case_obj: dict[str, Any],
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Layer 1 — Strictly anonymised semantic grading packet.

    Matches exact `(probe_id, cutoff, question)`, requires actual `final_handoff_text`
    (never substitutes raw retrieved context), and strips all approach/mode/model/schema metadata.
    """
    pid, cutoff, question = _resolve_exact_probe(case_obj, probe_id, snapshot)
    visible_turns = _validate_no_future_leak(case_obj, cutoff, snapshot)
    if "final_handoff_text" not in snapshot or not str(snapshot["final_handoff_text"]).strip():
        raise ValueError(f"Snapshot for {pid!r} is missing actual `final_handoff_text` (refusing to substitute retrieved context).")
    return {
        "layer": "1_blind_semantic",
        "anonymous_packet_id": anonymous_id,
        "probe_id": pid,
        "cutoff": cutoff,
        "question": question,
        "conversation_through_cutoff": visible_turns,
        "stored_memory": [{"source_message_id": src, "text": txt} for src, txt in (snapshot.get("stored") or [])],
        "retrieved_memory": list(snapshot.get("selected") or []),
        "final_handoff_to_reply": str(snapshot["final_handoff_text"]),
        "grading_dimensions": list(BLIND_DIMENSIONS),
    }


def build_diagnostic_packet(
    *,
    anonymous_id: str,
    probe_id: str,
    case_obj: dict[str, Any],
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Layer 2 — Diagnostic packet opened ONLY AFTER Layer 1 semantic grades are frozen."""
    pid, cutoff, question = _resolve_exact_probe(case_obj, probe_id, snapshot)
    visible_turns = _validate_no_future_leak(case_obj, cutoff, snapshot)
    if "final_handoff_text" not in snapshot or not str(snapshot["final_handoff_text"]).strip():
        raise ValueError(f"Snapshot for {pid!r} is missing actual `final_handoff_text`.")
    return {
        "layer": "2_diagnostic",
        "anonymous_packet_id": anonymous_id,
        "probe_id": pid,
        "writer_mode": snapshot.get("writer_mode"),
        "cutoff": cutoff,
        "question": question,
        "stages": {
            "stage_1_original_conversation": visible_turns,
            "stage_2_raw_extraction": [
                {"turn_id": x.get("turn_id"), "raw": x.get("raw")}
                for x in (snapshot.get("raw_extractions") or [])
            ],
            "stage_3_structured_validation": {
                "stats": dict(snapshot.get("structured_stats") or {}),
                "errors": list(snapshot.get("validation_errors") or []),
                "per_turn": [
                    {
                        "turn_id": x.get("turn_id"),
                        "ok": x.get("ok"),
                        "item_reports": x.get("item_reports"),
                        "valid_items": x.get("valid_items"),
                    }
                    for x in (snapshot.get("raw_extractions") or [])
                ],
            },
            "stage_4_stored_memory": [{"source_message_id": src, "text": txt} for src, txt in (snapshot.get("stored") or [])],
            "stage_5_retrieved_memory": {
                "selected": list(snapshot.get("selected") or []),
                "reasons": list(snapshot.get("reasons") or []),
                "context_text": snapshot.get("context_text") or "",
            },
            "stage_6_final_handoff_to_reply": {
                "final_handoff_text": str(snapshot["final_handoff_text"]),
                "priority_pins": dict(snapshot.get("priority_pins") or {}),
                "safety_check": bool(snapshot.get("safety_check", False)),
                "unresolved_owner": bool(snapshot.get("unresolved_owner", False)),
                "focus": str(snapshot.get("focus") or ""),
            },
        },
    }


def build_blind_packet(*, anonymous_id: str, case_obj: dict[str, Any], snapshot: dict[str, Any], probe_id: str | None = None) -> dict[str, Any]:
    """Backward-compatible wrapper enforcing strict exact `probe_id` matching."""
    pid = probe_id or snapshot.get("probe_id")
    if not pid:
        raise ValueError("probe_id is required (refusing to guess probes[0]).")
    return build_semantic_blind_packet(anonymous_id=anonymous_id, probe_id=str(pid), case_obj=case_obj, snapshot=snapshot)


# ---------------------------------------------------------------------------
# Dataset Loading & Complete End-to-End Execution
# ---------------------------------------------------------------------------


def load_dataset(dataset_name: str) -> tuple[Path, list[dict[str, Any]]]:
    if dataset_name == "holdout30-v1":
        ds_dir = HOLDOUT_30_V1_DIR
        verify_manifest(ds_dir)
        return ds_dir, json.loads((ds_dir / "inputs.json").read_text(encoding="utf-8"))
    if dataset_name == "holdout30-v2":
        ds_dir = HOLDOUT_30_V2_DIR
        verify_manifest(ds_dir, required_files=("inputs.json", "answer-key.json", "rubric.json", "cross_lingual_probes.json"))
        return ds_dir, json.loads((ds_dir / "inputs.json").read_text(encoding="utf-8"))
    if dataset_name == "regression12":
        ds_dir = REGRESSION_12_DIR
        verify_manifest(ds_dir)
        inputs = json.loads((ds_dir / "inputs.json").read_text(encoding="utf-8"))
        cutoffs = {"KT2": 24, "JT1": 24, "JT2": 48}
        out = []
        for idx, conv in enumerate(["KT1", "KT2", "JT1", "JT2"]):
            if conv not in cutoffs:
                continue
            max_t = cutoffs[conv]
            obj = inputs[idx]
            out.append(
                {
                    "case_id": conv,
                    "language": obj.get("language", "ta-en" if conv.startswith("KT") else "ta"),
                    "turns": obj["turns"][:max_t],
                    "probes": [p for p in obj["probes"] if int(p[1]) <= max_t],
                }
            )
        return ds_dir, out
    if dataset_name == "sealed12":
        ds_dir = SEALED_12_DIR
        verify_manifest(ds_dir)
        return ds_dir, json.loads((ds_dir / "inputs.json").read_text(encoding="utf-8"))
    raise ValueError(f"Unknown dataset {dataset_name!r}")


def _run_contract(
    dataset: str, directory: Path, cases: list, approaches: list[str], cap: float, offline: bool
) -> dict:
    from importlib.metadata import version

    sources = (
        "evals/companion_memory/phase2_causal_eval.py",
        "evals/companion_memory/phase2_artifacts.py",
        "evals/companion_memory/mem0_refined.py",
        "evals/companion_memory/five_way_runner.py",
        "evals/companion_memory/phase2/reliability.py",
        "app/companion/memory_v3/mem0_oss_adapter.py",
        "app/companion/memory_v3/writer_modes.py",
        "app/companion/memory_v3/structured_writer.py",
    )
    prompts = {"A": ANRIL_BOUNDED_CONTEXT_RULES, "B": ANRIL_BOUNDED_CONTEXT_V2_RULES,
               "C": ANRIL_STRUCTURED_CONTEXT_RULES}
    return {
        "schema": 1, "mode": "offline_mock" if offline else "live_paid",
        "paid_approved": not offline, "cap_inr": float(cap), "fx_guard": FX_GUARD,
        "dataset": dataset, "cases_digest": request_digest(cases),
        "dataset_files": verify_manifest(directory),
        "sources": {s: hashlib.sha256((BACKEND_DIR / s).read_bytes()).hexdigest() for s in sources},
        "mem0ai_version": version("mem0ai"),
        "approaches": {
            a: {"writer": APPROACH_TO_MODE[a], "rules_digest": request_digest(ANRIL_WRITER_RULES, prompts[a]),
                "max_tokens": STRUCTURED_MAX_TOKENS if a == "C" else 400} for a in approaches
        },
        "model": MODEL_ID, "route": "mock" if offline else "openai/flex",
        "reasoning": "minimal", "provider": PROVIDER_ID, "allow_fallbacks": False,
        "embedding": {"model": EMBED_MODEL_ID, "dimensions": EMBED_DIMS},
        "retrieval": {"budget": 800, "timezone": str(IST)},
    }


def execute_evaluation(
    *,
    dataset_name: str,
    approaches: list[str],
    output_root: Path,
    cap_inr: float,
    chat_transport_factory: Callable[[str], ChatTransport] | None = None,
    embed_transport: EmbedTransport | None = None,
    offline_mock: bool = True,
    max_workers: int = 1,
    approve_paid: bool = False,
) -> dict[str, Any]:
    from evals.companion_memory.phase2_artifacts import experiment_files

    if not math.isfinite(cap_inr) or cap_inr <= 0:
        raise ValueError("A finite positive cap is required")
    if not offline_mock and dataset_name == "holdout30-v2" and cap_inr > 25:
        raise ValueError("The main comparison has a ceiling of ₹25")
    if not approaches or len(set(approaches)) != len(approaches) or set(approaches) - set(APPROACH_TO_MODE):
        raise ValueError("Choose distinct approaches from A, B, C")
    if type(offline_mock) is not bool:
        raise ValueError("Execution mode must be explicit")
    if not offline_mock and (approve_paid is not True or chat_transport_factory or embed_transport):
        raise ValueError("Paid runs require approval and the pinned transports")
    if offline_mock and approve_paid:
        raise ValueError("Conflicting execution modes")
    directory, cases = load_dataset(dataset_name)
    contract = _run_contract(dataset_name, directory, cases, approaches, cap_inr, offline_mock)
    output_root = output_root.resolve()
    with experiment_files(output_root, contract) as files:
        if not offline_mock:
            from evals.companion_memory.five_way_runner import make_live_gemini_embed_transport

            router = os.environ.get("OPENROUTER_API_KEY", "").strip()
            gemini = os.environ.get("GEMINI_API_KEY", "").strip()
            if not router or not gemini:
                raise ValueError("Missing provider credentials")
            chat_transport_factory = lambda _: make_live_openrouter_flex_transport(router)
            embed_transport = make_live_gemini_embed_transport(gemini)
        return _execute_locked(dataset_name=dataset_name, ds_dir=directory, cases=cases,
                               approaches=approaches, output_root=output_root, cap_inr=cap_inr,
                               offline_mock=offline_mock, max_workers=max_workers,
                               chat_transport_factory=chat_transport_factory, embed_transport=embed_transport,
                               experiment_id=files.experiment_id)


def reconcile_run_charge(root: Path, approach: str, index: int, **resolution: Any) -> None:
    """Offline only. Pass provider evidence or explicit approval to charge the full reservation."""
    from evals.companion_memory.phase2_artifacts import experiment_files

    contract = json.loads((root / "experiment-manifest.json").read_bytes())["contract"]
    with experiment_files(root, contract):
        mode = contract["approaches"][approach]["writer"]
        if APPROACH_TO_MODE.get(approach) != mode or index < 0:
            raise ValueError("Invalid ledger selection")
        budget = ExperimentBudget(contract["cap_inr"], root / "experiment-budget.json")
        ledger = root / f"approach-{approach}-{mode}" / "ledger.json"
        resolve_uncertain_charge(root, budget, ledger, index, **resolution)


def _execute_locked(
    *, ds_dir: Path, cases: list, experiment_id: str,
    dataset_name: str,
    approaches: list[str],
    output_root: Path,
    cap_inr: float,
    chat_transport_factory: Callable[[str], ChatTransport] | None = None,
    embed_transport: EmbedTransport | None = None,
    offline_mock: bool = True,
    max_workers: int = 1,
) -> dict[str, Any]:
    """Execute approaches end-to-end with isolated stores, shared exact embedding cache, and resumable ledgers."""
    from evals.companion_memory import mem0_refined as mr
    from evals.companion_memory.v3_harness import block_network

    output_root.mkdir(parents=True, exist_ok=True)
    budget = ExperimentBudget(cap_inr=cap_inr, state_path=output_root / "experiment-budget.json")
    validate_experiment_ledgers(output_root, budget)
    embed_cache = SharedEmbeddingCache(output_root / "embed_cache.json")
    eff_embed = embed_transport or make_offline_mock_embed_transport()
    eff_chat_factory = chat_transport_factory or make_offline_mock_chat_transport

    def _run_one_approach(approach: str) -> dict[str, Any]:
        mode = APPROACH_TO_MODE[approach]
        app_dir = output_root / f"approach-{approach}-{mode}"
        app_dir.mkdir(parents=True, exist_ok=True)
        ledger = ResumableLedger(app_dir / "ledger.json", cap_inr=cap_inr, experiment_budget=budget)
        gw = GuardedPhase2Gateway(
            tenant_id=f"eval-{dataset_name}-{approach}",
            ledger=ledger,
            embed_cache=embed_cache,
            chat_transport=eff_chat_factory(approach),
            embed_transport=eff_embed,
        )
        blind_packets: list[dict[str, Any]] = []
        diag_packets: list[dict[str, Any]] = []
        agg_struct_stats = {k: 0 for k in STRUCTURED_CLASSIFICATIONS} if approach == "C" else {}

        for case_obj in cases:
            cid = str(case_obj["case_id"])
            snap_file = app_dir / f"snapshot-{cid}.json"
            if snap_file.exists():
                snaps = json.loads(snap_file.read_text(encoding="utf-8"))
            else:
                probes = [tuple(p) for p in case_obj["probes"]]
                lang = str(case_obj.get("language") or "en")
                coro = mr.rebuild(
                    gw,
                    f"{dataset_name}-{approach}-{cid}",
                    case_obj["turns"],
                    IST,
                    probes,
                    language=lang,
                    writer_mode=mode,
                    model=MODEL_ID,
                )
                snaps = asyncio.run(coro)
                _atomic_write_json(snap_file, snaps)

            for probe_id, _, _ in case_obj["probes"]:
                snap = snaps[probe_id]
                anon_id = hashlib.sha256(f"{dataset_name}:{approach}:{probe_id}".encode()).hexdigest()[:10]
                bp = build_semantic_blind_packet(anonymous_id=f"PKT-{anon_id}", probe_id=probe_id, case_obj=case_obj, snapshot=snap)
                dp = build_diagnostic_packet(anonymous_id=f"PKT-{anon_id}", probe_id=probe_id, case_obj=case_obj, snapshot=snap)
                blind_packets.append(bp)
                diag_packets.append(dp)
            if approach == "C" and case_obj["probes"]:
                # Sum cumulative per-conversation stats ONCE from the max-cutoff probe (no multi-probe double counting).
                max_probe_id = max(case_obj["probes"], key=lambda p: int(p[1]))[0]
                max_stats = snaps[max_probe_id].get("structured_stats") or {}
                for k in STRUCTURED_CLASSIFICATIONS:
                    agg_struct_stats[k] = agg_struct_stats.get(k, 0) + int(max_stats.get(k, 0))

        _atomic_write_json(app_dir / "blind_packets_layer1.json", blind_packets)
        _atomic_write_json(app_dir / "diagnostic_packets_layer2.json", diag_packets)
        summary = {
            "approach": approach,
            "writer_mode": mode,
            "dataset": dataset_name,
            "packets_count": len(blind_packets),
            "unique_probe_ids": len({p["probe_id"] for p in blind_packets}),
            "unique_questions": len({p["question"] for p in blind_packets}),
            "structured_stats": agg_struct_stats,
            "ledger": ledger.summary(),
        }
        _atomic_write_json(app_dir / "summary.json", summary)
        return summary

    def _exec() -> dict[str, Any]:
        if max_workers > 1 and len(approaches) > 1:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                results = list(pool.map(_run_one_approach, approaches))
        else:
            results = [_run_one_approach(a) for a in approaches]
        report = {
            "dataset": dataset_name,
            "experiment_id": experiment_id,
            "dataset_dir": str(ds_dir),
            "offline_mock": offline_mock,
            "approaches": {r["approach"]: r for r in results},
            "experiment_budget_spent_inr_guard_100": budget.spent_inr(),
            "experiment_cap_inr": cap_inr,
            "embed_cache_hits": embed_cache.hits,
            "embed_cache_misses": embed_cache.misses,
        }
        _atomic_write_json(output_root / "run_report.json", report)
        return report

    if offline_mock:
        with block_network():
            return _exec()
    return _exec()


# ---------------------------------------------------------------------------
# Cost Estimator (All 7 Scenarios — Verified Rates & Calibrated Empirical Stats)
# ---------------------------------------------------------------------------


def _static_addendum_tokens(approach: str) -> int:
    if approach == "A":
        chars = len(ANRIL_WRITER_RULES) + len(ANRIL_BOUNDED_CONTEXT_RULES)
    elif approach == "B":
        chars = len(ANRIL_BOUNDED_CONTEXT_V2_RULES)
    elif approach == "C":
        chars = len(ANRIL_WRITER_RULES) + len(ANRIL_STRUCTURED_CONTEXT_RULES)
    else:
        raise ValueError(f"Unknown approach {approach!r}")
    return round(chars / 3.6)


def estimate_cost_for_approach(
    approach: str,
    cases: list[dict[str, Any]],
    *,
    reuse_query_embeddings_from_shared_cache: bool,
    reuse_doc_embeddings_possible: bool = False,
) -> dict[str, Any]:
    n_writes = 0
    n_probes = 0
    pair_tokens = 0
    for c in cases:
        max_cutoff = max(int(p[1]) for p in c["probes"])
        n_probes += len(c["probes"])
        prev_msg: dict[str, str] | None = None
        for turn in c["turns"][:max_cutoff]:
            turn_msg = {"role": turn["role"], "content": turn["content"]}
            if turn["role"] == "user":
                n_writes += 1
                if approach == "B":
                    blk = format_turn_pair_v2_block(prev_msg, turn_msg)
                elif approach == "C":
                    blk = format_structured_turn_pair_block(
                        prev_msg, turn_msg, previous_message_id=(prev_msg or {}).get("id"), current_message_id=turn["id"]
                    )
                else:
                    blk = format_turn_pair_block(prev_msg, turn_msg)
                pair_tokens += round(len(blk) / 3.0)
            if str(turn["content"]).strip():
                prev_msg = {**turn_msg, "id": turn["id"]}

    return _estimate_counts(approach, len(cases), n_writes, n_probes, pair_tokens,
                            reuse_query_embeddings_from_shared_cache, reuse_doc_embeddings_possible)


def _estimate_counts(approach, conversations, n_writes, n_probes, pair_tokens,
                     reuse_query_embeddings_from_shared_cache=False, reuse_doc_embeddings_possible=False):
    sys_add_tok = _static_addendum_tokens(approach)
    sys_total_tok = BASE_SYS_TOKENS + sys_add_tok
    dyn_other_tok = n_writes * EMPIRICAL_BASE_USER_CTX_TOKENS + pair_tokens
    input_total = n_writes * sys_total_tok + dyn_other_tok

    n_doc_embed = 0 if reuse_doc_embeddings_possible else n_writes
    n_q_ingest = 0 if reuse_query_embeddings_from_shared_cache else n_writes
    n_q_probe = 0 if reuse_query_embeddings_from_shared_cache else n_probes
    n_embed_total = n_doc_embed + n_q_ingest + n_q_probe
    serial_s = n_writes * EMPIRICAL_WRITE_LATENCY_S + n_embed_total * EMPIRICAL_EMBED_LATENCY_S
    wall_min = serial_s / PARALLELISM / 60.0
    prefix_writes = 2 if wall_min > 30.0 else 1

    input_cached = max(0, (n_writes - prefix_writes) * sys_total_tok)
    input_cache_write = prefix_writes * sys_total_tok + max(0, dyn_other_tok - n_writes * 3)
    input_other = max(0, input_total - input_cached - input_cache_write)
    output_total = n_writes * EMPIRICAL_OUTPUT_TOK_PER_CALL[approach]
    reusable_embeds = (n_writes + n_probes) if reuse_query_embeddings_from_shared_cache else 0
    embed_tok = round(n_doc_embed * EMPIRICAL_DOC_EMB_TOK + (n_q_ingest + n_q_probe) * EMPIRICAL_QUERY_EMB_TOK)

    usd_cached = input_cached * R_CACHE + input_cache_write * R_CW + input_other * R_IN + output_total * R_OUT + embed_tok * R_EMB
    usd_uncached = input_total * R_IN + output_total * R_OUT + embed_tok * R_EMB
    cap_inr = float(int(usd_uncached * FX_GUARD * 1.25) + 1)

    return {
        "approach": approach,
        "writer_mode": APPROACH_TO_MODE[approach],
        "max_tokens": STRUCTURED_MAX_TOKENS if approach == "C" else 400,
        "conversations": conversations,
        "probes": n_probes,
        "writer_calls": n_writes,
        "embedding_calls_paid": n_embed_total,
        "reusable_embeddings": reusable_embeds,
        "tokens": {
            "static_system_addendum_est": sys_add_tok,
            "turn_pair_dynamic_est": pair_tokens,
            "input_total": input_total,
            "input_cached": input_cached,
            "input_cache_write": input_cache_write,
            "input_other_uncached": input_other,
            "output_total": output_total,
            "embed_total": embed_tok,
        },
        "cost": {
            "cached_usd": round(usd_cached, 6),
            "cached_inr_96_70": round(usd_cached * FX_REPORT, 3),
            "cached_inr_guard_100": round(usd_cached * FX_GUARD, 3),
            "uncached_usd": round(usd_uncached, 6),
            "uncached_inr_96_70": round(usd_uncached * FX_REPORT, 3),
            "uncached_inr_guard_100": round(usd_uncached * FX_GUARD, 3),
            "recommended_hard_cap_inr": cap_inr,
        },
        "est_wall_minutes": round(wall_min, 1),
    }


def estimate_all_scenarios() -> dict[str, Any]:
    _, cases_30 = load_dataset("holdout30-v2")
    _, cases_12 = load_dataset("regression12")

    s_a = estimate_cost_for_approach("A", cases_30, reuse_query_embeddings_from_shared_cache=False)
    s_b = estimate_cost_for_approach("B", cases_30, reuse_query_embeddings_from_shared_cache=False)
    s_c = estimate_cost_for_approach("C", cases_30, reuse_query_embeddings_from_shared_cache=False)

    b_shared = estimate_cost_for_approach("B", cases_30, reuse_query_embeddings_from_shared_cache=True)
    c_shared = estimate_cost_for_approach("C", cases_30, reuse_query_embeddings_from_shared_cache=True)
    comb_cg = s_a["cost"]["cached_inr_guard_100"] + b_shared["cost"]["cached_inr_guard_100"] + c_shared["cost"]["cached_inr_guard_100"]
    comb_ug = s_a["cost"]["uncached_inr_guard_100"] + b_shared["cost"]["uncached_inr_guard_100"] + c_shared["cost"]["uncached_inr_guard_100"]
    s_d = {
        "writer_calls": s_a["writer_calls"] + b_shared["writer_calls"] + c_shared["writer_calls"],
        "embedding_calls_paid": s_a["embedding_calls_paid"] + b_shared["embedding_calls_paid"] + c_shared["embedding_calls_paid"],
        "reusable_embeddings": b_shared["reusable_embeddings"] + c_shared["reusable_embeddings"],
        "tokens": {
            k: s_a["tokens"][k] + b_shared["tokens"][k] + c_shared["tokens"][k]
            for k in ("input_total", "input_cached", "input_cache_write", "input_other_uncached", "output_total", "embed_total")
        },
        "cost": {
            "cached_inr_96_70": round(s_a["cost"]["cached_inr_96_70"] + b_shared["cost"]["cached_inr_96_70"] + c_shared["cost"]["cached_inr_96_70"], 3),
            "cached_inr_guard_100": round(comb_cg, 3),
            "uncached_inr_96_70": round(s_a["cost"]["uncached_inr_96_70"] + b_shared["cost"]["uncached_inr_96_70"] + c_shared["cost"]["uncached_inr_96_70"], 3),
            "uncached_inr_guard_100": round(comb_ug, 3),
            "recommended_hard_cap_inr": 25.0,
            "early_stop_possible": True,
        },
        "est_wall_minutes": round(s_a["est_wall_minutes"] + b_shared["est_wall_minutes"] + c_shared["est_wall_minutes"], 1),
    }

    s_e = {
        f"{a}_winner": estimate_cost_for_approach(a, cases_12, reuse_query_embeddings_from_shared_cache=False)
        for a in APPROACH_TO_MODE
    }

    # Optional cross-language probes (20 English questions from v2 cross_lingual_probes.json — separate opt-in only!)
    xling_tok = round(20 * EMPIRICAL_QUERY_EMB_TOK)
    xling_usd = xling_tok * R_EMB
    s_xling = {
        "probe_calls": 20,
        "writer_calls": 0,
        "reusable_doc_and_ingest_embeddings": "100% reused from primary 30-case run",
        "embed_tokens": xling_tok,
        "cost_inr_96_70": round(xling_usd * FX_REPORT, 4),
        "cost_inr_guard_100": round(xling_usd * FX_GUARD, 4),
        "recommended_hard_cap_inr": 1.0,
        "est_wall_minutes": round(20 * EMPIRICAL_EMBED_LATENCY_S / PARALLELISM / 60.0, 2),
    }

    # Sealed 12 holdout estimate (only if present; never prints conversation texts or answers!)
    s_sealed: dict[str, Any] = {"status": "not_created_yet"}
    if SEALED_12_DIR.exists() and (SEALED_12_DIR / "manifest.json").exists():
        # Use aggregate metadata only. Never open private holdout conversations for a quote.
        summary = json.loads((SEALED_12_DIR / "manifest.json").read_bytes())["summary"]
        n = summary["writer_calls"]
        s_sealed = {
            f"{a}_winner": _estimate_counts(a, summary["total_cases"], n, summary["total_probes"], n * 150)
            for a in APPROACH_TO_MODE
        }

    return {
        "pricing_basis": {
            "model": MODEL_ID,
            "provider": PROVIDER_ID,
            "embedding_model": EMBED_MODEL_ID,
            "fx_report_inr_per_usd": FX_REPORT,
            "fx_guard_inr_per_usd": FX_GUARD,
            "usd_per_1m": {"input": 0.05, "cached_input": 0.005, "cache_write_30m": 0.0625, "output": 0.25, "embed": 0.20},
            "assumptions": {
                "base_sys_tokens": BASE_SYS_TOKENS,
                "empirical_user_ctx_tokens": EMPIRICAL_BASE_USER_CTX_TOKENS,
                "output_tokens_per_call": EMPIRICAL_OUTPUT_TOK_PER_CALL,
                "doc_embed_tokens": round(EMPIRICAL_DOC_EMB_TOK, 2),
                "query_embed_tokens": round(EMPIRICAL_QUERY_EMB_TOK, 2),
                "parallelism": PARALLELISM,
                "cache_ttl_prefix_writes_if_over_30m": 2,
            },
        },
        "1_approach_A_30": s_a,
        "2_approach_B_30": s_b,
        "3_approach_C_30": s_c,
        "4_all_three_30": s_d,
        "5_regression_12_winner": s_e,
        "6_sealed_12_winner": s_sealed,
        "7_optional_cross_lingual_20_probes": s_xling,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--estimate-all", action="store_true")
    parser.add_argument("--offline-mock", action="store_true", help="Run full workflow offline using mock transports (no network).")
    parser.add_argument("--dataset", choices=["holdout30-v1", "holdout30-v2", "regression12", "sealed12"], default="holdout30-v2")
    parser.add_argument("--approaches", nargs="+", choices=["A", "B", "C"], default=["A", "B", "C"])
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--cap-inr", type=float, default=0.0)
    parser.add_argument("--approve-paid", action="store_true", help="Explicit approval required for live paid calls.")
    args = parser.parse_args()

    if args.estimate_all and not args.offline_mock and not args.approve_paid:
        print(json.dumps(estimate_all_scenarios(), indent=2))
        return

    if args.approve_paid:
        if args.offline_mock or args.estimate_all:
            parser.error("Paid mode cannot be combined with offline options")
        if not math.isfinite(args.cap_inr) or args.cap_inr <= 0:
            raise SystemExit("Paid run refused: --cap-inr must be > 0.")
        or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        gem_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not or_key or not gem_key:
            raise SystemExit("Paid run refused: OPENROUTER_API_KEY and GEMINI_API_KEY must be set in env.")
        if not args.output_dir:
            parser.error("Paid mode requires a stable --output-dir for safe restart")
        out_dir = args.output_dir
        report = execute_evaluation(
            dataset_name=args.dataset,
            approaches=args.approaches,
            output_root=out_dir,
            cap_inr=args.cap_inr,
            approve_paid=True,
            offline_mock=False,
        )
        print(json.dumps(report, indent=2))
        return

    if args.offline_mock:
        out_dir = args.output_dir or Path(tempfile.mkdtemp(prefix=f"anril-phase2-mock-{args.dataset}-"))
        cap = args.cap_inr if args.cap_inr > 0 else 100.0
        report = execute_evaluation(
            dataset_name=args.dataset,
            approaches=args.approaches,
            output_root=out_dir,
            cap_inr=cap,
            offline_mock=True,
        )
        print(json.dumps(report, indent=2))
        return

    # Safe default: offline cost estimate only.
    print(json.dumps(estimate_all_scenarios(), indent=2))


if __name__ == "__main__":
    main()
