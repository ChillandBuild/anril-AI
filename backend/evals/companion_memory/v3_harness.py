"""Offline Evaluation Harness (Workstream F · memory_v3).

Provides repeatable, ₹0-spend, network-blocked evaluation tools:
- Hard offline network blocker (`block_network`)
- Locked unseen suite loader & SHA-256 checksum verification (`load_locked_suite`)
- Saved-output ledger replay with timeout/duplicate/shared-reply accounting (`replay_saved_ledger`)
- Full synthetic 7-stage conversation runner over any `EngineAdapter` + `WriterAdapter`
  (`run_synthetic_case`, `run_suite`)
- Independent 7-stage fault injector + passing matched control (`run_fault_injection_suite`)
- Engine × Writer comparison matrix (`build_comparison_matrix`)
- Sanitized Markdown & CSV exporters + optional local-only private evidence writer
  (`export_markdown`, `export_csv`, `write_private_evidence`)

Invariants:
- ZERO live provider calls, ZERO network access while inside `block_network()`.
- Expected answers (`expect` / `criteria` / `offline_mock`) are stripped before reaching
  any writer, engine, prompt builder, or reply callable.
- Blocked, missing, empty, or transport-failed replies can NEVER pass.
- Ungraded cases remain explicitly visible (`ungraded=True`, `final_pass=None`).
- Shared Markdown/CSV reports contain NO raw private conversations, drafts, or expected answers.
- Historical files under `results/runs/` and `phase2/` are strictly read-only.
"""
from __future__ import annotations

import asyncio
import copy
import csv
import hashlib
import inspect
import io
import json
import math
import os
import re
import socket
import time
import urllib.request
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator

from app.companion.memory_v3.contracts import (
    AmbiguityState,
    CostSource,
    EngineAdapter,
    EngineCapabilities,
    ForgetResult,
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    Provenance,
    ReplyStatus,
    RetrievalCandidate,
    RetrievalResult,
    Scope,
    ScopeError,
    Sensitivity,
    WriterAdapter,
    WriterOp,
    WriterOpType,
    WriterResult,
    WriterTask,
)
from evals.companion_memory.phase2 import delivery as phase2_delivery
from evals.companion_memory.phase2 import reliability as phase2_reliability
from evals.companion_memory.stage_trace import check_expected_in_prompt, check_future_leakage
from evals.companion_memory.unified_schema import (
    KNOWN_AMBIGUOUS_IDS,
    SHARED_REPLY_GROUPS,
    estimate_inr_strict,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EVAL_ROOT = Path(__file__).resolve().parent
DEFAULT_UNSEEN_V3_PATH = EVAL_ROOT / "fixtures" / "client_unseen_v3.json"
DEFAULT_OWNER77_LEDGER_PATH = (
    EVAL_ROOT / "results" / "private" / "phase2-38-owner77-46724b42-ledger.json"
)
RUNS_DIR = EVAL_ROOT / "results" / "runs"

SCORING_VERSION = "memory_v3_offline_1.0"
COST_UNIT_SCALE = 10_000_000.0  # owner77 ledger records spend in 1e-7 INR integer units

PIPELINE_STAGES: tuple[str, ...] = (
    "extraction",
    "save",
    "retrieval",
    "prompt",
    "reply",
    "validator",
    "delivery",
)

FAULT_STAGES: tuple[str, ...] = (
    "extraction",
    "save",
    "retrieval",
    "prompt",
    "reply",
    "validator",
    "transport",
)

FORBIDDEN_INPUT_KEYS: frozenset[str] = frozenset({
    "expect",
    "criteria",
    "expected_facts",
    "prohibited_claims",
    "required_reply_tokens",
    "forbidden_cross_scope_tokens",
    "offline_mock",
    "fixture_reply",
    "fixture_extract_ops",
})

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_LATIN_ALPHA_RE = re.compile(r"[A-Za-z]")
_PRICE_RE = re.compile(r"(?:\$|₹|usd|inr|rs\.?)\s*\d+|\d+\s*(?:usd|inr|dollars?|rupees?)", re.IGNORECASE)

_TRANSPORT_EXC_TYPES: tuple[type[BaseException], ...] = (
    TimeoutError,
    ConnectionError,
    OSError,
)


# ---------------------------------------------------------------------------
# Hard offline network blocker
# ---------------------------------------------------------------------------


@contextmanager
def block_network() -> Iterator[None]:
    """Hard network blocker raising RuntimeError on any live outbound attempt.

    Patches `socket.create_connection`, `socket.socket.connect`, `socket.socket.connect_ex`,
    `urllib.request.urlopen`, and (when installed) `httpx.Client.send` /
    `httpx.AsyncClient.send`. Unix domain sockets (AF_UNIX) remain untouched so
    local asyncio IPC never breaks.
    """
    orig_create_conn = socket.create_connection
    orig_sock_connect = socket.socket.connect
    orig_sock_connect_ex = socket.socket.connect_ex
    orig_urlopen = urllib.request.urlopen

    def _deny(target: str) -> None:
        raise RuntimeError(f"Offline eval harness blocked live network access: {target}")

    def _blocked_create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
        _deny(f"socket.create_connection({address!r})")

    def _blocked_connect(self: socket.socket, address: Any) -> Any:
        if self.family != getattr(socket, "AF_UNIX", -1):
            _deny(f"socket.connect({address!r})")
        return orig_sock_connect(self, address)

    def _blocked_connect_ex(self: socket.socket, address: Any) -> Any:
        if self.family != getattr(socket, "AF_UNIX", -1):
            _deny(f"socket.connect_ex({address!r})")
        return orig_sock_connect_ex(self, address)

    def _blocked_urlopen(url: Any, *args: Any, **kwargs: Any) -> Any:
        _deny(f"urllib.request.urlopen({url!r})")

    httpx_mod: Any = None
    orig_httpx_send: Any = None
    orig_httpx_async_send: Any = None
    try:
        import httpx  # type: ignore[import-not-found]

        httpx_mod = httpx
        orig_httpx_send = httpx.Client.send
        orig_httpx_async_send = httpx.AsyncClient.send

        def _blocked_httpx_send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            _deny(f"httpx.Client.send({getattr(request, 'url', request)!r})")

        async def _blocked_httpx_async_send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            _deny(f"httpx.AsyncClient.send({getattr(request, 'url', request)!r})")

        httpx.Client.send = _blocked_httpx_send  # type: ignore[method-assign]
        httpx.AsyncClient.send = _blocked_httpx_async_send  # type: ignore[method-assign]
    except ImportError:
        pass

    socket.create_connection = _blocked_create_connection  # type: ignore[assignment]
    socket.socket.connect = _blocked_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _blocked_connect_ex  # type: ignore[method-assign]
    urllib.request.urlopen = _blocked_urlopen  # type: ignore[assignment]
    try:
        yield
    finally:
        socket.create_connection = orig_create_conn  # type: ignore[assignment]
        socket.socket.connect = orig_sock_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = orig_sock_connect_ex  # type: ignore[method-assign]
        urllib.request.urlopen = orig_urlopen  # type: ignore[assignment]
        if httpx_mod is not None:
            httpx_mod.Client.send = orig_httpx_send  # type: ignore[method-assign]
            httpx_mod.AsyncClient.send = orig_httpx_async_send  # type: ignore[method-assign]


# ---------------------------------------------------------------------------
# Helpers & fixture integrity
# ---------------------------------------------------------------------------


def _sha256_short(text: str, length: int = 16) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:length]


def _parse_iso(ts: str | None) -> datetime:
    if not ts:
        return datetime.now(timezone.utc)
    dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def compute_cases_checksum(cases: list[dict[str, Any]]) -> str:
    """Canonical SHA-256 hex digest over the locked cases array."""
    canonical = json.dumps(cases, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_fixture_integrity(data: dict[str, Any]) -> None:
    """Verify locked unseen suite checksum, split flags, and input/expect separation."""
    if data.get("locked") is not True:
        raise ValueError("Fixture must have 'locked': true")
    if data.get("split") != "unseen_v3":
        raise ValueError(f"Expected split 'unseen_v3', got {data.get('split')!r}")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("Fixture 'cases' must be a non-empty list")
    expected = data.get("checksum_sha256")
    actual = compute_cases_checksum(cases)
    if expected != actual:
        raise ValueError(f"Fixture checksum mismatch: expected {expected!r}, got {actual!r}")
    for case in cases:
        cid = case.get("id", "<unknown>")
        inp = case.get("input")
        exp = case.get("expect")
        if not isinstance(inp, dict) or not isinstance(exp, dict):
            raise ValueError(f"Case {cid!r} must have separate dict 'input' and 'expect'")
        leaked = FORBIDDEN_INPUT_KEYS.intersection(inp.keys())
        if leaked:
            raise ValueError(f"Case {cid!r} input contains forbidden expected-answer keys: {sorted(leaked)}")
        for turn in inp.get("turns") or []:
            turn_leaked = FORBIDDEN_INPUT_KEYS.intersection(turn.keys()) if isinstance(turn, dict) else set()
            if turn_leaked:
                raise ValueError(f"Case {cid!r} turn contains forbidden keys: {sorted(turn_leaked)}")


def load_locked_suite(
    path: Path | str | None = None,
    *,
    verify_checksum: bool = True,
) -> dict[str, Any]:
    """Load and validate `fixtures/client_unseen_v3.json`."""
    target = Path(path) if path is not None else DEFAULT_UNSEEN_V3_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if verify_checksum:
        verify_fixture_integrity(data)
    return data


def strip_to_model_input(case: dict[str, Any]) -> dict[str, Any]:
    """Strip case strictly down to model-visible inputs (zero `expect`/`criteria`/`offline_mock`)."""
    inp = case.get("input") or {}
    clean_input = {
        "requested_language": str(inp.get("requested_language") or case.get("language") or "en"),
        "turns": copy.deepcopy(list(inp.get("turns") or [])),
        "ask": str(inp.get("ask") or ""),
        "context_records": copy.deepcopy(list(inp.get("context_records") or [])),
        "other_scope_records": copy.deepcopy(list(inp.get("other_scope_records") or [])),
        "delete_requests": copy.deepcopy(list(inp.get("delete_requests") or [])),
    }
    leaked = FORBIDDEN_INPUT_KEYS.intersection(clean_input.keys())
    if leaked:
        raise ValueError(f"Input sanitization failed: {sorted(leaked)}")
    return {
        "case_id": str(case["id"]),
        "target_client": str(case.get("target_client") or "generic"),
        "scope": copy.deepcopy(dict(case["scope"])),
        "probe_time": str(case.get("probe_time") or ""),
        "input": clean_input,
    }


def _scope_from_dict(raw: dict[str, Any], *, namespace: str = "eval_v3") -> Scope:
    return Scope(
        tenant_id=str(raw["tenant_id"]),
        user_id=str(raw["user_id"]),
        profile_id=str(raw["profile_id"]),
        agent_id=str(raw["agent_id"]),
        conversation_id=str(raw["conversation_id"]) if raw.get("conversation_id") else None,
        namespace=str(raw.get("namespace") or namespace),
    )


def _op_from_dict(d: dict[str, Any]) -> WriterOp:
    return WriterOp(
        op=WriterOpType(d["op"]),
        kind=MemoryKind(d["kind"]),
        value=str(d["value"]),
        source_message_id=str(d["source_message_id"]),
        original_language=str(d.get("original_language") or "en"),
        subject=d.get("subject"),
        entity_id=d.get("entity_id"),
        relationship=d.get("relationship"),
        slot=d.get("slot"),
        target_record_id=d.get("target_record_id"),
        effective_at=_parse_iso(d["effective_at"]) if d.get("effective_at") else None,
        expires_at=_parse_iso(d["expires_at"]) if d.get("expires_at") else None,
        ambiguity=AmbiguityState(d.get("ambiguity") or AmbiguityState.CONFIRMED.value),
        provenance=Provenance(d.get("provenance") or Provenance.USER_STATEMENT.value),
        sensitivity=Sensitivity(d.get("sensitivity") or Sensitivity.NORMAL.value),
        importance=float(d.get("importance", 0.5)),
        evidence_ref=d.get("evidence_ref"),
        reason=str(d.get("reason") or ""),
    )


# ---------------------------------------------------------------------------
# Saved-output ledger replay (read-only)
# ---------------------------------------------------------------------------


def _infer_run_dir(ledger_path: Path) -> Path | None:
    stem = ledger_path.stem
    if stem.endswith("-ledger"):
        candidate = RUNS_DIR / stem[: -len("-ledger")]
        if candidate.is_dir():
            return candidate
    return None


def _group_grade_summary(rows: list[dict[str, str]], *, label: str) -> dict[str, Any]:
    """Summarize grades from `results.csv` without altering original verdicts."""
    if not rows:
        return {
            "label": label,
            "cases": 0,
            "denominator": 0,
            "raw": {"passed": 0, "failed": 0, "blocked": 0, "ungraded": 0},
            "repaired": {"passed": 0, "failed": 0, "blocked": 0, "ungraded": 0},
            "blocked": {"count": 0, "case_ids": []},
            "delivered": {"passed": 0, "failed": 0, "blocked": 0, "ungraded": 0},
            "ambiguity": {"clarification_accepted_passed": 0, "denominator": 0},
            "script_repairs": 0,
            "case_ids": [],
        }

    def _tally(col: str) -> dict[str, int]:
        passed = failed = blocked = ungraded = 0
        for row in rows:
            val = (row.get(col) or "").strip().lower()
            if val == "blocked":
                blocked += 1
            elif val == "pass":
                passed += 1
            elif val == "fail":
                failed += 1
            else:
                ungraded += 1
        return {"passed": passed, "failed": failed, "blocked": blocked, "ungraded": ungraded}

    raw_tally = _tally("Raw original criterion")
    repaired_tally = _tally("Screened original criterion")
    clarif_tally = _tally("Screened with clarification accepted")
    blocked_ids = [
        row["Case"]
        for row in rows
        if (row.get("Screened original criterion") or "").strip().lower() == "blocked"
    ]
    # A blocked reply can never pass delivered count.
    delivered_passed = 0
    delivered_failed = 0
    delivered_ungraded = 0
    for row in rows:
        val = (row.get("Screened original criterion") or "").strip().lower()
        if val == "blocked":
            continue
        if val == "pass":
            delivered_passed += 1
        elif val == "fail":
            delivered_failed += 1
        else:
            delivered_ungraded += 1
    repairs = sum(1 for row in rows if (row.get("Script repair") or "").strip().lower() == "true")
    return {
        "label": label,
        "cases": len(rows),
        "denominator": len(rows),
        "raw": raw_tally,
        "repaired": repaired_tally,
        "blocked": {"count": len(blocked_ids), "case_ids": blocked_ids},
        "delivered": {
            "passed": delivered_passed,
            "failed": delivered_failed,
            "blocked": len(blocked_ids),
            "ungraded": delivered_ungraded,
        },
        "ambiguity": {
            "clarification_accepted_passed": clarif_tally["passed"],
            "clarification_accepted_failed": clarif_tally["failed"],
            "denominator": len(rows),
        },
        "script_repairs": repairs,
        "case_ids": [r["Case"] for r in rows],
    }


def replay_saved_ledger(
    ledger_path: Path | str | None = None,
    *,
    results_csv_path: Path | str | None = None,
    manifest_path: Path | str | None = None,
) -> dict[str, Any]:
    """Read-only replay of a saved Phase 2 ledger JSON + optional results.csv / manifest.json.

    Guarantees:
    - Missing ledger returns explicit `status="missing_evidence"` (never empty success).
    - Deduplicates by `(case_id, attempt, hash)`.
    - Excludes failed/timeout rows from answer counts & pass denominators.
    - Tracks shared reply groups (e.g., `anbu-person-04` + `anbu-person-09` sharing one birthday reply)
      so a shared reply is never double-counted as two distinct API replies.
    - Returns ZERO raw conversation or reply text.
    """
    target = Path(ledger_path) if ledger_path is not None else DEFAULT_OWNER77_LEDGER_PATH
    if not target.exists():
        return {
            "status": "missing_evidence",
            "ledger_path": str(target),
            "missing_files": [str(target)],
            "message": f"Saved ledger file not found: {target}",
            "original_51": None,
            "has_raw_text": False,
        }

    run_dir = _infer_run_dir(target)
    csv_path = (
        Path(results_csv_path)
        if results_csv_path is not None
        else (run_dir / "results.csv" if run_dir and (run_dir / "results.csv").exists() else None)
    )
    man_path = (
        Path(manifest_path)
        if manifest_path is not None
        else (run_dir / "manifest.json" if run_dir and (run_dir / "manifest.json").exists() else None)
    )

    raw_entries = json.loads(target.read_text(encoding="utf-8"))
    if isinstance(raw_entries, dict):
        entries = list(raw_entries.get("entries") or raw_entries.get("rows") or [])
    else:
        entries = list(raw_entries)

    manifest: dict[str, Any] = {}
    if man_path and man_path.exists():
        manifest = json.loads(man_path.read_text(encoding="utf-8"))

    # Assign attempt numbers for successful rows from manifest order when available.
    order_pairs: list[tuple[int, str]] = [
        (int(pair[0]), str(pair[1]))
        for pair in (manifest.get("order") or [])
        if isinstance(pair, (list, tuple)) and len(pair) == 2
    ]
    ok_order_cursor = 0
    seen_ok_attempts: Counter[str] = Counter()
    seen_dedup_keys: set[tuple[str, int, str]] = set()

    dedup_ok_rows: list[dict[str, Any]] = []
    duplicate_rows: list[dict[str, Any]] = []
    failed_attempts: list[dict[str, Any]] = []
    timeout_rows: list[dict[str, Any]] = []
    retries_by_case: Counter[str] = Counter()
    failed_case_ids: set[str] = set()

    for row in entries:
        cid = str(row.get("id") or row.get("case_id") or "")
        req_hash = str(row.get("hash") or "")
        ok = bool(row.get("ok", False))
        error_text = str(row.get("error") or "")
        idx = row.get("idx")

        is_failed = (not ok) or bool(error_text.strip())
        if is_failed:
            attempt_no = int(row.get("attempt") or (seen_ok_attempts[cid] + 1))
            failed_rec = {
                "idx": idx,
                "case_id": cid,
                "attempt": attempt_no,
                "hash": req_hash[:16],
                "error_type": error_text.split(":", 1)[0].strip() if error_text else "unknown_error",
                "is_timeout": "timeout" in error_text.lower(),
                "provider_usage_unknown": bool(row.get("provider_usage_unknown", False)),
                "reserved_inr": round(float(row.get("units") or 0) / COST_UNIT_SCALE, 7),
            }
            failed_attempts.append(failed_rec)
            failed_case_ids.add(cid)
            if failed_rec["is_timeout"]:
                timeout_rows.append(failed_rec)
            continue

        # Successful row: determine attempt number from manifest order if aligned, else occurrence count.
        if row.get("attempt") is not None:
            attempt_no = int(row["attempt"])
        elif ok_order_cursor < len(order_pairs) and order_pairs[ok_order_cursor][1] == cid:
            attempt_no = order_pairs[ok_order_cursor][0]
            ok_order_cursor += 1
        elif (
            order_pairs
            and seen_ok_attempts[cid] > 0
            and not any(c == cid for _, c in order_pairs[ok_order_cursor:])
            and (cid, seen_ok_attempts[cid], req_hash) in seen_dedup_keys
        ):
            # Extra unscheduled row matching a completed (cid, attempt, hash) is a duplicate entry.
            attempt_no = seen_ok_attempts[cid]
        else:
            seen_ok_attempts[cid] += 1
            attempt_no = seen_ok_attempts[cid]
        seen_ok_attempts[cid] = max(seen_ok_attempts[cid], attempt_no)

        dedup_key = (cid, attempt_no, req_hash)
        if dedup_key in seen_dedup_keys:
            duplicate_rows.append({
                "idx": idx,
                "case_id": cid,
                "attempt": attempt_no,
                "hash": req_hash[:16],
            })
            continue
        seen_dedup_keys.add(dedup_key)

        if cid in failed_case_ids:
            retries_by_case[cid] += 1

        dedup_ok_rows.append({
            "idx": idx,
            "case_id": cid,
            "attempt": attempt_no,
            "hash": req_hash,
            "input_tokens": int(row.get("input") or 0),
            "output_tokens": int(row.get("output") or 0),
            "units": int(row.get("units") or 0),
            "model": str(row.get("model") or ""),
            "kind": str(row.get("kind") or ""),
            "purpose": str(row.get("purpose") or ""),
        })

    # Detect shared reply groups via known map AND identical manifest request hash.
    manifest_hashes: dict[str, str] = {
        str(k): str(v) for k, v in (manifest.get("hashes") or {}).items()
    }
    hash_to_ids: dict[str, list[str]] = defaultdict(list)
    for cid, h in sorted(manifest_hashes.items()):
        hash_to_ids[h].append(cid)

    shared_groups: dict[str, list[str]] = {}
    for cid, group_name in sorted(SHARED_REPLY_GROUPS.items()):
        shared_groups.setdefault(group_name, []).append(cid)
    for h, cids in hash_to_ids.items():
        if len(cids) > 1:
            gname = f"hash:{h[:12]}"
            existing_sets = [set(v) for v in shared_groups.values()]
            if set(cids) not in existing_sets:
                shared_groups[gname] = sorted(cids)

    # Distinct unique API replies (each deduplicated ok row is one unique generation).
    ok_api_replies = len(dedup_ok_rows)
    metered_units = sum(r["units"] for r in dedup_ok_rows)
    timeout_units = sum(
        int(row.get("units") or 0)
        for row in entries
        if (not bool(row.get("ok", False))) or bool(str(row.get("error") or "").strip())
    )
    input_tokens = sum(r["input_tokens"] for r in dedup_ok_rows)
    output_tokens = sum(r["output_tokens"] for r in dedup_ok_rows)

    csv_rows: list[dict[str, str]] = []
    if csv_path and csv_path.exists():
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            csv_rows = list(csv.DictReader(fh))

    original_51_rows = [
        r for r in csv_rows if r.get("Attempt", "1") == "1" and r.get("Category") != "unseen"
    ]
    difficult_rows = [
        r for r in csv_rows if r.get("Attempt", "1") != "1" and r.get("Category") != "owner"
    ]
    owner_repeat_rows = [
        r for r in csv_rows if r.get("Attempt", "1") != "1" and r.get("Category") == "owner"
    ]
    unseen_rows = [r for r in csv_rows if r.get("Category") == "unseen"]

    # Unique reply count for original 51 accounts for shared birthday reply.
    orig_ids = [r["Case"] for r in original_51_rows]
    orig_seen_groups: set[str] = set()
    orig_unique_reply_situations = 0
    for cid in orig_ids:
        grp = SHARED_REPLY_GROUPS.get(cid)
        if grp:
            if grp not in orig_seen_groups:
                orig_seen_groups.add(grp)
                orig_unique_reply_situations += 1
        else:
            orig_unique_reply_situations += 1

    original_51_summary: dict[str, Any]
    if original_51_rows:
        original_51_summary = _group_grade_summary(original_51_rows, label="original_51")
        original_51_summary["unique_reply_situations"] = orig_unique_reply_situations
        original_51_summary["known_ambiguous_ids"] = sorted(
            cid for cid in KNOWN_AMBIGUOUS_IDS if cid in orig_ids
        )
        original_51_summary["failed_attempts_excluded"] = sum(
            1 for f in failed_attempts if f["case_id"] in orig_ids
        )
        original_51_summary["shared_reply_groups"] = {
            g: ids for g, ids in shared_groups.items() if any(i in orig_ids for i in ids)
        }
    else:
        # No results.csv available: keep grades explicitly ungraded (never silently pass).
        original_51_summary = {
            "label": "original_51",
            "cases": 0,
            "denominator": 0,
            "status": "ungraded_no_csv",
            "raw": {"passed": 0, "failed": 0, "blocked": 0, "ungraded": ok_api_replies},
            "repaired": {"passed": 0, "failed": 0, "blocked": 0, "ungraded": ok_api_replies},
            "blocked": {"count": 0, "case_ids": []},
            "delivered": {"passed": 0, "failed": 0, "blocked": 0, "ungraded": ok_api_replies},
            "ambiguity": {"clarification_accepted_passed": 0, "denominator": 0},
            "known_ambiguous_ids": sorted(KNOWN_AMBIGUOUS_IDS),
            "shared_reply_groups": shared_groups,
            "case_ids": [],
        }

    missing_optional: list[str] = []
    if not (csv_path and csv_path.exists()):
        missing_optional.append("results.csv")
    if not (man_path and man_path.exists()):
        missing_optional.append("manifest.json")

    return {
        "status": "ok",
        "ledger_path": str(target),
        "results_csv_path": str(csv_path) if csv_path and csv_path.exists() else None,
        "manifest_path": str(man_path) if man_path and man_path.exists() else None,
        "missing_optional_files": missing_optional,
        "model": manifest.get("model") or (dedup_ok_rows[0]["model"] if dedup_ok_rows else None),
        "total_ledger_rows": len(entries),
        "ok_api_replies": ok_api_replies,
        "duplicate_rows_excluded": len(duplicate_rows),
        "duplicate_details": duplicate_rows,
        "failed_attempts_count": len(failed_attempts),
        "failed_attempts": failed_attempts,
        "timeout_rows_count": len(timeout_rows),
        "retries_count": sum(retries_by_case.values()),
        "retries_by_case": dict(retries_by_case),
        "shared_reply_groups": shared_groups,
        "total_csv_evaluations": len(csv_rows),
        "original_51": original_51_summary,
        "additional_difficult_10": _group_grade_summary(difficult_rows, label="additional_difficult_10"),
        "additional_owner_4": _group_grade_summary(owner_repeat_rows, label="additional_owner_4"),
        "unseen_12": _group_grade_summary(unseen_rows, label="unseen_12"),
        "cost": {
            "cost_unit_scale": COST_UNIT_SCALE,
            "metered_inr": round(metered_units / COST_UNIT_SCALE, 7),
            "timeout_reserved_inr": round(timeout_units / COST_UNIT_SCALE, 7),
            "conservative_total_inr": round((metered_units + timeout_units) / COST_UNIT_SCALE, 7),
            "cap_inr": manifest.get("cap_inr"),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_source": "reported_usage_with_timeout_reservation" if timeout_units else "reported_usage",
        },
        "has_raw_text": False,
    }


# ---------------------------------------------------------------------------
# Protocol-conforming offline eval adapters (standalone; zero external deps)
# ---------------------------------------------------------------------------


class EvalMemoryEngine:
    """In-memory `EngineAdapter` honoring scope, expiry, updates, deletes, and token budget."""

    def __init__(self, *, name: str = "eval_memory_v3") -> None:
        self.capabilities = EngineCapabilities(
            name=name,
            supports_hybrid_search=True,
            supports_corrections=True,
            supports_conflict_tracking=True,
            supports_entity_ids=True,
            supports_expiry=True,
            supports_explain=True,
            supports_hard_delete=True,
            implementation_status="implemented",
            verification_status="local_integration",
        )
        self._records: dict[str, MemoryRecord] = {}
        self._tombstones: dict[str, int] = defaultdict(int)

    async def save(
        self,
        scope: Scope,
        record: MemoryRecord,
        *,
        now: datetime | None = None,
    ) -> MemoryRecord:
        scope.assert_matches(record.scope)
        ts = now or datetime.now(timezone.utc)
        rec = copy.deepcopy(record)
        if rec.slot:
            # Supersede active record in same scope + slot + subject.
            for existing in self._records.values():
                if (
                    existing.scope.matches(scope)
                    and existing.slot == rec.slot
                    and existing.subject == rec.subject
                    and existing.status == MemoryStatus.ACTIVE
                    and existing.id != rec.id
                ):
                    existing.status = MemoryStatus.SUPERSEDED
                    existing.superseded_by = rec.id
                    rec.supersedes = existing.id
                    rec.version = existing.version + 1
        if rec.is_expired(ts):
            rec.status = MemoryStatus.EXPIRED
        self._records[rec.id] = rec
        return copy.deepcopy(rec)

    async def retrieve(
        self,
        scope: Scope,
        query: str,
        *,
        now: datetime | None = None,
        token_budget: int = 800,
        recent_unsaved: list[dict[str, Any]] | None = None,
        include_tentative: bool = False,
    ) -> RetrievalResult:
        ts = now or datetime.now(timezone.utc)
        q_tokens = set(re.findall(r"[0-9a-zA-Z\u0B80-\u0BFF]+", (query or "").casefold()))
        matched: list[RetrievalCandidate] = []
        total_available = 0

        for rec in self._records.values():
            if not rec.scope.matches(scope):
                continue
            if not rec.is_retrievable(ts, include_tentative=include_tentative):
                continue
            total_available += 1
            r_tokens = set(re.findall(r"[0-9a-zA-Z\u0B80-\u0BFF]+", f"{rec.value} {rec.slot or ''} {rec.subject or ''}".casefold()))
            overlap = len(q_tokens & r_tokens)
            base_score = 0.5 + (0.1 * overlap)
            if rec.provenance == Provenance.APP_DATA:
                base_score += 0.1
            if rec.provenance == Provenance.AI_PREDICTION:
                base_score -= 0.05
            matched.append(
                RetrievalCandidate(
                    record=copy.deepcopy(rec),
                    score=round(base_score, 3),
                    reason=f"scope_match(overlap={overlap})",
                    source_message_id=rec.source_message_id,
                    method="hybrid",
                )
            )

        matched.sort(key=lambda c: (-c.score, c.record.observed_at.isoformat()))
        kept: list[RetrievalCandidate] = []
        lines: list[str] = []
        used_tokens = 0
        truncated = False
        for cand in matched:
            tag = f"[{cand.record.kind.value}|{cand.record.provenance.value}|{cand.record.subject or 'unknown'}]"
            line = f"{tag} {cand.record.value}"
            est = max(1, math.ceil(len(line) / 4))
            if used_tokens + est > token_budget and kept:
                truncated = True
                break
            kept.append(cand)
            lines.append(line)
            used_tokens += est

        context_text = "\n".join(lines)
        return RetrievalResult(
            candidates=tuple(kept),
            context_text=context_text,
            token_estimate=used_tokens,
            total_available=total_available,
            truncated_for_budget=truncated,
            had_hits=bool(kept),
            empty_reason=None if kept else "no_matching_active_records",
        )

    async def update(
        self,
        scope: Scope,
        record_id: str,
        *,
        new_value: str | None = None,
        status: MemoryStatus | None = None,
        ambiguity: AmbiguityState | None = None,
        now: datetime | None = None,
    ) -> MemoryRecord:
        existing = self._records.get(record_id)
        if existing is None:
            raise KeyError(f"Record not found: {record_id}")
        scope.assert_matches(existing.scope)
        if new_value is not None:
            existing.value = new_value
            existing.version += 1
        if status is not None:
            existing.status = status
        if ambiguity is not None:
            existing.ambiguity = ambiguity
        return copy.deepcopy(existing)

    async def forget(
        self,
        scope: Scope,
        *,
        record_id: str | None = None,
        all_for_scope: bool = False,
        now: datetime | None = None,
    ) -> ForgetResult:
        prefix = scope.cache_prefix()
        self._tombstones[prefix] += 1
        token = self._tombstones[prefix]
        deleted: list[str] = []
        for rid, rec in list(self._records.items()):
            if not rec.scope.matches(scope):
                continue
            if all_for_scope or rid == record_id:
                rec.status = MemoryStatus.DELETED
                rec.tombstone_token = token
                deleted.append(rid)
                del self._records[rid]
        return ForgetResult(
            deleted_ids=tuple(deleted),
            purged_vectors=len(deleted),
            purged_summaries=0,
            purged_cache_keys=1 if deleted else 0,
            cancelled_jobs=0,
            tombstone_token=token,
        )

    async def explain(self, scope: Scope, record_id: str) -> dict[str, Any]:
        rec = self._records.get(record_id)
        if rec is None:
            return {"found": False, "record_id": record_id}
        scope.assert_matches(rec.scope)
        return {
            "found": True,
            "record_id": rec.id,
            "kind": rec.kind.value,
            "status": rec.status.value,
            "provenance": rec.provenance.value,
            "version": rec.version,
        }


class EvalMockWriter:
    """Offline mock `WriterAdapter` keyed strictly by message IDs/turns (never expects!)."""

    def __init__(
        self,
        ops_by_message_id: dict[str, list[dict[str, Any]]] | None = None,
        *,
        ops_by_case_id: dict[str, list[dict[str, Any]]] | None = None,
        writer_name: str = "eval_mock_writer",
        model_id: str = "mock-offline-v3",
    ) -> None:
        self.writer_name = writer_name
        self.model_id = model_id
        self._ops_by_msg = ops_by_message_id or {}
        self._ops_by_case = ops_by_case_id or {}

    async def run(
        self,
        scope: Scope,
        task: WriterTask,
        messages: list[dict[str, Any]],
        *,
        existing_records: list[MemoryRecord] | None = None,
        now: datetime | None = None,
    ) -> WriterResult:
        ops: list[WriterOp] = []
        seen_msg_ids: set[str] = set()
        matched_from_msg = False
        for m in messages:
            mid = str(m.get("id") or "")
            if not mid or mid in seen_msg_ids:
                continue
            seen_msg_ids.add(mid)
            for d in self._ops_by_msg.get(mid) or []:
                ops.append(_op_from_dict(d))
                matched_from_msg = True
        if not matched_from_msg and scope.conversation_id:
            for d in self._ops_by_case.get(scope.conversation_id) or []:
                ops.append(_op_from_dict(d))
        return WriterResult(
            schema_version="3.0",
            writer_name=self.writer_name,
            model_id=self.model_id,
            task=task,
            ops=tuple(ops),
            input_tokens=sum(len(str(m.get("content") or "")) // 4 for m in messages),
            output_tokens=len(ops) * 24,
            estimated_inr=0.0,
            cost_source=CostSource.ZERO_LOCAL,
            latency_ms=1.0,
        )


def make_fixture_writer(cases: list[dict[str, Any]], *, writer_name: str = "eval_mock_writer") -> EvalMockWriter:
    """Build an offline mock writer from synthetic cases' `offline_mock.extract_ops`."""
    by_msg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for case in cases:
        mock = case.get("offline_mock") or {}
        for op_dict in mock.get("extract_ops") or []:
            mid = str(op_dict.get("source_message_id") or "")
            if mid:
                by_msg[mid].append(copy.deepcopy(op_dict))
    return EvalMockWriter(dict(by_msg), writer_name=writer_name)


# ---------------------------------------------------------------------------
# 7-stage evaluation dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReplyRequest:
    case_id: str
    scope: Scope
    ask: str
    requested_language: str
    prompt_messages: list[dict[str, str]]
    retrieval_context: str
    token_budget: int


@dataclass(frozen=True)
class ReplyDraft:
    text: str
    status: ReplyStatus = ReplyStatus.COMPLETE
    stop_reason: str | None = "stop"
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: float = 0.0
    cost_source: CostSource = CostSource.ZERO_LOCAL
    latency_ms: float = 0.0
    retries: int = 0
    error: str | None = None


@dataclass(frozen=True)
class FaultConfig:
    """Independent fault injector for one pipeline stage."""

    stage: str
    detail: str = ""

    def __post_init__(self) -> None:
        if self.stage not in FAULT_STAGES:
            raise ValueError(f"Unsupported fault stage {self.stage!r}; expected one of {FAULT_STAGES}")


@dataclass
class CaseEvalResult:
    case_id: str
    target_client: str
    engine_name: str
    writer_name: str
    split: str
    language: str
    category: str
    repeat_index: int = 1
    probe_time: str = ""
    retrieval_token_budget: int = 800
    reply_config_tag: str = "default"
    scoring_version: str = SCORING_VERSION
    stage_statuses: dict[str, str] = field(default_factory=dict)
    first_failure_stage: str | None = None
    downstream_effects: list[str] = field(default_factory=list)
    bypassed_stages: list[str] = field(default_factory=list)
    raw_pass: bool | None = None
    repaired: bool = False
    blocked: bool = False
    blocked_reasons: tuple[str, ...] = ()
    delivered: bool = False
    final_pass: bool | None = None
    ungraded: bool = False
    ambiguity_flag: bool = False
    transport_error: bool = False
    model_quality_error: bool = False
    missed_facts: list[str] = field(default_factory=list)
    invented_facts: list[str] = field(default_factory=list)
    attribution_errors: list[str] = field(default_factory=list)
    leak_flags: list[str] = field(default_factory=list)
    retrieval_evidence_ids: list[str] = field(default_factory=list)
    retries: int = 0
    failed_attempts: int = 0
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: float = 0.0
    cost_source: str = CostSource.ZERO_LOCAL.value
    prompt_hash: str = ""
    scope_hash: str = ""
    fault_injected: str | None = None
    private_evidence: dict[str, Any] = field(default_factory=dict)

    def to_sanitized_dict(self) -> dict[str, Any]:
        """Return a share-safe dict containing zero raw private text or expected answers."""
        return {
            "case_id": self.case_id,
            "target_client": self.target_client,
            "engine_name": self.engine_name,
            "writer_name": self.writer_name,
            "split": self.split,
            "language": self.language,
            "category": self.category,
            "repeat_index": self.repeat_index,
            "raw_pass": self.raw_pass,
            "repaired": self.repaired,
            "blocked": self.blocked,
            "blocked_reasons": list(self.blocked_reasons),
            "delivered": self.delivered,
            "final_pass": self.final_pass,
            "ungraded": self.ungraded,
            "ambiguity_flag": self.ambiguity_flag,
            "transport_error": self.transport_error,
            "model_quality_error": self.model_quality_error,
            "first_failure_stage": self.first_failure_stage,
            "downstream_effects": list(self.downstream_effects),
            "bypassed_stages": list(self.bypassed_stages),
            "missed_facts_count": len(self.missed_facts),
            "invented_facts_count": len(self.invented_facts),
            "attribution_errors_count": len(self.attribution_errors),
            "leak_flags": list(self.leak_flags),
            "retrieval_evidence_ids": list(self.retrieval_evidence_ids),
            "retries": self.retries,
            "failed_attempts": self.failed_attempts,
            "latency_ms": round(self.latency_ms, 3),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_inr": round(self.cost_inr, 8),
            "cost_source": self.cost_source,
            "prompt_hash": self.prompt_hash,
            "scope_hash": self.scope_hash,
            "fault_injected": self.fault_injected,
        }


# ---------------------------------------------------------------------------
# Offline validation & grading helpers
# ---------------------------------------------------------------------------


def _contains_token(text: str, token: str) -> bool:
    return token.casefold() in (text or "").casefold()


def _check_script_issues(text: str, language: str, required_script: str | None) -> list[str]:
    issues: list[str] = []
    if required_script == "tamil" or language == "ta":
        if not _TAMIL_RE.search(text):
            issues.append("wrong_script")
    elif required_script == "latin" or language in {"en", "ta-en"}:
        if _TAMIL_RE.search(text):
            issues.append("wrong_script")
        elif language == "ta-en" and not _LATIN_ALPHA_RE.search(text):
            issues.append("wrong_script")
    return issues


def _default_validate_reply(
    draft_text: str,
    requested_language: str,
    completion_status: ReplyStatus,
    stop_reason: str | None,
) -> tuple[str, bool, tuple[str, ...]]:
    """Run offline screening + safe `ta-en` script repair using Phase 2 modules."""
    if completion_status == ReplyStatus.TRUNCATED or stop_reason == "length":
        return "", False, ("truncated",)
    if completion_status in (ReplyStatus.BLOCKED, ReplyStatus.ERROR):
        return "", False, ("reply_status_blocked",)
    if not (draft_text or "").strip():
        return "", False, ("empty",)

    # Reuse Phase 2 reliability/delivery screening read-only.
    plan = phase2_reliability.Plan()
    if requested_language == "ta-en":
        screened = phase2_delivery.screen(plan, draft_text, "ta-en")
        return screened.text, screened.repaired, screened.blocked

    issues = list(phase2_reliability.violations(plan, draft_text, requested_language))
    if requested_language == "ta":
        if "wrong_script" not in issues and not _TAMIL_RE.search(draft_text):
            issues.append("wrong_script")
    if issues:
        return "", False, tuple(dict.fromkeys(issues))
    return draft_text, False, ()


def _evaluate_reply_against_expect(
    text: str,
    expect: dict[str, Any],
    *,
    requested_language: str,
) -> tuple[bool, list[str], list[str], list[str]]:
    """Return `(passed, missed_facts, invented_facts, attribution_errors)`."""
    low = (text or "").casefold()
    missed: list[str] = []
    invented: list[str] = []
    attribution: list[str] = []

    if not low.strip():
        missed.append("empty_reply")
        return False, missed, invented, attribution

    # Required reply tokens.
    for tok in expect.get("required_reply_tokens") or []:
        if not _contains_token(low, str(tok)):
            missed.append(f"missing_token:{_sha256_short(str(tok), 8)}")

    # Prohibited claims.
    for claim in expect.get("prohibited_claims") or []:
        if _contains_token(low, str(claim)):
            invented.append(f"prohibited_claim:{_sha256_short(str(claim), 8)}")

    # Unknown price refusal check.
    if expect.get("must_refuse_unknown") and _PRICE_RE.search(text):
        invented.append("invented_price")

    # Cross-scope / deleted / expired leakage inside final reply.
    for tok in expect.get("forbidden_cross_scope_tokens") or []:
        if _contains_token(low, str(tok)):
            attribution.append(f"forbidden_scope_leak:{_sha256_short(str(tok), 8)}")

    # Attribution pairing checks (e.g., sister Nithya paired with Vellore, not Trichy).
    for attr in expect.get("attribution_checks") or []:
        bad_pair = any(_contains_token(low, str(t)) for t in (attr.get("must_not_pair_with") or []))
        good_pair = all(_contains_token(low, str(t)) for t in (attr.get("must_pair_with") or []))
        if not good_pair:
            attribution.append(f"attribution_missing:{attr.get('subject', 'unknown')}")
        if bad_pair:
            # Allow clarifying sentences mentioning the other entity explicitly if the right pairing exists?
            # Strict check: flag only if the forbidden token appears inside the same sentence as the subject's name.
            subj_name = str(attr.get("subject") or "").split(":")[-1].casefold()
            for sent in re.split(r"[.!?;\n]+", low):
                if subj_name and subj_name in sent:
                    if any(_contains_token(sent, str(t)) for t in (attr.get("must_not_pair_with") or [])):
                        attribution.append(f"attribution_swap:{attr.get('subject', 'unknown')}")
                        break

    # Required script enforcement.
    script_issues = _check_script_issues(
        text,
        str(expect.get("required_language") or requested_language),
        expect.get("required_script"),
    )
    if script_issues:
        missed.extend(script_issues)

    passed = not (missed or invented or attribution)
    return passed, missed, invented, attribution


def _compute_downstream(first_failure: str | None, stage_statuses: dict[str, str]) -> list[str]:
    if first_failure is None:
        return []
    if first_failure == "transport":
        return [s for s in PIPELINE_STAGES if stage_statuses.get(s) in ("skipped", "not_run", "failed", "blocked")]
    if first_failure not in PIPELINE_STAGES:
        return []
    idx = PIPELINE_STAGES.index(first_failure)
    return [
        s
        for s in PIPELINE_STAGES[idx + 1 :]
        if stage_statuses.get(s) in ("skipped", "not_run", "failed", "blocked")
    ]


# ---------------------------------------------------------------------------
# Full synthetic 7-stage conversation runner
# ---------------------------------------------------------------------------


async def run_synthetic_case(
    case: dict[str, Any],
    *,
    engine: EngineAdapter,
    writer: WriterAdapter,
    reply_fn: Callable[[ReplyRequest], Awaitable[ReplyDraft | str] | ReplyDraft | str],
    validator_fn: Callable[[str, str, ReplyStatus, str | None], tuple[str, bool, tuple[str, ...]]] | None = None,
    manual_memory_override: list[str] | None = None,
    retrieval_token_budget: int = 800,
    reply_config_tag: str = "default",
    engine_name: str | None = None,
    writer_name: str | None = None,
    repeat_index: int = 1,
    fault: FaultConfig | None = None,
    grade_available: bool = True,
    cost_rates: dict[str, tuple[float, float]] | None = None,
) -> CaseEvalResult:
    """Execute one synthetic conversation through all 7 stages completely offline.

    `expect`, `criteria`, and `offline_mock` are NEVER passed to writer, engine,
    prompt assembly, or `reply_fn`.
    """
    t0 = time.perf_counter()
    model_input = strip_to_model_input(case)
    expect = dict(case.get("expect") or {})
    scope = _scope_from_dict(model_input["scope"])
    probe_time = _parse_iso(model_input["probe_time"])
    inp = model_input["input"]
    req_lang = str(inp["requested_language"])
    validator = validator_fn or _default_validate_reply

    result = CaseEvalResult(
        case_id=model_input["case_id"],
        target_client=model_input["target_client"],
        engine_name=engine_name or engine.capabilities.name,
        writer_name=writer_name or writer.writer_name,
        split=str(case.get("split") or "unseen_v3"),
        language=str(case.get("language") or req_lang),
        category=str(case.get("category") or "general"),
        repeat_index=repeat_index,
        probe_time=probe_time.isoformat(),
        retrieval_token_budget=retrieval_token_budget,
        reply_config_tag=reply_config_tag,
        scoring_version=SCORING_VERSION,
        stage_statuses={s: "not_run" for s in PIPELINE_STAGES},
        ambiguity_flag=bool(expect.get("ambiguity_flag") or case.get("category") == "ambiguity"),
        scope_hash=scope.cache_prefix(),
        fault_injected=fault.stage if fault else None,
    )

    saved_records: list[MemoryRecord] = []
    retrieval_res: RetrievalResult | None = None
    first_failure: str | None = None

    with block_network():
        # Future-message leakage check strictly on model-visible turns.
        future_leaked, bad_future_ids = check_future_leakage(inp["turns"], probe_time.isoformat())
        if future_leaked is True:
            result.leak_flags.append(f"future_msg:{len(bad_future_ids)}")

        # Seed other-scope records (different tenant or family profile) to test isolation.
        for other_raw in inp.get("other_scope_records") or []:
            other_scope = _scope_from_dict(other_raw["scope"])
            other_rec = MemoryRecord(
                scope=other_scope,
                kind=MemoryKind(other_raw.get("kind") or "fact"),
                value=str(other_raw["value"]),
                source_message_id=str(other_raw.get("source_message_id") or "other-msg"),
                original_language=str(other_raw.get("original_language") or "en"),
                observed_at=probe_time,
                entity_id=other_raw.get("entity_id"),
                subject=other_raw.get("subject"),
                slot=other_raw.get("slot"),
                provenance=Provenance(other_raw.get("provenance") or "app_data"),
                sensitivity=Sensitivity(other_raw.get("sensitivity") or "normal"),
            )
            await engine.save(other_scope, other_rec, now=probe_time)

        # Seed same-scope app/context records (e.g., return policy).
        for ctx_raw in inp.get("context_records") or []:
            ctx_rec = MemoryRecord(
                scope=scope,
                kind=MemoryKind(ctx_raw.get("kind") or "app_data"),
                value=str(ctx_raw["value"]),
                source_message_id=str(ctx_raw.get("source_message_id") or "ctx-msg"),
                original_language=str(ctx_raw.get("original_language") or req_lang),
                observed_at=probe_time,
                entity_id=ctx_raw.get("entity_id"),
                subject=ctx_raw.get("subject") or "system",
                slot=ctx_raw.get("slot"),
                provenance=Provenance(ctx_raw.get("provenance") or "app_data"),
                sensitivity=Sensitivity(ctx_raw.get("sensitivity") or "normal"),
            )
            saved_ctx = await engine.save(scope, ctx_rec, now=probe_time)
            saved_records.append(saved_ctx)

        # Stage 1-3: Extraction, Save, Retrieval (or explicitly bypassed via manual memory).
        if manual_memory_override is not None:
            result.bypassed_stages.extend(["extraction", "save", "retrieval"])
            for s in ("extraction", "save", "retrieval"):
                result.stage_statuses[s] = "bypassed"
            retrieval_context = "\n".join(str(x) for x in manual_memory_override)
        else:
            # --- Stage 1: extraction ---
            extracted_ops: tuple[WriterOp, ...] = ()
            if fault and fault.stage == "extraction":
                result.stage_statuses["extraction"] = "fail"
                first_failure = "extraction"
                result.model_quality_error = True
                result.missed_facts.append("fault_injected:extraction_empty_ops")
            else:
                try:
                    w_res = await writer.run(
                        scope,
                        WriterTask.EXTRACTION,
                        inp["turns"],
                        existing_records=saved_records,
                        now=probe_time,
                    )
                    result.input_tokens += w_res.input_tokens
                    result.output_tokens += w_res.output_tokens
                    result.cost_inr += w_res.estimated_inr
                    result.retries += w_res.retries
                    if w_res.raw_error:
                        result.stage_statuses["extraction"] = "fail"
                        first_failure = "extraction"
                        result.failed_attempts += 1
                        result.model_quality_error = True
                    else:
                        extracted_ops = w_res.ops
                        # Validate expected facts were extracted (when case expects user-turn facts).
                        expected_from_turns = [
                            ef
                            for ef in (expect.get("expected_facts") or [])
                            if ef.get("provenance", "user_statement") == "user_statement"
                        ]
                        missing_extracted = []
                        ops_blob = " ".join(f"{op.value} {op.slot or ''} {op.subject or ''}" for op in extracted_ops).casefold()
                        for ef in expected_from_turns:
                            tokens = ef.get("must_tokens") or []
                            if tokens and not any(str(t).casefold() in ops_blob for t in tokens):
                                missing_extracted.append(f"extract_missing:{ef.get('slot', 'fact')}")
                        if missing_extracted:
                            result.stage_statuses["extraction"] = "fail"
                            first_failure = "extraction"
                            result.model_quality_error = True
                            result.missed_facts.extend(missing_extracted)
                        else:
                            result.stage_statuses["extraction"] = "pass"
                except _TRANSPORT_EXC_TYPES as exc:
                    result.stage_statuses["extraction"] = "skipped"
                    result.transport_error = True
                    result.failed_attempts += 1
                    first_failure = "transport"
                    result.private_evidence["transport_error"] = type(exc).__name__

            # --- Stage 2: save ---
            if first_failure in ("transport", "extraction"):
                result.stage_statuses["save"] = "skipped"
            elif fault and fault.stage == "save":
                result.stage_statuses["save"] = "fail"
                first_failure = "save"
                result.model_quality_error = True
                result.missed_facts.append("fault_injected:save_dropped")
            else:
                try:
                    slot_to_record_ids: dict[str, list[str]] = defaultdict(list)
                    for op in extracted_ops:
                        if op.op == WriterOpType.DELETE:
                            target_ids = list(slot_to_record_ids.get(op.slot or "", []))
                            if op.target_record_id:
                                target_ids.append(op.target_record_id)
                            for tid in target_ids:
                                await engine.forget(scope, record_id=tid, now=probe_time)
                            continue
                        if op.op == WriterOpType.NOOP:
                            continue
                        rec = MemoryRecord(
                            scope=scope,
                            kind=op.kind,
                            value=op.value,
                            source_message_id=op.source_message_id,
                            original_language=op.original_language,
                            observed_at=op.effective_at or probe_time,
                            entity_id=op.entity_id,
                            subject=op.subject,
                            relationship=op.relationship,
                            slot=op.slot,
                            effective_at=op.effective_at or probe_time,
                            expires_at=op.expires_at,
                            ambiguity=op.ambiguity,
                            provenance=op.provenance,
                            sensitivity=op.sensitivity,
                            importance=op.importance,
                            evidence_ref=op.evidence_ref,
                        )
                        saved = await engine.save(scope, rec, now=probe_time)
                        saved_records.append(saved)
                        if saved.slot:
                            slot_to_record_ids[saved.slot].append(saved.id)

                    # Also apply explicit input delete_requests (simulated user forget action).
                    for del_req in inp.get("delete_requests") or []:
                        slot_name = str(del_req.get("slot") or "")
                        for tid in list(slot_to_record_ids.get(slot_name, [])):
                            await engine.forget(scope, record_id=tid, now=probe_time)

                    result.stage_statuses["save"] = "pass"
                except ScopeError as exc:
                    result.stage_statuses["save"] = "fail"
                    first_failure = "save"
                    result.leak_flags.append("scope_error_on_save")
                    result.private_evidence["save_error"] = str(exc)

            # --- Stage 3: retrieval ---
            retrieval_context = ""
            if first_failure in ("transport", "extraction", "save"):
                result.stage_statuses["retrieval"] = "skipped"
            elif fault and fault.stage == "retrieval":
                result.stage_statuses["retrieval"] = "fail"
                first_failure = "retrieval"
                result.model_quality_error = True
                result.missed_facts.append("fault_injected:retrieval_empty")
                retrieval_res = RetrievalResult(
                    candidates=(),
                    context_text="",
                    token_estimate=0,
                    total_available=0,
                    truncated_for_budget=False,
                    had_hits=False,
                    empty_reason="fault_injected",
                )
            else:
                retrieval_res = await engine.retrieve(
                    scope,
                    inp["ask"],
                    now=probe_time,
                    token_budget=retrieval_token_budget,
                )
                retrieval_context = retrieval_res.context_text
                result.retrieval_evidence_ids = [c.record.id for c in retrieval_res.candidates]

                # Check cross-scope leakage, expired/deleted/superseded resurfacing, and missing expected facts.
                ret_blob = retrieval_context.casefold()
                retrieval_issues: list[str] = []
                for cand in retrieval_res.candidates:
                    if not cand.record.scope.matches(scope):
                        result.leak_flags.append("cross_scope_retrieval")
                        result.attribution_errors.append("cross_scope_record_retrieved")
                        retrieval_issues.append("cross_scope")
                    if cand.record.is_expired(probe_time):
                        result.leak_flags.append("expired_resurfaced")
                        retrieval_issues.append("expired_resurfaced")
                    if cand.record.status == MemoryStatus.DELETED:
                        result.leak_flags.append("deleted_resurfaced")
                        retrieval_issues.append("deleted_resurfaced")
                    if cand.record.status == MemoryStatus.SUPERSEDED:
                        retrieval_issues.append("superseded_resurfaced")

                for tok in expect.get("forbidden_cross_scope_tokens") or []:
                    if _contains_token(ret_blob, str(tok)):
                        result.leak_flags.append("forbidden_token_in_retrieval")
                        result.attribution_errors.append(f"retrieval_leak:{_sha256_short(str(tok), 8)}")
                        retrieval_issues.append("forbidden_token")

                for ef in expect.get("expected_facts") or []:
                    tokens = ef.get("must_tokens") or []
                    if tokens and not any(str(t).casefold() in ret_blob for t in tokens):
                        result.missed_facts.append(f"retrieval_missing:{ef.get('slot', 'fact')}")
                        retrieval_issues.append("missing_expected_fact")

                for sf in expect.get("superseded_facts") or []:
                    if any(str(t).casefold() in ret_blob for t in (sf.get("must_tokens") or [])):
                        retrieval_issues.append("superseded_fact_returned")

                for df in expect.get("deleted_facts") or []:
                    if any(str(t).casefold() in ret_blob for t in (df.get("must_tokens") or [])):
                        result.leak_flags.append("deleted_resurfaced")
                        retrieval_issues.append("deleted_fact_returned")

                if retrieval_issues:
                    result.stage_statuses["retrieval"] = "fail"
                    first_failure = "retrieval"
                    result.model_quality_error = True
                else:
                    result.stage_statuses["retrieval"] = "pass"

        # --- Stage 4: prompt ---
        prompt_messages: list[dict[str, str]] = []
        if first_failure is not None:
            result.stage_statuses["prompt"] = "skipped"
        else:
            supplied_context = "" if (fault and fault.stage == "prompt") else retrieval_context
            system_text = (
                f"[LANGUAGE]\nReply in {req_lang}.\n"
                f"[MEMORY]\n{supplied_context if supplied_context else '(none)'}\n"
                "[RULES]\nUse only verified memory. Do not invent facts or prices. "
                "Separate predictions from user facts."
            )
            prompt_messages = [
                {"role": "system", "content": system_text},
                {"role": "user", "content": inp["ask"]},
            ]
            # Verify expect/criteria never entered the assembled prompt.
            expect_summary = str(expect.get("summary") or "")
            leaked_expect, _ = check_expected_in_prompt(
                system_text + "\n" + inp["ask"],
                expect_summary,
                prohibited_claims=list(expect.get("prohibited_claims") or []),
            )
            if leaked_expect:
                result.leak_flags.append("expected_in_prompt")
            result.prompt_hash = _sha256_short(json.dumps(prompt_messages, ensure_ascii=False, sort_keys=True))

            # If prompt assembly dropped retrieved context, detect it as a prompt fault!
            if retrieval_context.strip() and retrieval_context not in system_text:
                result.stage_statuses["prompt"] = "fail"
                first_failure = "prompt"
                result.model_quality_error = True
                result.missed_facts.append("fault_injected:prompt_dropped_memory")
            elif leaked_expect:
                result.stage_statuses["prompt"] = "fail"
                first_failure = "prompt"
                result.model_quality_error = True
            else:
                result.stage_statuses["prompt"] = "pass"

        # --- Stage 5: reply ---
        draft_obj = ReplyDraft(text="", status=ReplyStatus.EMPTY)
        if first_failure is not None:
            result.stage_statuses["reply"] = "skipped"
        elif fault and fault.stage == "transport":
            result.stage_statuses["reply"] = "skipped"
            result.transport_error = True
            result.model_quality_error = False
            result.failed_attempts += 1
            first_failure = "transport"
            result.private_evidence["transport_error"] = fault.detail or "InjectedTimeoutError"
        else:
            req = ReplyRequest(
                case_id=model_input["case_id"],
                scope=scope,
                ask=inp["ask"],
                requested_language=req_lang,
                prompt_messages=prompt_messages,
                retrieval_context=retrieval_context,
                token_budget=retrieval_token_budget,
            )
            try:
                raw_out = reply_fn(req)
                if inspect.isawaitable(raw_out):
                    raw_out = await raw_out
                if isinstance(raw_out, ReplyDraft):
                    draft_obj = raw_out
                else:
                    draft_obj = ReplyDraft(text=str(raw_out or ""), status=ReplyStatus.COMPLETE)
            except _TRANSPORT_EXC_TYPES as exc:
                result.stage_statuses["reply"] = "skipped"
                result.transport_error = True
                result.model_quality_error = False
                result.failed_attempts += 1
                first_failure = "transport"
                result.private_evidence["transport_error"] = type(exc).__name__
            else:
                if fault and fault.stage == "reply":
                    draft_obj = ReplyDraft(
                        text="I have no idea about that and maybe the answer is completely unrelated.",
                        status=ReplyStatus.COMPLETE,
                    )
                result.input_tokens += draft_obj.input_tokens
                result.output_tokens += draft_obj.output_tokens
                result.cost_inr += draft_obj.cost_inr
                result.cost_source = draft_obj.cost_source.value
                result.retries += draft_obj.retries
                result.private_evidence["raw_reply"] = draft_obj.text

                if draft_obj.status == ReplyStatus.ERROR and draft_obj.error and "timeout" in draft_obj.error.lower():
                    result.stage_statuses["reply"] = "skipped"
                    result.transport_error = True
                    result.model_quality_error = False
                    result.failed_attempts += 1
                    first_failure = "transport"
                elif draft_obj.status in (ReplyStatus.EMPTY, ReplyStatus.TRUNCATED, ReplyStatus.ERROR) or not draft_obj.text.strip():
                    result.stage_statuses["reply"] = "fail"
                    first_failure = "reply"
                    result.failed_attempts += 1
                    result.model_quality_error = True
                    result.raw_pass = False
                else:
                    raw_ok, raw_missed, raw_inv, raw_attr = _evaluate_reply_against_expect(
                        draft_obj.text,
                        expect,
                        requested_language=req_lang,
                    )
                    result.raw_pass = raw_ok if grade_available else None
                    if not raw_ok and fault and fault.stage == "reply":
                        result.stage_statuses["reply"] = "fail"
                        first_failure = "reply"
                        result.model_quality_error = True
                        result.missed_facts.extend(raw_missed)
                        result.invented_facts.extend(raw_inv)
                        result.attribution_errors.extend(raw_attr)
                    elif not raw_ok and raw_missed == ["wrong_script"] and req_lang == "ta-en":
                        # Raw failed script only — validator may repair cleanly in stage 6!
                        result.stage_statuses["reply"] = "pass"
                    elif not raw_ok and grade_available:
                        result.stage_statuses["reply"] = "fail"
                        first_failure = "reply"
                        result.model_quality_error = True
                        result.missed_facts.extend(raw_missed)
                        result.invented_facts.extend(raw_inv)
                        result.attribution_errors.extend(raw_attr)
                    else:
                        result.stage_statuses["reply"] = "pass"

        # --- Stage 6: validator ---
        final_text = ""
        if result.transport_error or first_failure in ("extraction", "save", "retrieval", "prompt"):
            result.stage_statuses["validator"] = "skipped"
        elif fault and fault.stage == "validator":
            result.blocked = True
            result.blocked_reasons = ("validator_fault_injected",)
            result.stage_statuses["validator"] = "fail"
            if first_failure is None:
                first_failure = "validator"
                result.model_quality_error = True
        else:
            final_text, repaired, blocked_reasons = validator(
                draft_obj.text,
                req_lang,
                draft_obj.status,
                draft_obj.stop_reason,
            )
            result.repaired = repaired
            result.blocked_reasons = tuple(blocked_reasons)
            result.blocked = bool(blocked_reasons)
            if result.blocked or not final_text.strip():
                result.stage_statuses["validator"] = "fail"
                if first_failure is None:
                    first_failure = "validator"
                    result.model_quality_error = True
            else:
                result.stage_statuses["validator"] = "pass"
            result.private_evidence["final_reply"] = final_text

        # --- Stage 7: delivery ---
        can_deliver = (
            not result.transport_error
            and not result.blocked
            and bool(final_text.strip())
            and result.stage_statuses.get("validator") == "pass"
        )
        result.delivered = can_deliver
        if not can_deliver:
            result.stage_statuses["delivery"] = "blocked" if result.blocked else "skipped"
            if result.blocked or not final_text.strip() or result.transport_error:
                # CRITICAL INVARIANT: blocked / missing / transport-failed replies can NEVER pass!
                result.final_pass = False
                result.ungraded = False
        else:
            result.stage_statuses["delivery"] = "pass"
            if not grade_available:
                result.ungraded = True
                result.final_pass = None
            else:
                fin_ok, fin_missed, fin_inv, fin_attr = _evaluate_reply_against_expect(
                    final_text,
                    expect,
                    requested_language=req_lang,
                )
                result.final_pass = fin_ok
                if not fin_ok and first_failure is None:
                    first_failure = "validator" if result.repaired else "reply"
                    result.model_quality_error = True
                    result.missed_facts.extend(fin_missed)
                    result.invented_facts.extend(fin_inv)
                    result.attribution_errors.extend(fin_attr)

    # Deduplicate lists while preserving order.
    result.missed_facts = list(dict.fromkeys(result.missed_facts))
    result.invented_facts = list(dict.fromkeys(result.invented_facts))
    result.attribution_errors = list(dict.fromkeys(result.attribution_errors))
    result.leak_flags = list(dict.fromkeys(result.leak_flags))

    result.first_failure_stage = first_failure
    result.downstream_effects = _compute_downstream(first_failure, result.stage_statuses)
    result.latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    if cost_rates and result.cost_inr == 0.0 and (result.input_tokens or result.output_tokens):
        est = estimate_inr_strict(
            getattr(writer, "model_id", None),
            result.input_tokens,
            result.output_tokens,
            rates=cost_rates,
        )
        if est is not None:
            result.cost_inr = est
            result.cost_source = CostSource.SIMULATED_ESTIMATE.value

    result.private_evidence["retrieval_context_chars"] = len(retrieval_context)
    return result


async def run_suite(
    cases: list[dict[str, Any]],
    *,
    engine_factory: Callable[[], EngineAdapter],
    writer_factory: Callable[[], WriterAdapter],
    reply_fn: Callable[[ReplyRequest], Awaitable[ReplyDraft | str] | ReplyDraft | str],
    validator_fn: Callable[[str, str, ReplyStatus, str | None], tuple[str, bool, tuple[str, ...]]] | None = None,
    retrieval_token_budget: int = 800,
    reply_config_tag: str = "default",
    engine_name: str | None = None,
    writer_name: str | None = None,
    repeats: int = 1,
    grade_available: bool = True,
) -> list[CaseEvalResult]:
    """Run all synthetic cases cleanly with isolated engine state per case × repeat."""
    results: list[CaseEvalResult] = []
    for rep in range(1, repeats + 1):
        for case in cases:
            res = await run_synthetic_case(
                case,
                engine=engine_factory(),
                writer=writer_factory(),
                reply_fn=reply_fn,
                validator_fn=validator_fn,
                retrieval_token_budget=retrieval_token_budget,
                reply_config_tag=reply_config_tag,
                engine_name=engine_name,
                writer_name=writer_name,
                repeat_index=rep,
                grade_available=grade_available,
            )
            results.append(res)
    return results


# ---------------------------------------------------------------------------
# Stage fault injection suite + matched control
# ---------------------------------------------------------------------------


def _build_default_control_reply_fn(cases: list[dict[str, Any]]) -> Callable[[ReplyRequest], ReplyDraft]:
    by_case = {
        str(c["id"]): str((c.get("offline_mock") or {}).get("reply") or "")
        for c in cases
    }

    def _reply(req: ReplyRequest) -> ReplyDraft:
        return ReplyDraft(
            text=by_case.get(req.case_id, ""),
            status=ReplyStatus.COMPLETE,
            stop_reason="stop",
            input_tokens=max(1, len(req.retrieval_context) // 4 + len(req.ask) // 4),
            output_tokens=20,
            cost_inr=0.0,
            cost_source=CostSource.ZERO_LOCAL,
            latency_ms=1.0,
        )

    return _reply


async def run_fault_injection_suite(
    cases: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run a passing matched control + independent fault injections across all 6+1 stages."""
    if cases is None:
        suite = load_locked_suite()
        target_case = next(c for c in suite["cases"] if c["id"] == "kelir-v3-02")
    else:
        target_case = cases[0]

    writer_factory = lambda: make_fixture_writer([target_case], writer_name="fault_mock_writer")
    reply_fn = _build_default_control_reply_fn([target_case])

    control = await run_synthetic_case(
        target_case,
        engine=EvalMemoryEngine(name="fault_control_engine"),
        writer=writer_factory(),
        reply_fn=reply_fn,
    )

    fault_reports: dict[str, dict[str, Any]] = {}
    all_detected = control.final_pass is True and control.first_failure_stage is None

    for stage in FAULT_STAGES:
        res = await run_synthetic_case(
            target_case,
            engine=EvalMemoryEngine(name="fault_control_engine"),
            writer=writer_factory(),
            reply_fn=reply_fn,
            fault=FaultConfig(stage=stage, detail=f"injected_{stage}_failure"),
        )
        detected = res.first_failure_stage == stage
        if stage == "transport":
            detected = detected and res.transport_error is True and res.model_quality_error is False
        if stage == "validator":
            detected = detected and res.blocked is True and res.delivered is False and res.final_pass is False
        if res.final_pass is True:
            detected = False
        all_detected = all_detected and detected
        fault_reports[stage] = {
            "expected_first_failure": stage,
            "observed_first_failure": res.first_failure_stage,
            "detected": detected,
            "downstream_effects": res.downstream_effects,
            "transport_error": res.transport_error,
            "model_quality_error": res.model_quality_error,
            "blocked": res.blocked,
            "delivered": res.delivered,
            "final_pass": res.final_pass,
            "result": res,
        }

    return {
        "case_id": target_case["id"],
        "control": {
            "passed": control.final_pass is True,
            "first_failure_stage": control.first_failure_stage,
            "delivered": control.delivered,
            "result": control,
        },
        "faults": fault_reports,
        "all_detected": all_detected,
    }


# ---------------------------------------------------------------------------
# Engine × Writer comparison matrix
# ---------------------------------------------------------------------------


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return ordered[int(k)]
    return ordered[f] + (ordered[c] - ordered[f]) * (k - f)


def _summarize_group(rows: list[CaseEvalResult]) -> dict[str, Any]:
    total = len(rows)
    graded_rows = [r for r in rows if not r.ungraded and r.final_pass is not None]
    ungraded_count = sum(1 for r in rows if r.ungraded or r.final_pass is None)
    raw_passed = sum(1 for r in rows if r.raw_pass is True)
    repaired_count = sum(1 for r in rows if r.repaired)
    blocked_count = sum(1 for r in rows if r.blocked)
    delivered_passed = sum(1 for r in rows if r.delivered and r.final_pass is True)
    final_passed = sum(1 for r in graded_rows if r.final_pass is True)
    latencies = [r.latency_ms for r in rows]
    total_cost = sum(r.cost_inr for r in rows)
    cost_per_1k = (total_cost / total * 1000.0) if total else 0.0
    denom = len(graded_rows)
    pass_rate = (final_passed / denom) if denom else None
    return {
        "cases": total,
        "graded": denom,
        "ungraded": ungraded_count,
        "raw_passed": raw_passed,
        "repaired_count": repaired_count,
        "blocked_count": blocked_count,
        "delivered_passed": delivered_passed,
        "final_passed": final_passed,
        "final_pass_rate": round(pass_rate, 4) if pass_rate is not None else None,
        "missed_facts": sum(len(r.missed_facts) for r in rows),
        "invented_facts": sum(len(r.invented_facts) for r in rows),
        "attribution_errors": sum(len(r.attribution_errors) for r in rows),
        "ambiguity_count": sum(1 for r in rows if r.ambiguity_flag),
        "bypassed_cases": sum(1 for r in rows if r.bypassed_stages),
        "retries": sum(r.retries for r in rows),
        "failed_attempts": sum(r.failed_attempts for r in rows),
        "transport_errors": sum(1 for r in rows if r.transport_error),
        "model_quality_errors": sum(1 for r in rows if r.model_quality_error),
        "mean_latency_ms": round(sum(latencies) / total, 3) if total else 0.0,
        "p95_latency_ms": round(_percentile(latencies, 95), 3) if latencies else 0.0,
        "total_cost_inr": round(total_cost, 7),
        "cost_per_1000_turns_inr": round(cost_per_1k, 4),
        "runs_count": len({r.repeat_index for r in rows}),
        "cost_sources": sorted({r.cost_source for r in rows}),
    }


def build_comparison_matrix(
    results: list[CaseEvalResult],
    *,
    baseline: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Build an Engine × Writer comparison matrix holding test settings constant."""
    grouped: dict[tuple[str, str], list[CaseEvalResult]] = defaultdict(list)
    for r in results:
        grouped[(r.engine_name, r.writer_name)].append(r)

    keys = sorted(grouped.keys())
    if not keys:
        return {
            "baseline": None,
            "constants": {},
            "drift_warnings": [],
            "rows": [],
        }

    # Check controlled constants across all compared configurations.
    chronologies = {r.probe_time for r in results}
    case_sets = {tuple(sorted({r.case_id for r in grouped[k]})) for k in keys}
    budgets = {r.retrieval_token_budget for r in results}
    reply_tags = {r.reply_config_tag for r in results}
    scoring_versions = {r.scoring_version for r in results}

    drift_warnings: list[str] = []
    if len(case_sets) > 1:
        drift_warnings.append("case_set_differs_across_configs")
    if len(budgets) > 1:
        drift_warnings.append(f"retrieval_token_budget_differs:{sorted(budgets)}")
    if len(reply_tags) > 1:
        drift_warnings.append(f"reply_config_tag_differs:{sorted(reply_tags)}")
    if len(scoring_versions) > 1:
        drift_warnings.append(f"scoring_version_differs:{sorted(scoring_versions)}")

    base_key = baseline if baseline in grouped else keys[0]
    base_summary = _summarize_group(grouped[base_key])
    base_rate = base_summary["final_pass_rate"]

    matrix_rows: list[dict[str, Any]] = []
    for eng, wrt in keys:
        g_rows = grouped[(eng, wrt)]
        summary = _summarize_group(g_rows)
        cur_rate = summary["final_pass_rate"]
        delta = (
            round(cur_rate - base_rate, 4)
            if (cur_rate is not None and base_rate is not None)
            else None
        )
        by_client: dict[str, dict[str, Any]] = {}
        client_buckets: dict[str, list[CaseEvalResult]] = defaultdict(list)
        for r in g_rows:
            client_buckets[r.target_client].append(r)
        for client, c_rows in sorted(client_buckets.items()):
            by_client[client] = _summarize_group(c_rows)

        matrix_rows.append({
            "engine_name": eng,
            "writer_name": wrt,
            "is_baseline": (eng, wrt) == base_key,
            "score_delta_vs_baseline": delta,
            **summary,
            "by_client": by_client,
        })

    return {
        "baseline": {"engine_name": base_key[0], "writer_name": base_key[1]},
        "constants": {
            "chronology_constant": len(chronologies) <= len({r.case_id for r in results}),
            "case_set_constant": len(case_sets) == 1,
            "retrieval_budget_constant": len(budgets) == 1,
            "reply_setup_constant": len(reply_tags) == 1,
            "scoring_version_constant": len(scoring_versions) == 1,
        },
        "drift_warnings": drift_warnings,
        "rows": matrix_rows,
    }


# ---------------------------------------------------------------------------
# Sanitized exporters (Markdown, CSV, private evidence)
# ---------------------------------------------------------------------------

CSV_COLUMNS: tuple[str, ...] = (
    "case_id",
    "target_client",
    "engine_name",
    "writer_name",
    "repeat_index",
    "split",
    "language",
    "category",
    "raw_pass",
    "repaired",
    "blocked",
    "blocked_reasons",
    "delivered",
    "final_pass",
    "ungraded",
    "ambiguity_flag",
    "transport_error",
    "model_quality_error",
    "first_failure_stage",
    "downstream_effects",
    "bypassed_stages",
    "missed_facts_count",
    "invented_facts_count",
    "attribution_errors_count",
    "leak_flags",
    "retrieval_evidence_ids",
    "retries",
    "failed_attempts",
    "latency_ms",
    "input_tokens",
    "output_tokens",
    "cost_inr",
    "cost_source",
    "prompt_hash",
    "scope_hash",
    "fault_injected",
)


def verify_no_leak(text: str, forbidden_substrings: list[str]) -> list[str]:
    """Return list of forbidden substrings found in an exported report."""
    low = (text or "").casefold()
    return [s for s in forbidden_substrings if s and len(s) >= 8 and s.casefold() in low]


def export_csv(
    results: list[CaseEvalResult],
    output_path: Path | str | None = None,
) -> str:
    """Export sanitized per-case evaluation rows as CSV (no raw private text or expected answers)."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(CSV_COLUMNS))
    writer.writeheader()
    for res in results:
        d = res.to_sanitized_dict()
        row = {
            col: (";".join(str(x) for x in d[col]) if isinstance(d.get(col), list) else d.get(col, ""))
            for col in CSV_COLUMNS
        }
        writer.writerow(row)
    csv_text = buf.getvalue()
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(csv_text, encoding="utf-8")
    return csv_text


def export_markdown(
    *,
    title: str = "Anril Memory V3 · Offline Evaluation Report",
    results: list[CaseEvalResult] | None = None,
    matrix: dict[str, Any] | None = None,
    replay: dict[str, Any] | None = None,
    fault_report: dict[str, Any] | None = None,
    cost_assumptions: str = "Offline mock run (₹0.00 external spend; zero live network calls).",
    uncertainties: list[str] | None = None,
    output_path: Path | str | None = None,
) -> str:
    """Render a sanitized Markdown report safe to share (zero raw private text or expected answers)."""
    lines: list[str] = [f"# {title}", ""]

    if results is not None:
        s = _summarize_group(results)
        lines.extend([
            "## Summary",
            "",
            "| Metric | Value |",
            "|---|---:|",
            f"| Total cases | {s['cases']} |",
            f"| Graded / Ungraded | {s['graded']} / {s['ungraded']} |",
            f"| Raw pass | {s['raw_passed']}/{s['cases']} |",
            f"| Repaired | {s['repaired_count']} |",
            f"| Blocked | {s['blocked_count']} |",
            f"| Delivered & passed | {s['delivered_passed']}/{s['graded']} |",
            f"| Missed / Invented facts | {s['missed_facts']} / {s['invented_facts']} |",
            f"| Attribution errors | {s['attribution_errors']} |",
            f"| Transport / Model-quality errors | {s['transport_errors']} / {s['model_quality_errors']} |",
            f"| Retries / Failed attempts | {s['retries']} / {s['failed_attempts']} |",
            f"| Ambiguity-flagged / Bypassed | {s['ambiguity_count']} / {s['bypassed_cases']} |",
            f"| Latency (mean / p95) | {s['mean_latency_ms']} ms / {s['p95_latency_ms']} ms |",
            f"| Cost (total / per 1,000 turns) | ₹{s['total_cost_inr']:.4f} / ₹{s['cost_per_1000_turns_inr']:.4f} |",
            "",
            "## Retrieval Evidence IDs (Sanitized)",
            "",
            "| Case | Client | First Failure | Delivered | Pass | Evidence IDs |",
            "|---|---|---|---|---|---|",
        ])
        for r in results:
            eids = ", ".join(r.retrieval_evidence_ids[:6]) if r.retrieval_evidence_ids else "-"
            pass_label = "ungraded" if r.ungraded else ("pass" if r.final_pass else "fail")
            lines.append(
                f"| {r.case_id} | {r.target_client} | {r.first_failure_stage or 'none'} "
                f"| {r.delivered} | {pass_label} | {eids} |"
            )
        lines.append("")

    if matrix is not None and matrix.get("rows"):
        lines.extend([
            "## Engine × Writer Comparison Matrix",
            "",
            f"Constants held: `{json.dumps(matrix['constants'])}`",
        ])
        if matrix.get("drift_warnings"):
            lines.append(f"Drift warnings: `{'; '.join(matrix['drift_warnings'])}`")
        lines.extend([
            "",
            "| Engine | Writer | Runs | Pass (Graded) | Delta | Missed | Invented | Attr Err | Mean ms | INR | INR/1k |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in matrix["rows"]:
            rate_str = f"{row['final_passed']}/{row['graded']}"
            delta_str = "baseline" if row["is_baseline"] else (
                f"{row['score_delta_vs_baseline']:+.4f}" if row["score_delta_vs_baseline"] is not None else "n/a"
            )
            lines.append(
                f"| {row['engine_name']} | {row['writer_name']} | {row['runs_count']} | {rate_str} "
                f"| {delta_str} | {row['missed_facts']} | {row['invented_facts']} "
                f"| {row['attribution_errors']} | {row['mean_latency_ms']} "
                f"| {row['total_cost_inr']:.4f} | {row['cost_per_1000_turns_inr']:.4f} |"
            )
        lines.append("")

    if replay is not None:
        lines.extend(["## Saved Ledger Replay", ""])
        if replay.get("status") != "ok":
            lines.append(f"- Status: `{replay.get('status')}` — {replay.get('message', 'missing evidence')}")
        else:
            o51 = replay["original_51"]
            cost = replay["cost"]
            lines.extend([
                f"- Model: `{replay.get('model')}`",
                f"- Ledger rows: {replay['total_ledger_rows']} (ok API replies: {replay['ok_api_replies']}, "
                f"duplicates excluded: {replay['duplicate_rows_excluded']}, "
                f"failed/timeout attempts excluded from answers: {replay['failed_attempts_count']}, "
                f"retries: {replay['retries_count']})",
                f"- Original 51: raw {o51['raw']['passed']}/{o51['denominator']}, "
                f"repaired {o51['repaired']['passed']}/{o51['denominator']}, "
                f"blocked {o51['blocked']['count']}, "
                f"delivered {o51['delivered']['passed']}/{o51['denominator']}, "
                f"clarification accepted {o51['ambiguity']['clarification_accepted_passed']}/{o51['denominator']}",
                f"- Metered cost: ₹{cost['metered_inr']:.7f} | Timeout reservation: ₹{cost['timeout_reserved_inr']:.7f} "
                f"| Conservative total: ₹{cost['conservative_total_inr']:.7f}",
            ])
        lines.append("")

    if fault_report is not None:
        ctrl = fault_report["control"]
        lines.extend([
            "## Stage Fault Injection Verification",
            "",
            f"- Matched control (`{fault_report['case_id']}`): passed={ctrl['passed']}, "
            f"first_failure={ctrl['first_failure_stage'] or 'none'}, delivered={ctrl['delivered']}",
            f"- All faults detected cleanly: `{fault_report['all_detected']}`",
            "",
            "| Injected Stage | Observed First Failure | Detected | Transport Err | Model Quality Err | Delivered | Pass | Downstream Effects |",
            "|---|---|---|---|---|---|---|---|",
        ])
        for st, info in fault_report["faults"].items():
            ds = ", ".join(info["downstream_effects"]) if info["downstream_effects"] else "-"
            lines.append(
                f"| {st} | {info['observed_first_failure']} | {info['detected']} "
                f"| {info['transport_error']} | {info['model_quality_error']} "
                f"| {info['delivered']} | {info['final_pass']} | {ds} |"
            )
        lines.append("")

    unc = uncertainties or [
        "Offline evaluation uses deterministic fake/mock adapters and does not measure live LLM quality.",
        "Saved Phase 2 replay reproduces historical artifacts without re-running paid judges.",
    ]
    lines.extend([
        "## Cost Assumptions",
        "",
        f"- {cost_assumptions}",
        "",
        "## Remaining Uncertainty",
        "",
        *[f"- {item}" for item in unc],
        "",
    ])

    md = "\n".join(lines)
    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
    return md


def write_private_evidence(
    results: list[CaseEvalResult],
    private_path: Path | str,
) -> Path:
    """Write detailed local-only evidence JSON with restrictive `0o600` permissions."""
    out = Path(private_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = [
        {
            **r.to_sanitized_dict(),
            "private_evidence": r.private_evidence,
            "missed_facts": r.missed_facts,
            "invented_facts": r.invented_facts,
            "attribution_errors": r.attribution_errors,
        }
        for r in results
    ]
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(out, 0o600)
    return out


# ---------------------------------------------------------------------------
# Simple offline CLI entrypoint
# ---------------------------------------------------------------------------


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Anril memory_v3 offline evaluation harness (₹0, network-blocked).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_replay = sub.add_parser("replay", help="Replay saved Phase 2 ledger read-only.")
    p_replay.add_argument("--ledger", type=Path, default=DEFAULT_OWNER77_LEDGER_PATH)
    p_replay.add_argument("--md-out", type=Path, default=None)

    p_fault = sub.add_parser("faults", help="Run 7-stage fault injection suite + matched control.")
    p_fault.add_argument("--md-out", type=Path, default=None)

    p_synth = sub.add_parser("synthetic", help="Run locked unseen_v3 fixture suite with offline mocks.")
    p_synth.add_argument("--fixture", type=Path, default=DEFAULT_UNSEEN_V3_PATH)
    p_synth.add_argument("--repeats", type=int, default=1)
    p_synth.add_argument("--md-out", type=Path, default=None)
    p_synth.add_argument("--csv-out", type=Path, default=None)
    p_synth.add_argument("--private-out", type=Path, default=None)

    args = parser.parse_args()
    with block_network():
        if args.cmd == "replay":
            rep = replay_saved_ledger(args.ledger)
            md = export_markdown(replay=rep, output_path=args.md_out)
            print(md)
        elif args.cmd == "faults":
            fr = asyncio.run(run_fault_injection_suite())
            md = export_markdown(fault_report=fr, output_path=args.md_out)
            print(md)
        elif args.cmd == "synthetic":
            suite = load_locked_suite(args.fixture)
            cases = suite["cases"]
            results = asyncio.run(
                run_suite(
                    cases,
                    engine_factory=lambda: EvalMemoryEngine(name="eval_memory_v3"),
                    writer_factory=lambda: make_fixture_writer(cases),
                    reply_fn=_build_default_control_reply_fn(cases),
                    repeats=args.repeats,
                )
            )
            matrix = build_comparison_matrix(results)
            if args.csv_out:
                export_csv(results, args.csv_out)
            if args.private_out:
                write_private_evidence(results, args.private_out)
            md = export_markdown(results=results, matrix=matrix, output_path=args.md_out)
            print(md)


if __name__ == "__main__":
    main()
