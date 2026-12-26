"""Phase 2 controlled A/B/C/D experiment runner with integer-unit persisted ledger,
exact historical judge context, real `engine._friend_guard` reuse, and strict tenant isolation.

Reuses the proven accounting approach from the historical Codex experiment (`experiment.py` /
`unfiltered.py`):
- Integer units of ten-millionths of one rupee (1 INR = 10,000,000 units). No float drift.
- Pre-call byte-based reservation persisted atomically BEFORE every provider request.
- Actual provider-reported input + output (incl. thinking & tool-use) tokens captured via
  `gemini_client.record_tokens`, reconciled into the persisted ledger after each call.
- Missing/uncertain usage stops immediately and retains the full reservation.
- Interrupted runs reload the persisted ledger so budget can never be reset.
- Every reply, rewrite (`engine._friend_guard`, `FRIEND_REDOS=2`), and judge call carries the
  explicit authorised evaluation tenant (`real.TENANT`) — never `None`.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import importlib.util
import json
import pathlib
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

import httpx

from evals.companion_memory import history as git_history
from evals.companion_memory.diagnose import compare_runs, diagnose_run
from evals.companion_memory.phase2 import reliability
from evals.companion_memory.phase2.candidate_prompt import (
    AgentProfile,
    build_candidate_messages,
    candidate_config_hash,
    candidate_messages_hash,
    kelir_proxy_profile,
    profile_from_character,
)
from evals.companion_memory.unified_report import (
    render_comparison_markdown,
    render_markdown,
    write_csv,
    write_private_appendix,
)
from evals.companion_memory.unified_schema import (
    KNOWN_AMBIGUOUS_IDS,
    SHARED_REPLY_GROUPS,
    CaseRecord,
    CostMetrics,
    DraftVsFinal,
    EvalRun,
    LeakChecks,
    StageResult,
    aggregate_prompt_fingerprint,
    empty_stages,
    hash_dataset,
)

HERE = pathlib.Path(__file__).resolve().parent
EVAL_DIR = HERE.parent
RESULTS_DIR = EVAL_DIR / "results"
DEFAULT_CODEX_DIR = pathlib.Path("/Users/prem/.codex/visualizations/2026/12/18/01a289f9-945c-7dc1-8605-67e5fd82515a")

# Exact authorised historical evaluation tenant (same as `real.TENANT` and `experiment.py`).
DEFAULT_EVAL_TENANT = "eba3ed94-277c-430f-a992-19bbe855e2f4"

REPLY_MODEL = "google/gemini-3.1-flash-lite"
JUDGE_MODEL = "google/gemini-3.8-flash"
REPLY_NATIVE = "gemini-3.1-flash-lite"
JUDGE_NATIVE = "gemini-3.8-flash"
REPLY_TEMPERATURE = 0.5
REPLY_MAX_TOKENS = 700
JUDGE_TEMPERATURE = 0.0
JUDGE_MAX_TOKENS = 800
FRIEND_REDOS = 2
MAX_REPLY_ATTEMPTS = 1 + FRIEND_REDOS
MAX_HTTP_RETRIES_PER_CALL = 1

# Integer units per token: 1 INR = 10,000,000 units (matches experiment.py exactly).
UNITS_PER_INR = 10_000_000
NATIVE_RATES_UNITS: dict[str, list[tuple[str, int, int]]] = {
    "gemini-3.1-flash-lite": [("2026-01-01", 242, 1449)],       # ₹0.0242 / 1k in, ₹0.1449 / 1k out
    # Standard text pricing checked Dec 19 2026, $0.30/$2.50 per million.
    # Same ₹96.7/USD as migration 396, rounded up for the experiment cap.
    "gemini-3.5-flash-lite": [("2026-12-19", 291, 2418)],
    "gemini-3.8-flash": [
        ("2026-01-01", 725, 3626),                               # ₹0.0725 / 1k in, ₹0.3626 / 1k out
        ("2027-01-01", 1451, 7253),                              # migration 396 rate doubling
    ],
}

NON_BILLABLE_HTTP_STATUSES = frozenset({400, 401, 403, 404, 429})

# Targeted Phase 2 scope: all 8 tune draft failures + 1 tune hurt + 9 matched tune controls.
# Exact baseline on these 18 checks: A (first draft) = 10/18, B (filtered) = 11/18.
TARGETED_TUNE_IDS: tuple[str, ...] = (
    "anbu-deepa-01",
    "anbu-manjari-03",
    "anbu-manjari-06",
    "anbu-manjari-08",
    "anbu-manjari-09",
    "anbu-meena-01",
    "anbu-person-06",
    "anbu-selvi-01",
    "anbu-manjari-04",
    "anbu-arun-01",
    "anbu-hemala-02",
    "anbu-kala-01",
    "anbu-kala-06",
    "anbu-manjari-01",
    "anbu-manjari-11",
    "anbu-person-02",
    "anbu-person-04",
    "anbu-person-07",
)


class BudgetExceededError(RuntimeError):
    """Raised BEFORE any paid call that could exceed the approved INR spending cap."""


class UsageMissingError(RuntimeError):
    """Raised when provider-reported token usage is missing or mismatched; full reservation is kept."""


class TenantIsolationError(RuntimeError):
    """Raised when a provider call uses a missing or unexpected tenant_id."""


class UnresolvedChargeError(RuntimeError):
    """Raised when the persisted ledger has unresolved charge(s); never auto-retried."""


def _distinct_situations(selected_ids: list[str]) -> int:
    return len({SHARED_REPLY_GROUPS.get(cid, cid) for cid in selected_ids})


def _native_model(model: str) -> str:
    return (model or "").split("/", 1)[-1]


def rate_units_for(model: str, on: date | str | None = None) -> tuple[int, int]:
    """Return integer `(in_units_per_tok, out_units_per_tok)` effective on `on`."""
    native = _native_model(model)
    schedule = NATIVE_RATES_UNITS.get(native)
    if not schedule:
        raise BudgetExceededError(f"Unknown INR rate for model {model!r}; refusing unpriced call.")
    on_iso = (on.isoformat() if isinstance(on, date) else str(on)[:10]) if on else date.today().isoformat()
    chosen: tuple[int, int] | None = None
    for eff_from, in_u, out_u in sorted(schedule, key=lambda r: r[0]):
        if eff_from <= on_iso:
            chosen = (in_u, out_u)
    if chosen is None:
        return (schedule[0][1], schedule[0][2])
    return chosen


def units_for_tokens(model: str, input_tokens: int, output_tokens: int, *, on: date | str | None = None) -> int:
    in_u, out_u = rate_units_for(model, on=on)
    return int(input_tokens) * in_u + int(output_tokens) * out_u


def reserve_units_for_request(
    model: str,
    messages: list[dict[str, Any]],
    max_output_tokens: int,
    *,
    on: date | str | None = None,
) -> int:
    """Defensible upper-bound reservation matching `experiment.py:77-78`."""
    size_bytes = sum(len(str(m.get("content") or "").encode("utf-8")) for m in messages)
    input_upper = size_bytes + 32 * len(messages) + 512
    output_upper = max_output_tokens + 100
    return units_for_tokens(model, input_upper, output_upper, on=on)


def request_digest(
    messages: list[dict[str, Any]],
    model: str,
    temperature: float,
    max_tokens: int,
    purpose: str,
) -> str:
    """Exact SHA-256 request fingerprint format matching `experiment.py:76` & `unfiltered.py:27`."""
    blob = json.dumps([messages, model, temperature, max_tokens, purpose], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _atomic_save_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


@dataclass
class SpendingLedger:
    """Persisted integer-unit spending ledger with private response caching (exact `experiment.py` pattern).

    - Reloads existing rows on startup so interrupted runs CANNOT reset the budget.
    - Reuses successfully completed (`ok=True, reconciled=True`) responses by request fingerprint
      so restarted experiments never duplicate paid requests.
    - Never automatically retries unresolved (`reconciled=False`) requests; stops loudly instead.
    - Reserves upper bound and persists atomically BEFORE each provider call.
    - Reconciles to exact provider-reported `(input_tokens, output_tokens)` after each call.
    - Keeps full reservation on interruption, timeout, or missing usage (never understates spend).
    - Zeroes only confirmed non-billable HTTP rejections (400/401/403/404/429).
    """

    cap_inr: float
    ledger_path: pathlib.Path | None = None
    on: date | str | None = None
    eval_tenant_id: str = DEFAULT_EVAL_TENANT
    records: list[dict[str, Any]] = field(default_factory=list)
    cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    blocked_calls: int = 0
    cache_hits: int = 0

    def __post_init__(self) -> None:
        self.cap_units = int(round(self.cap_inr * UNITS_PER_INR))
        if self.ledger_path and self.ledger_path.exists():
            self.records = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self.cache = {
            str(r["hash"]): r
            for r in self.records
            if r.get("ok") and r.get("reconciled") and isinstance(r.get("raw"), str) and r.get("hash")
        }

    def total_units(self) -> int:
        return sum(int(r["units"]) for r in self.records)

    @property
    def spent_inr(self) -> float:
        return self.total_units() / UNITS_PER_INR

    @property
    def calls_made(self) -> int:
        return len(self.records)

    def unresolved_records(self) -> list[dict[str, Any]]:
        return [r for r in self.records if not r.get("reconciled")]

    def assert_no_unresolved(self) -> None:
        unresolved = self.unresolved_records()
        if unresolved:
            summary = "; ".join(
                f"idx={r.get('idx')} id={r.get('id')} kind={r.get('kind')} "
                f"reserved=₹{int(r.get('units', 0)) / UNITS_PER_INR:.4f}"
                + (f" error={r.get('error')}" if r.get("error") else "")
                for r in unresolved
            )
            raise UnresolvedChargeError(
                f"STOPPED: {len(unresolved)} unresolved charge(s) in ledger; refusing automatic retry. "
                f"Inspect and resolve manually first: {summary}"
            )

    def lookup_cached(self, req_hash: str) -> dict[str, Any] | None:
        return self.cache.get(req_hash)

    def _persist(self) -> None:
        if self.ledger_path is not None:
            _atomic_save_json(self.ledger_path, self.records)
            try:
                self.ledger_path.chmod(0o600)
            except OSError:
                pass

    def mark_unresolved(self, row: dict[str, Any], reason: str) -> None:
        row["error"] = reason
        row["reconciled"] = False
        row["ok"] = False
        self._persist()

    def reserve(
        self,
        *,
        case_id: str,
        kind: str,
        model: str,
        tenant_id: str,
        messages: list[dict[str, Any]],
        max_tokens: int,
        temperature: float,
        purpose: str,
    ) -> dict[str, Any]:
        if self.cap_units <= 0:
            self.blocked_calls += 1
            raise BudgetExceededError("No positive spending cap approved.")
        if not tenant_id or tenant_id != self.eval_tenant_id:
            self.blocked_calls += 1
            raise TenantIsolationError(
                f"Expected authorised eval tenant {self.eval_tenant_id!r}, got {tenant_id!r}."
            )
        self.assert_no_unresolved()
        native = _native_model(model)
        reserve_u = reserve_units_for_request(model, messages, max_tokens, on=self.on)
        if self.total_units() + reserve_u > self.cap_units:
            self.blocked_calls += 1
            raise BudgetExceededError(
                f"STOPPED before exceeding cap [{purpose}:{native}]: "
                f"spent/reserved ₹{self.spent_inr:.4f} + next bound ₹{reserve_u / UNITS_PER_INR:.4f} "
                f"> approved cap ₹{self.cap_inr:.2f}."
            )
        row = {
            "idx": len(self.records) + 1,
            "id": case_id,
            "tenant_id": tenant_id,
            "model": native,
            "kind": kind,
            "purpose": purpose,
            "hash": request_digest(messages, model, temperature, max_tokens, purpose),
            "reserve_units": reserve_u,
            "units": reserve_u,
            "ok": False,
            "reconciled": False,
        }
        self.records.append(row)
        self._persist()
        return row

    def reconcile_usage(
        self,
        row: dict[str, Any],
        *,
        provider_model: str,
        input_tokens: int | None,
        output_tokens: int | None,
        raw: str,
    ) -> None:
        native = _native_model(provider_model)
        if (
            native != row["model"]
            or isinstance(input_tokens, bool)
            or not isinstance(input_tokens, int)
            or input_tokens <= 0
            or isinstance(output_tokens, bool)
            or not isinstance(output_tokens, int)
            or output_tokens < 0
        ):
            self.mark_unresolved(
                row,
                f"missing_or_mismatched_usage(expected={row['model']},got={native},in={input_tokens},out={output_tokens})",
            )
            raise UsageMissingError(
                f"Missing or mismatched provider usage for {row['id']} (expected {row['model']}, got {native}, in={input_tokens}, out={output_tokens}). Full reservation kept."
            )
        actual_u = units_for_tokens(row["model"], input_tokens, output_tokens, on=self.on)
        over_reserve = actual_u > int(row["reserve_units"])
        row.update(
            input=input_tokens,
            output=output_tokens,
            units=actual_u,
            over_reserve=over_reserve,
            reconciled=True,
            ok=bool(raw),
            raw_len=len(raw or ""),
            raw=raw if isinstance(raw, str) else "",
        )
        if row["ok"] and row.get("hash"):
            self.cache[str(row["hash"])] = row
        self._persist()
        if self.total_units() > self.cap_units:
            self.blocked_calls += 1
            raise BudgetExceededError(
                f"Actual reconciled spend ₹{self.spent_inr:.4f} exceeded cap ₹{self.cap_inr:.2f} "
                f"(over_reserve={over_reserve} on {row['id']}). Stopping immediately."
            )

    def mark_non_billable_error(self, row: dict[str, Any], status_code: int) -> None:
        row["status"] = status_code
        if status_code in NON_BILLABLE_HTTP_STATUSES:
            row["units"] = 0
            row["reconciled"] = True
        self._persist()


def _require_real_eval():
    """Load real historical eval helpers explicitly; NEVER silently substitute simplified rules."""
    from evals.companion_memory import real
    required = ("JUDGE_RULES", "JUDGE_MODEL", "TENANT", "load", "transcript", "_probe_time", "ask_of", "code_fails")
    missing = [name for name in required if not hasattr(real, name)]
    if missing:
        raise RuntimeError(f"evals.companion_memory.real is missing required attribute(s): {missing}")
    return real


def _require_json_parser():
    from app.companion.memory_forget import _json
    return _json


def build_judge_messages(real_mod: Any, story: dict[str, Any], probe: dict[str, Any], reply_text: str) -> list[dict[str, str]]:
    """Reconstruct the EXACT original judge request format (`real.py:245-250`, `unfiltered.py:21-25`)."""
    chat = real_mod.transcript(story, real_mod._probe_time(story, probe))
    user = (
        f"CHAT SO FAR:\n```\n{chat}\n```\n\nKIND: {probe['kind']}\n"
        f"CORRECT REPLY MUST: {probe['expect']}\n"
        f"PERSON'S MESSAGE: {real_mod.ask_of(story, probe)}\n"
        f"REPLY:\n```\n{reply_text}\n```\n\nJSON now."
    )
    return [
        {"role": "system", "content": real_mod.JUDGE_RULES},
        {"role": "user", "content": user},
    ]


def verify_judge_fingerprints(
    selected_ids: list[str],
    codex_dir: pathlib.Path = DEFAULT_CODEX_DIR,
) -> dict[str, Any]:
    """Verify reconstructed judge request SHA-256 digests match historical `meter.json` records."""
    real = _require_real_eval()
    stories = {s["id"]: s for s in real.load()}
    verified = json.loads((codex_dir / "verified.json").read_text(encoding="utf-8"))
    meter = json.loads((codex_dir / "meter.json").read_text(encoding="utf-8"))

    matched: list[str] = []
    mismatched: list[str] = []
    for cid in selected_ids:
        v = verified[cid]
        story = stories[v["story"]]
        probe = next(p for p in story["probes"] if p["id"] == cid)
        z = meter[v["calls_used"][-1] - 1]
        msgs = build_judge_messages(real, story, probe, v["reply"])
        got_hash = request_digest(msgs, real.JUDGE_MODEL, JUDGE_TEMPERATURE, JUDGE_MAX_TOKENS, "companion_eval")
        if z["model"] == JUDGE_NATIVE and z["hash"] == got_hash:
            matched.append(cid)
        else:
            mismatched.append(cid)
    return {
        "checked": len(selected_ids),
        "matched": len(matched),
        "mismatched": mismatched,
        "all_match": len(mismatched) == 0,
    }


def _load_original_cards(codex_dir: pathlib.Path) -> dict[str, list[tuple[list[int], str]]]:
    """Load frozen hand-selected memory card manifest from `cards.py` without mutating `sys.path`."""
    cards_path = codex_dir / "cards.py"
    if not cards_path.exists():
        raise FileNotFoundError(f"Required historical memory manifest missing: {cards_path}")
    spec = importlib.util.spec_from_file_location("_phase2_frozen_cards", cards_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load historical memory manifest: {cards_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cards_map = getattr(mod, "cards", None)
    if not isinstance(cards_map, dict):
        raise RuntimeError(f"Historical memory manifest missing dict `cards`: {cards_path}")
    return cards_map


def _expected_memory_note(
    real_mod: Any,
    story: dict[str, Any],
    probe: dict[str, Any],
    cards_map: dict[str, list[tuple[list[int], str]]],
) -> str:
    """Reconstruct exact historical memory note text (`experiment.py:34-41`)."""
    pid = probe["id"]
    if pid not in cards_map:
        raise KeyError(f"Probe {pid!r} missing from historical cards.py manifest")
    msgs = real_mod._messages(story)
    probe_at = real_mod._probe_time(story, probe)
    tz = ZoneInfo(story["timezone"])
    lines: list[str] = []
    for ids, text in cards_map[pid]:
        if not all(0 < n < probe["before"] and msgs[n - 1][1] == "user" and msgs[n - 1][0] < probe_at for n in ids):
            raise ValueError(f"Invalid card message index/order for {pid!r}: {ids}")
        day = msgs[ids[0] - 1][0].astimezone(tz).date()
        lines.append(f"- {day} · {text}")
    return "\n".join(lines)


def verify_baseline_comparability(
    verified: dict[str, Any],
    unfiltered: dict[str, Any],
    selected_ids: list[str],
    *,
    codex_dir: pathlib.Path = DEFAULT_CODEX_DIR,
) -> dict[str, Any]:
    """Strictly validate historical model settings, history, memory notes (against `cards.py`),
    first-draft text & grades (against `meter.json` & `unfiltered-usage.json`), code checks,
    judge verdicts, and exact judge request fingerprints before reusing A & B.
    """
    from app.companion import engine

    real = _require_real_eval()
    parse_json = _require_json_parser()
    meter = json.loads((codex_dir / "meter.json").read_text(encoding="utf-8"))
    unfiltered_usage_path = codex_dir / "unfiltered-usage.json"
    if not unfiltered_usage_path.exists():
        raise FileNotFoundError(f"Required historical unfiltered usage ledger missing: {unfiltered_usage_path}")
    unfiltered_usage = json.loads(unfiltered_usage_path.read_text(encoding="utf-8"))
    cards_map = _load_original_cards(codex_dir)
    stories = {s["id"]: s for s in real.load()}

    # Historical unfiltered-usage.json was recorded on 2026-12-18 (pre-2027-01-01 rate doubling).
    historical_pricing_date = "2026-12-18"

    issues: list[str] = []
    a_pass = 0
    b_pass = 0
    fp_matched = 0

    for cid in selected_ids:
        if cid not in verified or cid not in unfiltered:
            issues.append(f"{cid}: missing from verified/unfiltered")
            continue
        v = verified[cid]
        u = unfiltered[cid]
        story = stories.get(v.get("story"))
        if not story:
            issues.append(f"{cid}: story {v.get('story')!r} missing")
            continue
        ch = story.get("character") or {}
        if ch.get("model") != REPLY_MODEL:
            issues.append(f"{cid}: story model={ch.get('model')!r} != {REPLY_MODEL!r}")
        if int(ch.get("history_messages") or 0) != 50:
            issues.append(f"{cid}: history_messages={ch.get('history_messages')} != 50")
        if not str(v.get("memory") or "").strip():
            issues.append(f"{cid}: empty memory note")
        if not v.get("judged"):
            issues.append(f"{cid}: baseline not judged")

        probe = next((p for p in story["probes"] if p["id"] == cid), None)
        if not probe:
            issues.append(f"{cid}: probe missing from story")
            continue

        # Validate historical memory note against frozen cards.py manifest (not merely non-empty!)
        try:
            expected_mem = _expected_memory_note(real, story, probe, cards_map)
        except Exception as exc:
            issues.append(f"{cid}: cards.py memory check failed ({exc})")
        else:
            if str(v.get("memory") or "") != expected_mem:
                issues.append(f"{cid}: memory note mismatch vs frozen cards.py manifest")

        # Verify historical reply call used REPLY_NATIVE and draft matches meter.json raw output
        first_call = meter[v["calls_used"][0] - 1]
        last_call = meter[v["calls_used"][-1] - 1]
        if first_call.get("model") != REPLY_NATIVE:
            issues.append(f"{cid}: reply model={first_call.get('model')!r} != {REPLY_NATIVE!r}")
        if not v.get("drafts") or v["drafts"][0] != first_call.get("raw"):
            issues.append(f"{cid}: first draft text mismatch vs meter.json")
        if last_call.get("model") != JUDGE_NATIVE:
            issues.append(f"{cid}: judge model={last_call.get('model')!r} != {JUDGE_NATIVE!r}")
        j_msgs = build_judge_messages(real, story, probe, v["reply"])
        j_hash = request_digest(j_msgs, real.JUDGE_MODEL, JUDGE_TEMPERATURE, JUDGE_MAX_TOKENS, "companion_eval")
        if last_call.get("hash") == j_hash:
            fp_matched += 1
        else:
            issues.append(f"{cid}: judge request fingerprint mismatch")

        # Verify filtered baseline (B) code_fails, parsed judge JSON, and boolean pass match exactly
        expected_cf = real.code_fails(probe, v["reply"])
        if v.get("code_fails") != expected_cf:
            issues.append(f"{cid}: code_fails mismatch")
        parsed_j = parse_json(last_call.get("raw", "")) or {}
        if v.get("judge") != parsed_j:
            issues.append(f"{cid}: judge JSON mismatch")
        expected_b_pass = parsed_j.get("pass") is True and not expected_cf
        if v.get("pass") != expected_b_pass:
            issues.append(f"{cid}: pass flag mismatch")

        # Verify unfiltered baseline (A) text, judge evidence, flags, and grade against meter.json + unfiltered-usage.json
        expected_first_vis = engine._visible(first_call.get("raw") or "")
        if u.get("first") != expected_first_vis:
            issues.append(f"{cid}: unfiltered first-draft text mismatch vs meter.json")
        if u.get("delivered") != v.get("reply"):
            issues.append(f"{cid}: unfiltered delivered text mismatch vs verified.json")
        expected_changed = expected_first_vis != v.get("reply")
        if u.get("changed") != expected_changed:
            issues.append(f"{cid}: unfiltered changed flag mismatch")

        if expected_changed:
            uu_row = unfiltered_usage.get(cid)
            if not uu_row or not uu_row.get("complete"):
                issues.append(f"{cid}: missing or incomplete unfiltered-usage.json record")
                expected_u_judge: dict[str, Any] = {}
            else:
                u_msgs = build_judge_messages(real, story, probe, expected_first_vis)
                u_hash = request_digest(u_msgs, real.JUDGE_MODEL, JUDGE_TEMPERATURE, JUDGE_MAX_TOKENS, "companion_eval")
                if uu_row.get("hash") != u_hash:
                    issues.append(f"{cid}: unfiltered judge request fingerprint mismatch")
                expected_u_units = units_for_tokens(
                    JUDGE_MODEL, int(uu_row["input"]), int(uu_row["output"]), on=historical_pricing_date
                )
                if int(uu_row.get("units", -1)) != expected_u_units:
                    issues.append(f"{cid}: unfiltered-usage.json units mismatch")
                expected_u_judge = parse_json(uu_row.get("raw", "")) or {}
        else:
            expected_u_judge = parsed_j

        if u.get("judge") != expected_u_judge:
            issues.append(f"{cid}: unfiltered judge JSON mismatch")
        expected_u_flags = real.code_fails(probe, expected_first_vis)
        if u.get("flags") != expected_u_flags:
            issues.append(f"{cid}: unfiltered code_fails mismatch")
        expected_a_pass = isinstance(expected_u_judge.get("pass"), bool) and (expected_u_judge["pass"] is True and not expected_u_flags)
        if u.get("unfiltered") != expected_a_pass:
            issues.append(f"{cid}: unfiltered pass grade mismatch")
        if u.get("filtered") != expected_b_pass:
            issues.append(f"{cid}: unfiltered filtered flag mismatch")
        if u.get("difference") != int(expected_a_pass) - int(expected_b_pass):
            issues.append(f"{cid}: unfiltered difference mismatch")

        if u.get("unfiltered") is True:
            a_pass += 1
        if v.get("pass") is True:
            b_pass += 1

    return {
        "comparable": len(issues) == 0,
        "issues": issues,
        "selected_checks": len(selected_ids),
        "judge_fingerprints_matched": fp_matched,
        "baseline_A_first_draft_pass": a_pass,
        "baseline_B_filtered_pass": b_pass,
        "eval_tenant_id": real.TENANT,
        "reply_model": REPLY_MODEL,
        "judge_model": JUDGE_MODEL,
        "reply_temperature": REPLY_TEMPERATURE,
        "reply_max_tokens": REPLY_MAX_TOKENS,
        "judge_temperature": JUDGE_TEMPERATURE,
        "judge_max_tokens": JUDGE_MAX_TOKENS,
        "fallback_enabled": False,
    }


def _history_for_case(real_mod: Any, story: dict[str, Any], probe: dict[str, Any], limit: int = 50) -> list[dict[str, str]]:
    probe_at = real_mod._probe_time(story, probe)
    msgs = [
        {"role": role, "content": text}
        for ts, role, text in real_mod._messages(story)
        if ts < probe_at
    ]
    return msgs[-limit:]


@contextlib.asynccontextmanager
async def _metered_call_scope(
    ledger: SpendingLedger,
    *,
    raw_llm: Callable[..., Awaitable[str]],
    eval_tenant_id: str,
    case_id: str,
    kind: str,
    model: str,
    purpose: str,
    temperature: float,
    max_tokens: int,
    messages: list[dict[str, Any]],
):
    """Reuse cached completed response if present; otherwise reserve budget before execution,
    capture actual `gemini_client.record_tokens`, reconcile atomically, and keep full
    reservation unresolved on timeouts, transport errors, or missing usage.
    """
    from app.services import gemini_client as gc

    if not eval_tenant_id or eval_tenant_id != ledger.eval_tenant_id:
        ledger.blocked_calls += 1
        raise TenantIsolationError(
            f"Expected authorised eval tenant {ledger.eval_tenant_id!r}, got {eval_tenant_id!r}."
        )
    ledger.assert_no_unresolved()

    req_hash = request_digest(messages, model, temperature, max_tokens, purpose)
    cached = ledger.lookup_cached(req_hash)
    if cached is not None:
        ledger.cache_hits += 1

        async def _return_cached() -> str:
            return str(cached["raw"])

        yield _return_cached, cached
        return

    row = ledger.reserve(
        case_id=case_id,
        kind=kind,
        model=model,
        tenant_id=eval_tenant_id,
        messages=messages,
        max_tokens=max_tokens,
        temperature=temperature,
        purpose=purpose,
    )
    captured: dict[str, Any] = {}
    orig_record_tokens = gc.record_tokens

    def _capture(tenant, pur, provider, mdl, in_tok, out_tok):
        if tenant != eval_tenant_id:
            raise TenantIsolationError(f"record_tokens got wrong tenant {tenant!r} (expected {eval_tenant_id!r})")
        captured["model"] = mdl
        captured["input"] = in_tok
        captured["output"] = out_tok

    gc.record_tokens = _capture
    try:
        async def _execute() -> str:
            try:
                raw = await raw_llm(
                    messages,
                    max_tokens=max_tokens,
                    tenant_id=eval_tenant_id,
                    purpose=purpose,
                    temperature=temperature,
                    model=model,
                    fallback=False,
                )
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in NON_BILLABLE_HTTP_STATUSES:
                    ledger.mark_non_billable_error(row, exc.response.status_code)
                else:
                    row["status"] = exc.response.status_code
                    ledger.mark_unresolved(row, f"HTTPStatusError({exc.response.status_code})")
                raise
            except (httpx.TimeoutException, httpx.TransportError, TimeoutError, asyncio.TimeoutError) as exc:
                ledger.mark_unresolved(row, f"{type(exc).__name__}: {exc}")
                raise
            except Exception as exc:
                ledger.mark_unresolved(row, f"{type(exc).__name__}: {exc}")
                raise
            # Require actual provider-reported usage (no character/3 estimation!).
            if "input" not in captured:
                ledger.mark_unresolved(row, "missing_token_usage_callback")
                raise UsageMissingError(f"Provider did not report token usage for {case_id} ({kind})")
            ledger.reconcile_usage(
                row,
                provider_model=str(captured["model"]),
                input_tokens=captured["input"],
                output_tokens=captured["output"],
                raw=raw,
            )
            return raw

        yield _execute, row
    finally:
        gc.record_tokens = orig_record_tokens


def _extract_drop_names(person: str | dict[str, Any] | None) -> tuple[str, ...]:
    if isinstance(person, str):
        return (person,) if person.strip() else ()
    if isinstance(person, dict):
        return tuple(n for n in (person.get("profile_name"), person.get("display_name")) if n)
    return ()


def _history_with_ts_for_case(real_mod: Any, story: dict[str, Any], probe: dict[str, Any], limit: int = 50) -> list[dict[str, str]]:
    probe_at = real_mod._probe_time(story, probe)
    msgs = [
        {"role": role, "content": text, "created_at": ts.isoformat()}
        for ts, role, text in real_mod._messages(story)
        if ts < probe_at
    ]
    return msgs[-limit:]


async def run_existing_engine_filters(
    *,
    prompt_msgs: list[dict[str, Any]],
    first_draft: str,
    character: dict[str, Any],
    ask: str,
    memory_note: str,
    eval_tenant_id: str,
    case_id: str,
    ledger: SpendingLedger,
    raw_llm: Callable[..., Awaitable[str]],
    history_with_ts: list[dict[str, Any]] | None = None,
    timezone_name: str | None = None,
    probe_at: datetime | None = None,
    person: str | dict[str, Any] | None = None,
    mood: str = "calm",
) -> tuple[str, list[str], int, list[str]]:
    """Reuse the EXACT production `engine._friend_guard()`, `engine._read_reply()`,
    `name_once.drop_name()` / `drop_greeting()`, `engine._no_chart_talk()`, and `engine._friend_finish()`
    with isolated ContextVars (fixing `_SAID_TEXT` as `str`, NEVER a `list`!) and guarded LLM injection.
    """
    from app.companion import engine, name_once
    from app.services import ai_reply

    earlier = tuple(m["content"] for m in prompt_msgs if m.get("role") == "assistant" and m.get("content"))
    said_list = [m["content"] for m in prompt_msgs if m.get("role") == "user" and isinstance(m.get("content"), str)]
    prev_user = said_list[-2] if len(said_list) > 1 else None
    said_str = "\n".join(said_list)
    known_str = "\n".join(said_list + ([memory_note] if memory_note else []))

    redo_drafts: list[str] = []
    rules_triggered: list[str] = []
    redos_made = 0
    fatal_errors: list[BaseException] = []

    orig_llm = ai_reply._llm_chat
    orig_max_backups = engine.MAX_BACKUPS

    async def _guarded_redo_llm(messages, max_tokens=700, tenant_id=None, *, purpose="companion_reply",
                                temperature=0.5, model=None, fallback=None):
        nonlocal redos_made
        try:
            async with _metered_call_scope(
                ledger,
                raw_llm=raw_llm,
                eval_tenant_id=eval_tenant_id,
                case_id=case_id,
                kind="reply_redo",
                model=model or REPLY_MODEL,
                purpose=purpose,
                temperature=temperature,
                max_tokens=max_tokens,
                messages=messages,
            ) as (exec_call, _row):
                redos_made += 1
                rules_triggered.append("friend_guard_redo")
                out = await exec_call()
                redo_drafts.append(out)
                return out
        except Exception as exc:
            # engine._friend_guard catches `Exception` and returns `best`; capture timeouts,
            # transport errors, unresolved charges, budget/usage/tenant errors so we NEVER swallow them!
            is_non_billable = (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code in NON_BILLABLE_HTTP_STATUSES
            )
            if not is_non_billable:
                fatal_errors.append(exc)
            raise

    tokens = []
    for name, val in (
        ("_PREVIOUS_MESSAGE", prev_user),
        ("_EARLIER_REPLIES", earlier),
        ("_KNOWN_TEXT", known_str),
        ("_SAID_TEXT", said_str),   # MUST be str (fixes drop_unsaid_dates TypeError!)
        ("_TEMPERATURE", REPLY_TEMPERATURE),
    ):
        var = getattr(engine, name, None)
        if var is not None:
            tokens.append((var, var.set(val)))

    # Ensure engine._friend_guard sees the memory text via `_KNOWN_TEXT` too.
    ai_reply._llm_chat = _guarded_redo_llm
    engine.MAX_BACKUPS = 0
    try:
        # `engine._friend_guard` uses the complete ORIGINAL prompt_msgs + assistant best + friend_guard.redo_note!
        guarded_raw = await engine._friend_guard(
            character, eval_tenant_id, prompt_msgs, first_draft, REPLY_MODEL, None
        )
        if fatal_errors:
            raise fatal_errors[0]
        # Re-bind `_KNOWN_TEXT` and `_SAID_TEXT` explicitly (candidate prompt uses `[MEMORY]`, not `[ABOUT THIS USER]`).
        engine._KNOWN_TEXT.set(known_str)
        engine._SAID_TEXT.set(said_str)
        # Match production `engine._finish()` (lines 1650-1670): `_read_reply` -> `name_once` -> `_no_chart_talk` -> `_friend_finish`.
        read_text, _, _, _ = engine._read_reply(guarded_raw, mood, None, character, None, False)
        post_text = read_text
        if history_with_ts and timezone_name and probe_at is not None:
            tz = ZoneInfo(timezone_name)
            local_today = probe_at.astimezone(tz).date()
            if name_once.answered_today(history_with_ts, tz, local_today):
                drop_names = _extract_drop_names(person)
                named_text = name_once.drop_name(post_text, drop_names)
                if named_text != post_text:
                    rules_triggered.append("drop_name")
                post_text = named_text
                if not name_once.is_greeting(ask):
                    greet_text = name_once.drop_greeting(post_text)
                    if greet_text != post_text:
                        rules_triggered.append("drop_greeting")
                    post_text = greet_text
        post_text = engine._no_chart_talk(post_text, character, None, ask, False)
        final_text = engine._friend_finish(post_text, character, ask)
    finally:
        ai_reply._llm_chat = orig_llm
        engine.MAX_BACKUPS = orig_max_backups
        for var, tok in reversed(tokens):
            var.reset(tok)

    if final_text != engine._visible(first_draft):
        if engine._visible(first_draft).rstrip().endswith("?") and not final_text.rstrip().endswith("?"):
            rules_triggered.append("trim_question")
        elif final_text != post_text:
            rules_triggered.append("friend_finish_edit")
    return final_text, rules_triggered, redos_made, redo_drafts


def _build_baseline_run(
    run_id: str,
    selected_ids: list[str],
    verified: dict[str, Any],
    unfiltered: dict[str, Any],
    *,
    filtered: bool,
) -> EvalRun:
    cases: list[CaseRecord] = []
    for cid in selected_ids:
        v = verified[cid]
        u = unfiltered[cid]
        ok = bool(v["pass"]) if filtered else bool(u["unfiltered"])
        stages = empty_stages(status="bypassed", evidence="hand-selected baseline notes")
        stages["prompt"] = StageResult(status="pass" if v.get("present") else "fail")
        stages["first_draft"] = StageResult(status="pass" if u["unfiltered"] else "fail")
        stages["delivery"] = (
            StageResult(status="pass" if ok else "fail")
            if filtered else StageResult(status="bypassed", evidence="unfiltered first draft")
        )
        cases.append(CaseRecord(
            case_id=cid,
            story=str(v.get("story") or ""),
            business="Anril AI Tech",
            agent="Anbu",
            use_case="ai_companion",
            dataset_source="historical_playground",
            target_client="kelir",
            dataset="anbu_real",
            split=str(v.get("split") or "tune"),
            language="ta-en",
            category=str(v.get("kind") or ""),
            ambiguity="ambiguous" if cid in KNOWN_AMBIGUOUS_IDS else "definite",
            reply_group=SHARED_REPLY_GROUPS.get(cid),
            stages=stages,
            final_pass=ok,
            judge_source="codex_historical",
            draft_vs_final=DraftVsFinal(
                text_changed=bool(u.get("changed")),
                first_draft_pass=bool(u["unfiltered"]),
                final_pass=ok,
            ),
        ))
    return diagnose_run(EvalRun(
        run_id=run_id,
        created_at="2026-12-18T00:00:00Z",
        commit="historical",
        engine="manual_notes" if filtered else "manual_notes_unfiltered",
        reply_model=REPLY_MODEL,
        judge_model=JUDGE_MODEL,
        mode="import_codex",
        dataset="anbu_real",
        selected_cases=list(selected_ids),
        cases=cases,
    ))


async def run_phase2_experiment(
    *,
    scope: str = "targeted",
    refined: bool = False,
    cap_inr: float,
    llm_chat: Callable[..., Awaitable[str]],
    codex_dir: pathlib.Path = DEFAULT_CODEX_DIR,
    out_dir: pathlib.Path = RESULTS_DIR,
    ledger_path: pathlib.Path | None = None,
    on: date | str | None = None,
    run_filters: bool = True,
    write_artifacts: bool = True,
    reliability_inputs: dict[str, tuple[list[dict], str]] | None = None,
) -> dict[str, Any]:
    """Execute controlled C+D with real token-unit ledger, exact judge context,
    exact `engine._friend_guard` reuse, and explicit `real.TENANT` isolation.
    """
    real = _require_real_eval()
    parse_json = _require_json_parser()
    from app.companion import engine

    eval_tenant_id = real.TENANT
    verified = json.loads((codex_dir / "verified.json").read_text(encoding="utf-8"))
    unfiltered = json.loads((codex_dir / "unfiltered-results.json").read_text(encoding="utf-8"))
    selected_ids = list(TARGETED_TUNE_IDS) if scope == "targeted" else sorted(verified)
    if reliability_inputs is not None and (run_filters or set(reliability_inputs) != set(selected_ids)):
        raise ValueError("Reliability trials require one timeline and language per case, with filters off")
    story_index = {s["id"]: s for s in real.load()}

    baseline_check = verify_baseline_comparability(verified, unfiltered, selected_ids, codex_dir=codex_dir)
    if not baseline_check["comparable"]:
        raise RuntimeError(f"Baseline comparability failed: {baseline_check['issues']}")

    ledger = SpendingLedger(
        cap_inr=cap_inr,
        ledger_path=ledger_path,
        on=on,
        eval_tenant_id=eval_tenant_id,
    )

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    run_uid = uuid.uuid4().hex[:8]
    prefix = f"phase2-{scope}" + ("-v3" if refined else "")
    if reliability_inputs is not None:
        prefix += "-reliability"
    run_c_id = f"{prefix}-C-{now_dt.strftime('%Y%m%dT%H%M%SZ')}-{run_uid}"
    run_d_id = f"{prefix}-D-{now_dt.strftime('%Y%m%dT%H%M%SZ')}-{run_uid}"

    situation_cache: dict[str, dict[str, Any]] = {}
    cases_c: list[CaseRecord] = []
    cases_d: list[CaseRecord] = []
    profile_hashes: set[str] = set()
    budget_stopped = False
    stop_reason = ""
    calls_before = ledger.calls_made
    hits_before = ledger.cache_hits

    try:
        ledger.assert_no_unresolved()
    except UnresolvedChargeError as exc:
        budget_stopped = True
        stop_reason = str(exc)

    for cid in ([] if budget_stopped else selected_ids):
        v = verified[cid]
        story = story_index[v["story"]]
        probe = next(p for p in story["probes"] if p["id"] == cid)
        character = dict(story["character"])
        character.setdefault("tenant_id", eval_tenant_id)
        character.setdefault("id", f"eval-{story['id']}")
        profile: AgentProfile = profile_from_character(character)
        profile_hashes.add(candidate_config_hash(profile, refined=refined))

        hist_limit = int(character.get("history_messages") or 50)
        history_msgs = _history_for_case(real, story, probe, limit=hist_limit)
        history_with_ts = _history_with_ts_for_case(real, story, probe, limit=hist_limit)
        probe_at = real._probe_time(story, probe)
        ask = real.ask_of(story, probe)
        memory_note = str(v["memory"])
        prompt_msgs = build_candidate_messages(
            profile,
            refined=refined,
            memory=memory_note,
            history=history_msgs,
            user_message=ask,
        )
        plan = None
        language = "ta-en"
        if reliability_inputs is not None:
            timeline, language = reliability_inputs[cid]
            today = probe_at.astimezone(ZoneInfo(story["timezone"])).date()
            plan = reliability.prepare(ask, timeline, today)
            prompt_msgs = reliability.reply_messages(prompt_msgs, plan)
        p_hash = candidate_messages_hash(prompt_msgs)
        sit_key = SHARED_REPLY_GROUPS.get(cid, cid)
        if plan is not None:
            sit_key = p_hash

        try:
            if sit_key not in situation_cache:
                t_rep = time.perf_counter()
                async with _metered_call_scope(
                    ledger,
                    raw_llm=llm_chat,
                    eval_tenant_id=eval_tenant_id,
                    case_id=cid,
                    kind="reply",
                    model=REPLY_MODEL,
                    purpose="companion_reply",
                    temperature=REPLY_TEMPERATURE,
                    max_tokens=REPLY_MAX_TOKENS,
                    messages=prompt_msgs,
                ) as (exec_reply, _row):
                    draft_raw = await exec_reply()
                reply_ms = (time.perf_counter() - t_rep) * 1000.0
                draft_visible = engine._visible(draft_raw)

                if run_filters:
                    final_visible, rules, redos, redo_drafts = await run_existing_engine_filters(
                        prompt_msgs=prompt_msgs,
                        first_draft=draft_raw,
                        character=character,
                        ask=ask,
                        memory_note=memory_note,
                        eval_tenant_id=eval_tenant_id,
                        case_id=cid,
                        ledger=ledger,
                        raw_llm=llm_chat,
                        history_with_ts=history_with_ts,
                        timezone_name=story.get("timezone"),
                        probe_at=probe_at,
                        person=story.get("person"),
                        mood=str(character.get("default_mood") or "calm"),
                    )
                else:
                    final_visible, rules, redos, redo_drafts = draft_visible, [], 0, []

                situation_cache[sit_key] = {
                    "first_draft": draft_visible,
                    "final_reply": final_visible,
                    "rules": rules,
                    "redos": redos,
                    "redo_drafts": redo_drafts,
                    "reply_ms": round(reply_ms, 2),
                }

            sit = situation_cache[sit_key]
            draft_visible = sit["first_draft"]
            final_visible = sit["final_reply"]
            rules = list(sit["rules"])
            redos = int(sit["redos"])

            # Exact original judge context (CHAT SO FAR transcript + KIND + CORRECT REPLY MUST + PERSON'S MESSAGE + REPLY)
            j_msgs_c = build_judge_messages(real, story, probe, draft_visible)
            if plan is not None:
                rules = reliability.violations(plan, draft_visible, language)
                j_msgs_c = reliability.judge_messages(j_msgs_c)
            async with _metered_call_scope(
                ledger,
                raw_llm=llm_chat,
                eval_tenant_id=eval_tenant_id,
                case_id=cid,
                kind="judge_C",
                model=real.JUDGE_MODEL,
                purpose="companion_eval",
                temperature=JUDGE_TEMPERATURE,
                max_tokens=JUDGE_MAX_TOKENS,
                messages=j_msgs_c,
            ) as (exec_jc, _row):
                j_raw_c = await exec_jc()
            jv_c = parse_json(j_raw_c) or {}
            cf_c = real.code_fails(probe, draft_visible)
            c_judged = isinstance(jv_c.get("pass"), bool)
            c_ok = (jv_c.get("pass") is True and not cf_c) if c_judged else None
            if plan is not None:
                c_judged = c_judged and all(isinstance(jv_c.get(k), bool) for k in ("contradiction", "invented"))
                c_ok = (not cf_c and reliability.allow(plan, draft_visible, language, jv_c)) if c_judged else None
                cf_c = [*cf_c, *rules]

            if final_visible == draft_visible:
                jv_d, cf_d, d_judged, d_ok, j_src_d = jv_c, cf_c, c_judged, c_ok, "reused_from_C"
                if plan is not None and rules:
                    final_visible = ""
                    d_ok = False
            else:
                j_msgs_d = build_judge_messages(real, story, probe, final_visible)
                async with _metered_call_scope(
                    ledger,
                    raw_llm=llm_chat,
                    eval_tenant_id=eval_tenant_id,
                    case_id=cid,
                    kind="judge_D",
                    model=real.JUDGE_MODEL,
                    purpose="companion_eval",
                    temperature=JUDGE_TEMPERATURE,
                    max_tokens=JUDGE_MAX_TOKENS,
                    messages=j_msgs_d,
                ) as (exec_jd, _row):
                    j_raw_d = await exec_jd()
                jv_d = parse_json(j_raw_d) or {}
                cf_d = real.code_fails(probe, final_visible)
                d_judged = isinstance(jv_d.get("pass"), bool)
                d_ok = (jv_d.get("pass") is True and not cf_d) if d_judged else None
                j_src_d = "fresh_judge_D"
        except (
            BudgetExceededError,
            UsageMissingError,
            TenantIsolationError,
            UnresolvedChargeError,
            httpx.TimeoutException,
            httpx.TransportError,
            TimeoutError,
            asyncio.TimeoutError,
        ) as exc:
            budget_stopped = True
            stop_reason = f"{type(exc).__name__}: {exc}"
            break

        base_stages = empty_stages(status="bypassed", evidence="hand-selected baseline notes")
        base_stages["prompt"] = StageResult(status="pass", evidence="candidate prompt assembled with memory note")
        base_stages["first_draft"] = StageResult(status="pass" if c_ok is True else ("fail" if c_ok is False else "unknown"))
        stages_c = {**base_stages, "delivery": StageResult(status="bypassed", evidence="unfiltered first draft (C)")}
        stages_d = {
            **base_stages,
            "delivery": StageResult(status="pass" if d_ok is True else ("fail" if d_ok is False else "unknown")),
        }
        common = dict(
            case_id=cid,
            story=story["id"],
            business="Anril AI Tech",
            agent="Anbu",
            use_case="ai_companion",
            dataset_source="historical_playground",
            target_client="kelir",
            dataset="anbu_real",
            split=str(v.get("split") or "tune"),
            language=language,
            category=str(v.get("kind") or ""),
            ambiguity="ambiguous" if cid in KNOWN_AMBIGUOUS_IDS else "definite",
            reply_group=SHARED_REPLY_GROUPS.get(cid),
            leak_checks=LeakChecks(details={"scope": "candidate_eval"}),
            prompt_hash=p_hash,
            private={"ask": ask, "expect": probe["expect"], "memory_note": memory_note, "first_draft": draft_visible, "final_reply": final_visible},
        )
        cases_c.append(CaseRecord(
            **common,
            stages=stages_c,
            final_pass=c_ok,
            ungraded=not c_judged,
            code_fails=cf_c,
            invented=jv_c.get("invented"),
            judge_reason=str(jv_c.get("reason") or ""),
            judge_source="fresh_judge_C",
            cost=CostMetrics(retries=redos, latency_ms=sit["reply_ms"]),
            draft_vs_final=DraftVsFinal(text_changed=False, triggered_rules=[], first_draft_pass=c_ok, final_pass=c_ok),
        ))
        cases_d.append(CaseRecord(
            **common,
            stages=stages_d,
            final_pass=d_ok,
            ungraded=not d_judged,
            code_fails=cf_d,
            invented=jv_d.get("invented"),
            judge_reason=str(jv_d.get("reason") or ""),
            judge_source=j_src_d,
            cost=CostMetrics(retries=redos, latency_ms=sit["reply_ms"]),
            draft_vs_final=DraftVsFinal(
                text_changed=(final_visible != draft_visible),
                triggered_rules=rules,
                first_draft_pass=c_ok,
                final_pass=d_ok,
            ),
        ))

    cfg_hash_final = sorted(profile_hashes)[0] if len(profile_hashes) == 1 else hash_dataset(sorted(profile_hashes))
    commit = git_history.commit()
    ds_ver = hash_dataset(selected_ids)
    run_c = diagnose_run(EvalRun(
        run_id=run_c_id, created_at=now_iso, commit=commit, engine="candidate_prompt_unfiltered",
        reply_model=REPLY_MODEL, judge_model=real.JUDGE_MODEL, mode="offline", dataset="anbu_real",
        dataset_version=ds_ver, prompt_config_hash=cfg_hash_final,
        prompt_version=aggregate_prompt_fingerprint(cfg_hash_final, cases_c),
        selected_cases=[c.case_id for c in cases_c], cases=cases_c,
        extra={"total_cost_inr": ledger.spent_inr, "total_calls": ledger.calls_made, "budget_stopped": budget_stopped, "eval_tenant_id": eval_tenant_id},
    ))
    run_d = diagnose_run(EvalRun(
        run_id=run_d_id, created_at=now_iso, commit=commit, engine="candidate_prompt_filtered",
        reply_model=REPLY_MODEL, judge_model=real.JUDGE_MODEL, mode="offline", dataset="anbu_real",
        dataset_version=ds_ver, prompt_config_hash=cfg_hash_final,
        prompt_version=aggregate_prompt_fingerprint(cfg_hash_final, cases_d),
        selected_cases=[c.case_id for c in cases_d], cases=cases_d,
        extra={"total_cost_inr": ledger.spent_inr, "total_calls": ledger.calls_made, "budget_stopped": budget_stopped, "eval_tenant_id": eval_tenant_id},
    ))

    base_a = _build_baseline_run("baseline-A-targeted", selected_ids, verified, unfiltered, filtered=False)
    base_b = _build_baseline_run("baseline-B-targeted", selected_ids, verified, unfiltered, filtered=True)
    cmp_a_c = compare_runs(base_a, run_c)
    cmp_b_d = compare_runs(base_b, run_d)
    cmp_c_d = compare_runs(run_c, run_d)

    artifacts: dict[str, str] = {}
    if write_artifacts:
        runs_dir = out_dir / "runs"
        priv_dir = out_dir / "private" / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        priv_dir.mkdir(parents=True, exist_ok=True)
        (runs_dir / f"{run_c_id}.md").write_text(render_markdown(run_c, comparison=cmp_a_c), encoding="utf-8")
        write_csv(run_c, runs_dir / f"{run_c_id}.csv")
        (runs_dir / f"{run_d_id}.md").write_text(render_markdown(run_d, comparison=cmp_b_d), encoding="utf-8")
        write_csv(run_d, runs_dir / f"{run_d_id}.csv")
        cmp_md = (
            render_comparison_markdown(base_a, run_c, cmp_a_c)
            + "\n---\n\n" + render_comparison_markdown(base_b, run_d, cmp_b_d)
            + "\n---\n\n" + render_comparison_markdown(run_c, run_d, cmp_c_d)
        )
        cmp_path = runs_dir / f"{prefix}-cmp-{run_uid}.md"
        cmp_path.write_text(cmp_md, encoding="utf-8")
        write_private_appendix(run_d, priv_dir / f"{run_d_id}.private.md")
        artifacts = {"run_c_md": str(runs_dir / f"{run_c_id}.md"), "run_d_md": str(runs_dir / f"{run_d_id}.md"), "comparison_md": str(cmp_path)}

    return {
        "run_c": run_c,
        "run_d": run_d,
        "ledger": ledger,
        "baseline_check": baseline_check,
        "cmp_A_vs_C": cmp_a_c,
        "cmp_B_vs_D": cmp_b_d,
        "cmp_C_vs_D": cmp_c_d,
        "spent_inr": round(ledger.spent_inr, 6),
        "cap_inr": cap_inr,
        "calls_made": ledger.calls_made,
        "provider_calls_this_run": ledger.calls_made - calls_before,
        "cache_hits": ledger.cache_hits - hits_before,
        "unresolved_charges": ledger.unresolved_records(),
        "blocked_calls": ledger.blocked_calls,
        "budget_stopped": budget_stopped,
        "stop_reason": stop_reason,
        "artifacts": artifacts,
    }


def estimate_phase2_experiment(
    *,
    scope: str = "targeted",
    refined: bool = False,
    codex_dir: pathlib.Path = DEFAULT_CODEX_DIR,
    on: date | str | None = None,
) -> dict[str, Any]:
    """Compute realistic estimate AND exact byte-reservation worst-case bound using REAL
    `real.transcript` judge prompts and full original candidate prompts (`engine._friend_guard` rewrites).
    """
    real = _require_real_eval()
    verified = json.loads((codex_dir / "verified.json").read_text(encoding="utf-8"))
    unfiltered = json.loads((codex_dir / "unfiltered-results.json").read_text(encoding="utf-8"))
    selected_ids = list(TARGETED_TUNE_IDS) if scope == "targeted" else sorted(verified)
    story_index = {s["id"]: s for s in real.load()}

    baseline_check = verify_baseline_comparability(verified, unfiltered, selected_ids, codex_dir=codex_dir)
    n_checks = len(selected_ids)
    n_situations = _distinct_situations(selected_ids)

    # Exact byte-based worst-case reservations (same formula as `SpendingLedger.reserve`).
    # Reply calls are billed once per distinct reply situation (`SHARED_REPLY_GROUPS`).
    reply_reserves_sum = 0
    judge_reserves_sum = 0
    est_reply_units = 0
    est_judge_units = 0
    seen_sits: set[str] = set()
    # Worst-case byte overhead added on a `friend_guard` redo (assistant draft <= ~1200 B + redo_note <= ~800 B).
    redo_extra_msgs = [
        {"role": "assistant", "content": "x" * 1200},
        {"role": "user", "content": "x" * 800},
    ]

    for cid in selected_ids:
        v = verified[cid]
        story = story_index[v["story"]]
        probe = next(p for p in story["probes"] if p["id"] == cid)
        ch = dict(story["character"])
        prof = profile_from_character(ch)
        hist = _history_for_case(real, story, probe, limit=int(ch.get("history_messages") or 50))
        ask = real.ask_of(story, probe)
        pm = build_candidate_messages(prof, memory=str(v["memory"]), history=hist, user_message=ask,
                                      refined=refined)
        jm = build_judge_messages(real, story, probe, str(v["reply"]))

        sit_key = SHARED_REPLY_GROUPS.get(cid, cid)
        if sit_key not in seen_sits:
            seen_sits.add(sit_key)
            # Worst case: 1 full-context reply + FRIEND_REDOS=2 full-context redos with draft & redo_note
            r_res = reserve_units_for_request(REPLY_MODEL, pm, REPLY_MAX_TOKENS, on=on)
            r_res_redo = reserve_units_for_request(REPLY_MODEL, pm + redo_extra_msgs, REPLY_MAX_TOKENS, on=on)
            reply_reserves_sum += r_res + r_res_redo * FRIEND_REDOS
            r_in = sum(len(m["content"].encode("utf-8")) for m in pm) / 2.8
            est_reply_units += units_for_tokens(REPLY_MODEL, int(r_in), 75, on=on)

        # Worst case: 2 full judge calls (C draft + D changed final)
        j_res = reserve_units_for_request(real.JUDGE_MODEL, jm, JUDGE_MAX_TOKENS, on=on)
        judge_reserves_sum += j_res * 2
        j_in = sum(len(m["content"].encode("utf-8")) for m in jm) / 2.8
        est_judge_units += units_for_tokens(real.JUDGE_MODEL, int(j_in), 45, on=on)

    # Add expected ~15% filter redos + ~25% changed-text judge D calls
    est_reply_units = int(est_reply_units * 1.15)
    est_judge_units = int(est_judge_units * 1.25)

    return {
        "experiment_id": f"phase2-{scope}-preview-{uuid.uuid4().hex[:8]}",
        "candidate_version": "v3" if refined else "v2",
        "scope": scope,
        "pricing_date": (on.isoformat() if isinstance(on, date) else str(on)[:10]) if on else date.today().isoformat(),
        "eval_tenant_id": real.TENANT,
        "baseline_comparability": baseline_check,
        "checks": n_checks,
        "distinct_reply_situations": n_situations,
        "friend_redos": FRIEND_REDOS,
        "max_reply_attempts_per_situation": MAX_REPLY_ATTEMPTS,
        "realistic_estimate": {
            "reply_calls_est": n_situations + round(n_situations * 0.15),
            "judge_calls_est": n_checks + round(n_checks * 0.25),
            "total_calls_est": n_situations + round(n_situations * 0.15) + n_checks + round(n_checks * 0.25),
            "estimated_inr": round((est_reply_units + est_judge_units) / UNITS_PER_INR, 2),
        },
        "strict_reservation_bound_no_http_retry": {
            "reply_calls": n_situations * MAX_REPLY_ATTEMPTS,
            "judge_calls": n_checks * 2,
            "total_calls": n_situations * MAX_REPLY_ATTEMPTS + n_checks * 2,
            "max_inr": round((reply_reserves_sum + judge_reserves_sum) / UNITS_PER_INR, 2),
        },
        "strict_reservation_bound_with_1x_http_retry": {
            "total_calls": (n_situations * MAX_REPLY_ATTEMPTS + n_checks * 2) * (1 + MAX_HTTP_RETRIES_PER_CALL),
            "max_inr": round((reply_reserves_sum + judge_reserves_sum) * (1 + MAX_HTTP_RETRIES_PER_CALL) / UNITS_PER_INR, 2),
        },
        "note": (
            "Uses exact real.transcript judge prompts, full original context rewrites (FRIEND_REDOS=2), "
            "and experiment.py byte-based integer-unit reservation formula (1 INR = 10,000,000 units). "
            "Note: gemini-3.8-flash doubles on 2027-01-01 (migration 396)."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Phase 2 controlled reply-prompt experiment runner")
    ap.add_argument("--mode", choices=("dry", "verify-fingerprints", "live"), default="dry")
    ap.add_argument("--scope", choices=("targeted", "full"), default="targeted")
    ap.add_argument("--refined", action="store_true", help="Use the v3 reply policy and separate ledger")
    ap.add_argument("--pricing-date", default=None)
    ap.add_argument("--max-inr", type=float, default=0.0)
    ap.add_argument("--approved", action="store_true")
    ap.add_argument("--ledger", type=pathlib.Path, default=None)
    ap.add_argument("--out-dir", type=pathlib.Path, default=RESULTS_DIR)
    args = ap.parse_args(argv)

    if args.mode == "verify-fingerprints":
        verified = json.loads((DEFAULT_CODEX_DIR / "verified.json").read_text(encoding="utf-8"))
        ids = [cid for cid in (TARGETED_TUNE_IDS if args.scope == "targeted" else sorted(verified)) if cid in verified]
        out = verify_judge_fingerprints(ids)
        print(json.dumps(out, indent=2))
        return 0 if out["all_match"] else 1

    if args.mode == "dry":
        print(json.dumps(estimate_phase2_experiment(scope=args.scope, on=args.pricing_date,
                                                   refined=args.refined), indent=2))
        return 0

    if args.mode == "live":
        if not args.approved or args.max_inr <= 0:
            print(
                "REFUSED: --mode live is disabled until explicitly approved with BOTH --approved and --max-inr <cap>.",
                file=sys.stderr,
            )
            return 2
        real = _require_real_eval()
        from app.services import ai_reply, gemini_client as gc, token_meter
        token_meter.mark_process_as_testing()
        eval_tenant_id = real.TENANT
        orig_send = httpx.AsyncClient.send
        orig_ai_req = ai_reply.require_tenant_setting
        orig_gc_req = gc.require_tenant_setting
        eval_key = orig_gc_req("gemini_api_key", eval_tenant_id)

        def _strict_setting(name: str, tenant_id: str | None = None):
            if name != "gemini_api_key" or tenant_id != eval_tenant_id:
                raise TenantIsolationError(
                    f"Blocked key lookup for ({name!r}, tenant={tenant_id!r}); only {eval_tenant_id!r} allowed."
                )
            return eval_key

        async def _restricted_send(client, request, *a, **kw):
            if str(request.url) != gc.GEMINI_INTERACTIONS_URL or request.method != "POST":
                raise TenantIsolationError(f"Blocked unexpected outbound request: {request.method} {request.url}")
            return await orig_send(client, request, *a, **kw)

        ai_reply.require_tenant_setting = gc.require_tenant_setting = _strict_setting
        httpx.AsyncClient.send = _restricted_send
        ledger_name = f"phase2-{args.scope}-v3-ledger.json" if args.refined else "phase2-ledger.json"
        ledger_file = args.ledger or (args.out_dir / "private" / ledger_name)
        try:
            res = asyncio.run(run_phase2_experiment(
                scope=args.scope,
                refined=args.refined,
                cap_inr=args.max_inr,
                llm_chat=ai_reply._llm_chat,
                out_dir=args.out_dir,
                ledger_path=ledger_file,
                on=args.pricing_date,
            ))
        finally:
            ai_reply.require_tenant_setting = orig_ai_req
            gc.require_tenant_setting = orig_gc_req
            httpx.AsyncClient.send = orig_send
        print(json.dumps({
            "run_c": res["run_c"].run_id,
            "run_d": res["run_d"].run_id,
            "eval_tenant_id": real.TENANT,
            "spent_inr": res["spent_inr"],
            "cap_inr": res["cap_inr"],
            "calls_made": res["calls_made"],
            "provider_calls_this_run": res["provider_calls_this_run"],
            "cache_hits": res["cache_hits"],
            "unresolved_count": len(res["unresolved_charges"]),
            "budget_stopped": res["budget_stopped"],
            "stop_reason": res["stop_reason"],
            "artifacts": res["artifacts"],
        }, indent=2))
        return 2 if res["unresolved_charges"] else 0
    return 1


if __name__ == "__main__":
    from app.services import token_meter
    token_meter.mark_process_as_testing()   # AI Spend: this run's spend is Testing, not the client's
    raise SystemExit(main())
