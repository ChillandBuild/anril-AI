"""Non-invasive 7-stage tracer and leakage/isolation checks for the unified eval harness.

All hooks live purely inside the eval process (using ContextVars and temporary wrappers restored
in `finally`). Zero production files are modified.
"""
from __future__ import annotations

import contextvars
import re
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from evals.companion_memory.unified_schema import LeakChecks, StageResult, empty_stages

# Active StageTrace bound to the current asyncio task / test.
CURRENT_TRACE: contextvars.ContextVar["StageTrace | None"] = contextvars.ContextVar("eval_stage_trace", default=None)

_WORD_RE = re.compile(r"[0-9a-zA-Z\u0B80-\u0BFF]+")


class StageTrace:
    """Collects raw evidence for all 7 stages during one case run."""

    def __init__(self, case_id: str):
        self.case_id = case_id
        self.stages: dict[str, StageResult] = empty_stages(status="unknown", evidence="not captured")
        self.extracted_ops: list[dict[str, Any]] = []
        self.validation_events: list[dict[str, Any]] = []
        self.storage_snapshot: dict[str, Any] = {}
        self.retrieval_candidates: list[dict[str, Any]] = []
        self.retrieval_hits: list[dict[str, Any]] = []
        self.prompt_text: str = ""
        self.dropped_facts: list[str] = []
        self.drafts: list[str] = []
        self.triggered_rules: list[str] = []
        self.filter_diffs: list[dict[str, str]] = []
        self.calls: list[dict[str, Any]] = []
        self.retries: int = 0
        self.bg_failures: int = 0
        self.leak_checks: LeakChecks = LeakChecks()

    def set_stage(self, name: str, status: str, evidence: str = "", **details: Any) -> None:
        self.stages[name] = StageResult(status=status, evidence=evidence, details=details)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def check_future_leakage(messages: list[dict[str, Any]], probe_time: str | None) -> tuple[bool | None, list[str]]:
    """Return `(leaked, bad_message_ids)` with tri-state semantics:
    - `(True, ids)`  if any message has `created_at >= probe_time`
    - `(None, ids)`  if `probe_time` is missing/unparseable or any message lacks a valid timestamp
    - `(False, [])`  only when `probe_time` and every message timestamp were verified `< probe_time`
    """
    cutoff = _parse_iso(probe_time)
    if cutoff is None:
        return None, ["missing_or_invalid_probe_time"]
    bad_future: list[str] = []
    bad_unknown: list[str] = []
    for idx, msg in enumerate(messages):
        ts = _parse_iso(msg.get("created_at"))
        mid = str(msg.get("id") or f"idx:{idx}")
        if ts is None:
            bad_unknown.append(mid)
            continue
        if ts >= cutoff:
            bad_future.append(mid)
    if bad_future:
        return True, bad_future
    if bad_unknown:
        return None, bad_unknown
    return False, []


def _tokens(text: str) -> set[str]:
    return {w.casefold() for w in _WORD_RE.findall(text or "") if len(w) >= 4}


def check_expected_in_prompt(
    prompt_text: str,
    expect: str,
    *,
    prohibited_claims: list[str] = (),
) -> tuple[bool, dict[str, Any]]:
    """Detect whether the grading rubric (`expect`) leaked into the model prompt.

    Flags either a long verbatim substring (>= 40 chars) or >= 80% token overlap with a
    distinctive rubric (>= 8 meaningful tokens). Never uses short generic words alone.
    """
    norm_prompt = re.sub(r"\s+", " ", (prompt_text or "").casefold()).strip()
    norm_expect = re.sub(r"\s+", " ", (expect or "").casefold()).strip()
    if not norm_prompt or not norm_expect:
        return False, {}

    if len(norm_expect) >= 40 and norm_expect in norm_prompt:
        return True, {"reason": "verbatim_expect_in_prompt"}

    exp_tokens = _tokens(norm_expect)
    if len(exp_tokens) >= 8:
        overlap = exp_tokens & _tokens(norm_prompt)
        ratio = len(overlap) / len(exp_tokens)
        if ratio >= 0.8:
            return True, {"reason": "high_rubric_overlap", "ratio": round(ratio, 3)}

    return False, {}


def check_storage_isolation(
    all_facts: list[dict[str, Any]],
    *,
    tenant_id: str,
    companion_id: str,
    end_user_id: str,
    memory_scope: str = "character",
    deleted_ids: set[str] | frozenset[str] = frozenset(),
    deleted_texts: set[str] | frozenset[str] = frozenset(),
    visible_facts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Audit facts for cross-business, cross-user, agent-scope leaks, duplicates, and resurfaced deletions."""
    rows = visible_facts if visible_facts is not None else all_facts
    cross_tenant: list[str] = []
    cross_user: list[str] = []
    scope_leaks: list[str] = []
    deleted_resurfaced: list[str] = []
    active_slots: dict[tuple[str, str], list[str]] = {}

    del_norms = {t.casefold().strip() for t in deleted_texts if t and t.strip()}

    for fact in rows:
        fid = str(fact.get("id") or fact.get("text", "")[:24])
        if not fact.get("tenant_id") or fact.get("tenant_id") != tenant_id:
            cross_tenant.append(fid)
        if not fact.get("end_user_id") or fact.get("end_user_id") != end_user_id:
            cross_user.append(fid)
        if (
            memory_scope == "character"
            and fact.get("companion_id")
            and fact.get("companion_id") != companion_id
        ):
            scope_leaks.append(fid)
        if fact.get("id") in deleted_ids and fact.get("status", "active") == "active":
            deleted_resurfaced.append(fid)
        elif (fact.get("text") or "").casefold().strip() in del_norms and fact.get("status", "active") == "active":
            deleted_resurfaced.append(fid)
        if fact.get("slot") and fact.get("status", "active") == "active":
            key = (str(fact.get("engine") or "card"), str(fact["slot"]))
            active_slots.setdefault(key, []).append(fid)

    duplicate_slots = {f"{eng}:{slot}": ids for (eng, slot), ids in active_slots.items() if len(ids) > 1}
    return {
        "cross_tenant": cross_tenant,
        "cross_user": cross_user,
        "scope_leaks": scope_leaks,
        "deleted_resurfaced": deleted_resurfaced,
        "duplicate_slots": duplicate_slots,
        "has_isolation_violation": bool(cross_tenant or cross_user or scope_leaks),
        "has_deletion_violation": bool(deleted_resurfaced),
    }


def classify_validation_reason(
    op: dict[str, Any],
    *,
    valid_sections: frozenset[str] | set[str],
    max_text: int = 300,
    is_sensitive: bool = False,
    quote_found: bool = True,
    bad_ref: bool = False,
    dup_ref: bool = False,
    chart_fact: bool = False,
    delete_non_preference: bool = False,
    late_guard: bool = False,
    detail_dropped: bool = False,
    end_vetoed: bool = False,
) -> str:
    """Return a stable validation/policy reason code without modifying production validators."""
    if late_guard:
        return "late_guard"
    if end_vetoed:
        return "end_vetoed_keep"
    if detail_dropped:
        return "detail_dropped_downgraded"
    if op.get("op") == "delete" and delete_non_preference:
        return "delete_non_preference"
    if op.get("section") and op["section"] not in valid_sections:
        return "bad_section"
    if bad_ref:
        return "bad_ref"
    if dup_ref:
        return "dup_ref"
    if chart_fact:
        return "chart_fact"
    text = str(op.get("text") or "")
    if len(text) > max_text:
        return "too_long"
    if is_sensitive:
        return "sensitive_secret"
    if not op.get("quote"):
        return "missing_quote"
    if not quote_found:
        return "quote_not_in_user_msg"
    return "ok"


def _summarize_validation(events: list[dict[str, Any]]) -> StageResult:
    if not events:
        return StageResult(status="unknown", evidence="no validation events captured")
    rejected = [e for e in events if not e.get("accepted", True)]
    if rejected:
        reasons = sorted({str(e.get("reason") or "rejected") for e in rejected})
        has_unexpected = any(e.get("expected_reject") is False for e in rejected)
        all_expected = all(e.get("expected_reject") is True for e in rejected)
        status = "fail" if has_unexpected else ("pass" if all_expected else "unknown")
        return StageResult(
            status=status,
            evidence=f"accepted={len(events) - len(rejected)}, rejected={len(rejected)} ({', '.join(reasons)})",
            details={"accepted": len(events) - len(rejected), "rejected": len(rejected), "reasons": reasons},
        )
    return StageResult(
        status="pass",
        evidence=f"accepted={len(events)}, rejected=0",
        details={"accepted": len(events), "rejected": 0},
    )


@contextmanager
def block_live_io():
    """Fail immediately if offline evaluation attempts a live HTTP request (httpx or urllib)."""
    import urllib.request

    import httpx

    orig_async_send = httpx.AsyncClient.send
    orig_sync_send = httpx.Client.send
    orig_urlopen = urllib.request.urlopen

    async def _blocked_async(self, request, *args, **kwargs):
        raise RuntimeError(f"Live network call blocked in offline mode: {request.method} {request.url}")

    def _blocked_sync(self, request, *args, **kwargs):
        raise RuntimeError(f"Live network call blocked in offline mode: {request.method} {request.url}")

    def _blocked_urlopen(url, *args, **kwargs):
        raise RuntimeError(f"Live network call blocked in offline mode: urllib {url}")

    httpx.AsyncClient.send = _blocked_async  # type: ignore[method-assign]
    httpx.Client.send = _blocked_sync  # type: ignore[method-assign]
    urllib.request.urlopen = _blocked_urlopen  # type: ignore[assignment]
    try:
        yield
    finally:
        httpx.AsyncClient.send = orig_async_send  # type: ignore[method-assign]
        httpx.Client.send = orig_sync_send  # type: ignore[method-assign]
        urllib.request.urlopen = orig_urlopen  # type: ignore[assignment]


@contextmanager
def capture_stage_trace(case_id: str, *, patch_runtime: bool = False):
    """Bind a StageTrace to the current context, optionally wrapping runtime boundaries read-only.

    When `patch_runtime=True`, wraps `memory_card.validate_ops`, `memory_search.search`,
    `prompt.build_messages`, `friend_guard.problems`, and `engine._friend_finish` ONLY for the
    duration of this context, restoring every attribute in `finally`.
    """
    trace = StageTrace(case_id)
    token = CURRENT_TRACE.set(trace)
    restores: list[tuple[Any, str, Any]] = []

    def _wrap(mod: Any, attr: str, factory) -> None:
        if not hasattr(mod, attr):
            return
        orig = getattr(mod, attr)
        restores.append((mod, attr, orig))
        setattr(mod, attr, factory(orig))

    try:
        if patch_runtime:
            from app.companion import engine, friend_guard, memory_card, memory_search, prompt

            def _validate_wrap(orig):
                def _inner(ops, refs, new_messages, *args, **kwargs):
                    kept, dropped, unquoted = orig(ops, refs, new_messages, *args, **kwargs)
                    active = CURRENT_TRACE.get()
                    if active is not None:
                        active.validation_events.append({
                            "op_count": len(ops or []),
                            "kept": len(kept),
                            "dropped": dropped,
                            "unquoted": unquoted,
                            "accepted": dropped == 0 and unquoted == 0,
                            "reason": "unquoted" if unquoted else ("dropped" if dropped else "ok"),
                        })
                        active.stages["validation"] = _summarize_validation(active.validation_events)
                    return kept, dropped, unquoted
                return _inner

            def _search_wrap(orig):
                async def _inner(*args, **kwargs):
                    res = await orig(*args, **kwargs)
                    active = CURRENT_TRACE.get()
                    if active is not None and isinstance(res, list):
                        active.retrieval_hits.extend(res)
                    return res
                return _inner

            def _build_wrap(orig):
                def _inner(*args, **kwargs):
                    msgs = orig(*args, **kwargs)
                    active = CURRENT_TRACE.get()
                    if active is not None and msgs:
                        active.prompt_text = "\n".join(str(m.get("content") or "") for m in msgs)
                    return msgs
                return _inner

            def _fg_problems_wrap(orig):
                def _inner(*args, **kwargs):
                    probs = orig(*args, **kwargs)
                    active = CURRENT_TRACE.get()
                    if active is not None and probs:
                        active.triggered_rules.extend(str(p) for p in probs)
                    return probs
                return _inner

            def _ff_wrap(orig):
                def _inner(text, *args, **kwargs):
                    out = orig(text, *args, **kwargs)
                    active = CURRENT_TRACE.get()
                    if active is not None and out != text:
                        active.filter_diffs.append({"rule": "_friend_finish", "before": text, "after": out})
                        if "_friend_finish" not in active.triggered_rules:
                            active.triggered_rules.append("_friend_finish")
                    return out
                return _inner

            _wrap(memory_card, "validate_ops", _validate_wrap)
            _wrap(memory_search, "search", _search_wrap)
            _wrap(prompt, "build_messages", _build_wrap)
            _wrap(engine, "build_messages", _build_wrap)   # engine.py imports build_messages directly
            _wrap(friend_guard, "problems", _fg_problems_wrap)
            _wrap(engine, "_friend_finish", _ff_wrap)

        yield trace
    finally:
        for mod, attr, orig in reversed(restores):
            setattr(mod, attr, orig)
        CURRENT_TRACE.reset(token)
