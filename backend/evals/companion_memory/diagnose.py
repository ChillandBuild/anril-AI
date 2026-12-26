"""First-failure diagnosis, filter impact analysis, and dynamic paired run comparison.

Pure functions only — no I/O, no API calls. Never infers a pass from a later stage,
never counts provider errors or missing grades as passes, never reports unevaluated leak checks
as zero violations, and computes every comparison denominator dynamically from eligible cases.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from evals.companion_memory.unified_schema import STAGES, CaseRecord, EvalRun

LEAK_FIELDS: tuple[str, ...] = (
    "future_msg",
    "expected_in_prompt",
    "cross_tenant",
    "cross_user",
    "deleted_resurfaced",
)


def determine_filter_effect(
    first_draft_pass: bool | None,
    delivery_pass: bool | None,
    text_changed: bool,
) -> str:
    """Classify the effect of reply filters/rewrites between first draft and delivered reply."""
    if first_draft_pass is None or delivery_pass is None:
        return "unknown"
    if first_draft_pass and not delivery_pass:
        return "hurt"
    if not first_draft_pass and delivery_pass:
        return "helped"
    return "unchanged"


def diagnose_case(record: CaseRecord) -> CaseRecord:
    """Populate `first_failure_stage`, `downstream_failures`, `missing_evidence`, and filter effect."""
    record.ensure_all_stages()

    missing = [s for s in STAGES if record.stages[s].status == "unknown"]
    record.missing_evidence = missing

    # Leak warnings are always surfaced AND quarantine contaminated checks from headline scores.
    has_leak = record.leak_checks.any_failed()
    if has_leak:
        flag_str = ", ".join(record.leak_checks.flags())
        msg = f"leak_check_failed: {flag_str}"
        if msg not in record.warnings:
            record.warnings.append(msg)

    # Provider errors and missing grades are never counted as passes or model failures.
    if record.provider_error:
        record.final_pass = None
        record.first_failure_stage = "provider_error"
        record.downstream_failures = []
        record.draft_vs_final.effect = "unknown"
        if has_leak:
            record.quarantined = True
        return record

    if record.ungraded:
        record.final_pass = None
        record.first_failure_stage = "ungraded"
        record.downstream_failures = []
        record.draft_vs_final.effect = "unknown"
        if has_leak:
            record.quarantined = True
        return record

    failed_stages = [s for s in STAGES if record.stages[s].status == "fail"]
    if failed_stages:
        record.first_failure_stage = failed_stages[0]
        record.downstream_failures = failed_stages[1:]
    else:
        record.first_failure_stage = None
        record.downstream_failures = []

    fd_stage = record.stages["first_draft"].status
    dl_stage = record.stages["delivery"].status
    if record.draft_vs_final.first_draft_pass is None and fd_stage in ("pass", "fail"):
        record.draft_vs_final.first_draft_pass = fd_stage == "pass"
    if record.draft_vs_final.final_pass is None and dl_stage in ("pass", "fail"):
        record.draft_vs_final.final_pass = dl_stage == "pass"
    if record.final_pass is None and dl_stage in ("pass", "fail"):
        record.final_pass = dl_stage == "pass"

    record.draft_vs_final.effect = determine_filter_effect(
        record.draft_vs_final.first_draft_pass,
        record.draft_vs_final.final_pass,
        record.draft_vs_final.text_changed,
    )

    if has_leak:
        if record.raw_pass is None and record.final_pass is not None:
            record.raw_pass = record.final_pass
        record.quarantined = True
        record.final_pass = None
        if record.first_failure_stage is None:
            record.first_failure_stage = f"leak:{record.leak_checks.flags()[0]}"
    return record


def diagnose_run(run: EvalRun) -> EvalRun:
    for rec in run.cases:
        diagnose_case(rec)
    return run


def summarize_leaks(records: list[CaseRecord]) -> dict[str, dict[str, int]]:
    """Tri-state leak counts: `violated` (True), `clean` (False), `unknown` (None)."""
    out: dict[str, dict[str, int]] = {}
    for field_name in LEAK_FIELDS:
        violated = clean = unknown = 0
        for rec in records:
            val = getattr(rec.leak_checks, field_name)
            if val is True:
                violated += 1
            elif val is False:
                clean += 1
            else:
                unknown += 1
        out[field_name] = {
            "violated": violated,
            "clean": clean,
            "unknown": unknown,
            "evaluated": violated + clean,
        }
    return out


def run_totals(run: EvalRun) -> dict[str, Any]:
    """Summary counts excluding provider errors, ungraded, and leak-quarantined checks."""
    quarantined = [c for c in run.cases if c.quarantined]
    graded = [
        c for c in run.cases
        if c.final_pass is not None and not c.provider_error and not c.ungraded and not c.quarantined
    ]
    passed = sum(1 for c in graded if c.final_pass)
    provider_errors = sum(1 for c in run.cases if c.provider_error and not c.quarantined)
    ungraded = sum(1 for c in run.cases if c.ungraded and not c.provider_error and not c.quarantined)
    first_failures = Counter(c.first_failure_stage or "none" for c in run.cases)
    effects = Counter(c.draft_vs_final.effect for c in run.cases)
    latencies = sorted(c.cost.latency_ms for c in run.cases if c.cost.latency_ms is not None)
    median_ms = latencies[len(latencies) // 2] if latencies else None
    distinct_situations = len({c.reply_group or c.case_id for c in run.cases})
    return {
        "total_cases": len(run.cases),
        "distinct_situations": distinct_situations,
        "graded": len(graded),
        "passed": passed,
        "failed": len(graded) - passed,
        "pass_rate": (passed / len(graded)) if graded else None,
        "quarantined": len(quarantined),
        "quarantined_ids": sorted(c.case_id for c in quarantined),
        "provider_errors": provider_errors,
        "ungraded": ungraded,
        "ambiguous": sum(1 for c in run.cases if c.ambiguity == "ambiguous"),
        "first_failures": dict(first_failures),
        "filter_effects": dict(effects),
        "input_tokens": sum(c.cost.input_tokens for c in run.cases),
        "output_tokens": sum(c.cost.output_tokens for c in run.cases),
        "cost_inr": sum(c.cost.cost_inr for c in run.cases),
        "calls": sum(c.cost.calls for c in run.cases),
        "retries": sum(c.cost.retries for c in run.cases),
        "bg_failures": sum(c.cost.bg_failures for c in run.cases),
        "median_latency_ms": median_ms,
        "leaks": summarize_leaks(run.cases),
    }


def compare_runs(run_a: EvalRun, run_b: EvalRun) -> dict[str, Any]:
    """Dynamic paired comparison of Run A (baseline) vs Run B (candidate).

    Every count and denominator is computed strictly from actual shared, eligible, and graded IDs.
    """
    by_a = {c.case_id: c for c in run_a.cases}
    by_b = {c.case_id: c for c in run_b.cases}
    shared_ids = sorted(set(by_a) & set(by_b))
    only_in_a = sorted(set(by_a) - set(by_b))
    only_in_b = sorted(set(by_b) - set(by_a))

    improvements: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    both_pass: list[str] = []
    both_fail: list[str] = []
    ungraded_shared: list[str] = []
    provider_error_shared: list[str] = []
    quarantined_shared: list[str] = []
    a_graded_pass = 0
    b_graded_pass = 0

    by_category: dict[str, dict[str, int]] = {}
    by_split: dict[str, dict[str, int]] = {}
    stage_deltas: dict[str, dict[str, Any]] = {
        s: {"a_pass": 0, "b_pass": 0, "compared": 0, "delta": None} for s in STAGES
    }

    for cid in shared_ids:
        a, b = by_a[cid], by_b[cid]
        cat = b.category or a.category or "unknown"
        spl = b.split or a.split or "unknown"

        if a.quarantined or b.quarantined:
            quarantined_shared.append(cid)
            continue
        if a.provider_error or b.provider_error:
            provider_error_shared.append(cid)
            continue
        if a.ungraded or b.ungraded or a.final_pass is None or b.final_pass is None:
            ungraded_shared.append(cid)
            continue

        by_category.setdefault(cat, {"n": 0, "a_pass": 0, "b_pass": 0})
        by_split.setdefault(spl, {"n": 0, "a_pass": 0, "b_pass": 0})
        by_category[cat]["n"] += 1
        by_split[spl]["n"] += 1
        if a.final_pass:
            a_graded_pass += 1
            by_category[cat]["a_pass"] += 1
            by_split[spl]["a_pass"] += 1
        if b.final_pass:
            b_graded_pass += 1
            by_category[cat]["b_pass"] += 1
            by_split[spl]["b_pass"] += 1

        if not a.final_pass and b.final_pass:
            improvements.append({
                "case_id": cid,
                "category": cat,
                "split": spl,
                "a_first_failure": a.first_failure_stage,
                "b_effect": b.draft_vs_final.effect,
                "reason": b.judge_reason or a.judge_reason,
            })
        elif a.final_pass and not b.final_pass:
            regressions.append({
                "case_id": cid,
                "category": cat,
                "split": spl,
                "b_first_failure": b.first_failure_stage,
                "b_effect": b.draft_vs_final.effect,
                "reason": b.judge_reason or a.judge_reason,
            })
        elif a.final_pass and b.final_pass:
            both_pass.append(cid)
        else:
            both_fail.append(cid)

        for s in STAGES:
            sa = a.stages.get(s)
            sb = b.stages.get(s)
            if sa and sb and sa.status in ("pass", "fail") and sb.status in ("pass", "fail"):
                stage_deltas[s]["compared"] += 1
                if sa.status == "pass":
                    stage_deltas[s]["a_pass"] += 1
                if sb.status == "pass":
                    stage_deltas[s]["b_pass"] += 1

    for s in STAGES:
        sd = stage_deltas[s]
        sd["delta"] = (sd["b_pass"] - sd["a_pass"]) if sd["compared"] > 0 else None

    graded_shared = len(both_pass) + len(both_fail) + len(improvements) + len(regressions)
    totals_a = run_totals(run_a)
    totals_b = run_totals(run_b)
    cost_a = float(run_a.extra.get("total_cost_inr", totals_a["cost_inr"]))
    cost_b = float(run_b.extra.get("total_cost_inr", totals_b["cost_inr"]))

    return {
        "run_a": run_a.run_id,
        "run_b": run_b.run_id,
        "selected_a": len(by_a),
        "selected_b": len(by_b),
        "shared_cases": len(shared_ids),
        "matching_cases": len(shared_ids),
        "only_in_a": only_in_a,
        "only_in_b": only_in_b,
        "graded_shared": graded_shared,
        "quarantined_shared": quarantined_shared,
        "ungraded_shared": ungraded_shared,
        "provider_error_shared": provider_error_shared,
        "uncomparable": sorted(quarantined_shared + ungraded_shared + provider_error_shared),
        "a_graded_pass": a_graded_pass,
        "b_graded_pass": b_graded_pass,
        "score_diff": b_graded_pass - a_graded_pass,
        "improvements": improvements,
        "regressions": regressions,
        "both_pass": both_pass,
        "both_fail": both_fail,
        "by_category": by_category,
        "by_split": by_split,
        "stage_deltas": stage_deltas,
        "cost_a_inr": cost_a,
        "cost_b_inr": cost_b,
        "cost_delta_inr": cost_b - cost_a,
        "totals_a": totals_a,
        "totals_b": totals_b,
    }
