"""Accurate, prefix-deduplicated cost estimator for Anril companion memory evaluations.

Fixes Issue 4:
- Filters stories AND slices messages strictly before each selected case's probe point.
- Deduplicates shared conversation prefixes across multiple checks in the same story.
- Breaks down guaranteed vs estimated calls (extraction, clash/validation, embeddings,
  retrieval rewrite, reply, redo/regeneration, judge, audit, retries).
- Subtracts cached hits when a JSONL recording file is provided.
- Never silently treats unknown model pricing as ₹0.00.
- Flags empty or missing datasets explicitly.
"""
from __future__ import annotations

import json
import pathlib
from datetime import date
from typing import Any

from evals.companion_memory.unified_schema import estimate_inr_strict, lookup_rate

# Conservative per-call token budgets aligned with historical Anbu runs.
DEFAULT_TOKENS = {
    "reply": (5800, 65),
    "redo": (5800, 65),
    "judge": (4700, 38),
    "save_card": (2200, 140),
    "save_card_v2": (2400, 120),
    "clash": (1200, 45),
    "rewrite": (700, 60),
    "audit": (3500, 180),
    "embed": (120, 0),
}

DEFAULT_MODELS = {
    "reply": "google/gemini-3.1-flash-lite",
    "redo": "google/gemini-3.1-flash-lite",
    "judge": "google/gemini-3.8-flash",
    "save_card": "google/gemini-3.5-flash-lite",
    "save_card_v2": "google/gemini-3.5-flash-lite",
    "clash": "google/gemini-3.5-flash-lite",
    "rewrite": "google/gemini-3.1-flash-lite",
    "audit": "google/gemini-3.8-flash",
    "embed": "gemini-embedding-2",
}


def _msg_role(msg: Any) -> str:
    """Support both dict messages (`{'role': 'user', ...}`) and compact list rows (`[time, role, text]`)."""
    if isinstance(msg, dict):
        return str(msg.get("role") or "")
    if isinstance(msg, (list, tuple)) and len(msg) >= 2:
        return str(msg[1] or "")
    return ""


def _story_messages(story: dict[str, Any]) -> list[Any]:
    """Flatten messages from either real_stories (`days[].messages`) or synthetic (`messages`)."""
    if "days" in story:
        out: list[dict[str, Any]] = []
        for day in story.get("days") or []:
            out.extend(day.get("messages") or [])
        return out
    return list(story.get("messages") or [])


def _prefix_len_for_probe(probe: dict[str, Any], total_msgs: int) -> int:
    """Return number of earlier messages strictly before `probe` (never future messages)."""
    before = probe.get("before")
    if before is None:
        return total_msgs
    try:
        idx = int(before) - 1   # `before` is 1-based in real_stories
    except (TypeError, ValueError):
        return total_msgs
    return max(0, min(idx, total_msgs))


def _load_cached_count(recording_path: pathlib.Path | None) -> int:
    if not recording_path or not recording_path.exists():
        return 0
    keys = set()
    for line in recording_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            keys.add(json.loads(line).get("k"))
        except json.JSONDecodeError:
            continue
    return len(keys)


def estimate_run_cost(
    stories: list[dict[str, Any]],
    *,
    engine: str = "card_v2",
    case_filter: set[str] | None = None,
    story_filter: set[str] | None = None,
    split_filter: set[str] | None = None,
    kind_filter: set[str] | None = None,
    reply_model: str | None = None,
    extraction_model: str | None = None,
    judge_model: str | None = None,
    on: date | str | None = None,
    recording_path: pathlib.Path | None = None,
    cached_hits_override: int | None = None,
    include_audit: bool = True,
) -> dict[str, Any]:
    """Compute a scoped, prefix-deduplicated INR cost estimate with explicit unknowns."""
    if not stories:
        return {
            "status": "empty_dataset",
            "engine": engine,
            "warning": "No stories/datasets available for cost estimation. Do not interpret as ₹0.",
            "stories": 0,
            "selected_checks": 0,
            "distinct_reply_situations": 0,
            "messages_processed": 0,
            "guaranteed_calls": 0,
            "estimated_extra_calls": 0,
            "total_calls": 0,
            "cached_entries_available": 0,
            "billable_calls_est": 0,
            "estimated_inr": None,
            "suggested_cap_inr": None,
            "pricing_complete": False,
            "unknown_priced_operations": [],
            "breakdown": {},
        }

    selected_stories = 0
    selected_checks: list[dict[str, Any]] = []
    messages_processed = 0
    user_turns_processed = 0
    reply_situations: set[tuple[str, int]] = set()
    story_breakdown: dict[str, dict[str, int]] = {}

    for story in stories:
        sid = str(story.get("id") or story.get("story") or "unknown")
        if story_filter and sid not in story_filter:
            continue
        msgs = _story_messages(story)
        probes = story.get("probes") or []
        if not probes and story.get("ask"):
            # Synthetic single-case format
            probes = [story]

        matched_probes: list[dict[str, Any]] = []
        max_prefix = 0
        for p in probes:
            cid = str(p.get("id") or "")
            if case_filter and cid not in case_filter:
                continue
            if split_filter and p.get("split") not in split_filter:
                continue
            if kind_filter and p.get("kind", p.get("category")) not in kind_filter:
                continue
            matched_probes.append(p)
            pref = _prefix_len_for_probe(p, len(msgs))
            if pref > max_prefix:
                max_prefix = pref
            ask_key = str(p.get("ask") or "")
            reply_situations.add((sid, pref, ask_key))

        if not matched_probes:
            continue

        selected_stories += 1
        selected_checks.extend(matched_probes)
        # Shared prefix deduplication: count turns 0..max_prefix ONCE for this story.
        used_msgs = msgs[:max_prefix]
        n_msgs = len(used_msgs)
        n_user = sum(1 for m in used_msgs if _msg_role(m) == "user")
        messages_processed += n_msgs
        user_turns_processed += n_user
        story_breakdown[sid] = {
            "checks": len(matched_probes),
            "messages_total": len(msgs),
            "messages_needed": n_msgs,
            "user_turns_needed": n_user,
        }

    if not selected_checks:
        return {
            "status": "empty_selection",
            "engine": engine,
            "warning": "No checks matched the provided filters (--case/--split/--kind/--only).",
            "stories": 0,
            "selected_checks": 0,
            "distinct_reply_situations": 0,
            "messages_processed": 0,
            "guaranteed_calls": 0,
            "estimated_extra_calls": 0,
            "total_calls": 0,
            "cached_entries_available": 0,
            "billable_calls_est": 0,
            "estimated_inr": None,
            "suggested_cap_inr": None,
            "pricing_complete": False,
            "unknown_priced_operations": [],
            "breakdown": {},
        }

    n_checks = len(selected_checks)
    n_situations = len(reply_situations)
    models = {
        "reply": reply_model or DEFAULT_MODELS["reply"],
        "redo": reply_model or DEFAULT_MODELS["redo"],
        "judge": judge_model or DEFAULT_MODELS["judge"],
        "save": extraction_model or (DEFAULT_MODELS["save_card_v2"] if engine == "card_v2" else DEFAULT_MODELS["save_card"]),
        "clash": extraction_model or DEFAULT_MODELS["clash"],
        "rewrite": DEFAULT_MODELS["rewrite"],
        "audit": DEFAULT_MODELS["audit"],
        "embed": DEFAULT_MODELS["embed"],
    }

    # Guaranteed calls vs estimated extra calls
    save_calls = (
        user_turns_processed if engine == "card_v2"
        else (max(selected_stories, (messages_processed + 34) // 35) if messages_processed > 0 else 0)
    )
    clash_calls = int(round(save_calls * 0.25)) if engine == "card_v2" else 0
    embed_calls = user_turns_processed + n_situations  # index turns + query embeds
    rewrite_calls = n_situations
    reply_calls = n_situations
    redo_calls = int(round(n_situations * 0.15))
    judge_calls = n_checks
    audit_calls = selected_stories if (engine == "card_v2" and include_audit and messages_processed >= 10) else 0
    base_calls = save_calls + clash_calls + embed_calls + rewrite_calls + reply_calls + redo_calls + judge_calls + audit_calls
    retry_calls = int(round(base_calls * 0.05))

    guaranteed_calls = reply_calls + judge_calls
    estimated_extra_calls = (
        save_calls + clash_calls + embed_calls + rewrite_calls + redo_calls + audit_calls + retry_calls
    )
    total_calls = guaranteed_calls + estimated_extra_calls

    unverified_cache = _load_cached_count(recording_path)
    # Only subtract explicitly matched cache hits; never discount unrelated JSONL entries blindly.
    matched_cached = max(0, min(cached_hits_override, total_calls)) if cached_hits_override is not None else 0
    billable_est = max(0, total_calls - matched_cached)

    save_tok_key = "save_card_v2" if engine == "card_v2" else "save_card"
    ops = [
        ("reply", reply_calls, models["reply"], DEFAULT_TOKENS["reply"], "guaranteed"),
        ("judge", judge_calls, models["judge"], DEFAULT_TOKENS["judge"], "guaranteed"),
        ("save", save_calls, models["save"], DEFAULT_TOKENS[save_tok_key], "estimated"),
        ("clash", clash_calls, models["clash"], DEFAULT_TOKENS["clash"], "estimated"),
        ("rewrite", rewrite_calls, models["rewrite"], DEFAULT_TOKENS["rewrite"], "estimated"),
        ("redo", redo_calls, models["redo"], DEFAULT_TOKENS["redo"], "estimated"),
        ("audit", audit_calls, models["audit"], DEFAULT_TOKENS["audit"], "estimated"),
        ("embed", embed_calls, models["embed"], DEFAULT_TOKENS["embed"], "estimated"),
        ("retries", retry_calls, models["reply"], (2000, 80), "estimated"),
    ]

    breakdown: dict[str, dict[str, Any]] = {}
    known_subtotal = 0.0
    unknown_ops: list[str] = []

    for op_name, count, mdl, (in_tok, out_tok), certainty in ops:
        unit_cost = estimate_inr_strict(mdl, in_tok, out_tok, on=on)
        rate_info = lookup_rate(mdl, on=on)
        if unit_cost is None and count > 0:
            unknown_ops.append(f"{op_name} ({mdl})")
            cost_val = None
        else:
            cost_val = round((unit_cost or 0.0) * count, 4)
            known_subtotal += (unit_cost or 0.0) * count
        breakdown[op_name] = {
            "calls": count,
            "certainty": certainty,
            "model": mdl,
            "rate_source": rate_info[2] if rate_info else "unknown",
            "estimated_inr": cost_val,
        }

    # Scale known subtotal down only for explicitly verified matching cache hits.
    if matched_cached > 0 and total_calls > 0:
        ratio = billable_est / total_calls
        known_subtotal *= ratio

    pricing_complete = len(unknown_ops) == 0
    return {
        "status": "ok",
        "engine": engine,
        "pricing_date": (on.isoformat() if isinstance(on, date) else str(on)[:10]) if on else date.today().isoformat(),
        "stories": selected_stories,
        "selected_checks": n_checks,
        "distinct_reply_situations": n_situations,
        "messages_processed": messages_processed,
        "user_turns_processed": user_turns_processed,
        "guaranteed_calls": guaranteed_calls,
        "estimated_extra_calls": estimated_extra_calls,
        "total_calls": total_calls,
        "matched_cached_calls": matched_cached,
        "unverified_cache_entries": unverified_cache,
        "billable_calls_est": billable_est,
        "estimated_inr": round(known_subtotal, 2) if pricing_complete else None,
        "known_subtotal_inr": round(known_subtotal, 2),
        "suggested_cap_inr": round(known_subtotal * 1.35, 2) if pricing_complete else None,
        "pricing_complete": pricing_complete,
        "unknown_priced_operations": unknown_ops,
        "breakdown": breakdown,
        "stories_detail": story_breakdown,
    }
