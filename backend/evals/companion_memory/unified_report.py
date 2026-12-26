"""Reporters for the unified companion memory evaluation system.

Outputs:
1. Public Markdown summary (`unified-latest.md`) — stage-wise accuracy, filter impact, cost, repro metadata.
2. Public per-case CSV (`unified-cases.csv`) — separated identity fields, stage statuses, no raw chat text.
3. Paired comparison Markdown (`unified-comparison.md`) — strictly dynamic denominators, improvements, regressions.
4. Private local appendix (`results/private/unified-appendix.md`) — full prompts/drafts/replies (gitignored).
"""
from __future__ import annotations

import csv
import pathlib
from typing import Any

from evals.companion_memory.diagnose import LEAK_FIELDS, compare_runs, run_totals
from evals.companion_memory.unified_schema import STAGES, EvalRun, compute_stage_summary

CSV_COLUMNS: list[str] = [
    "case_id",
    "story",
    "business",
    "agent",
    "use_case",
    "dataset_source",
    "target_client",
    "dataset",
    "split",
    "language",
    "category",
    "ambiguity",
    "reply_group",
    *STAGES,
    "first_failure_stage",
    "downstream_failures",
    "downstream_blocked",
    "final_pass",
    "raw_pass",
    "quarantined",
    "provider_error",
    "ungraded",
    "filter_effect",
    "triggered_rules",
    "code_fails",
    "missing_evidence",
    "input_tokens",
    "output_tokens",
    "cost_inr",
    "calls",
    "retries",
    "bg_failures",
    "latency_ms",
    "leak_flags",
    "leak_unknown",
    "prompt_hash",
    "reason_summary",
]


def _pct(num: int, den: int) -> str:
    return f"{(100.0 * num / den):.1f}%" if den else "N/A"


def _fmt_bool(val: bool | None) -> str:
    if val is None:
        return ""
    return "true" if val else "false"


def _short_reason(text: str, limit: int = 120) -> str:
    clean = " ".join((text or "").replace("\r", " ").replace("\n", " ").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _format_leak_summary(leaks: dict[str, dict[str, int]], records: list | None = None) -> str:
    parts = []
    mem_only_note = bool(records) and any(
        (r.leak_checks.details or {}).get("scope") == "memory_note_only" for r in (records or [])
    )
    for name in LEAK_FIELDS:
        row = leaks.get(name) or {"violated": 0, "clean": 0, "unknown": 0, "evaluated": 0}
        if row["evaluated"] == 0:
            parts.append(f"{name}=not_evaluated")
        elif row["unknown"] > 0:
            parts.append(f"{name}={row['violated']} violated ({row['unknown']} unknown)")
        else:
            caveat = " (memory_note_only)" if (name == "expected_in_prompt" and mem_only_note) else ""
            parts.append(f"{name}={row['violated']}{caveat}")
    return " | ".join(parts)


def _public_reason(rec) -> str:
    """Short sanitized summary for public CSV (keeps full raw text only in private appendix)."""
    if rec.provider_error:
        return f"provider_error: {_short_reason(rec.provider_error, 80)}"
    if rec.ungraded:
        return "ungraded"
    if rec.first_failure_stage == "delivery" and rec.draft_vs_final.effect == "hurt":
        rules = ", ".join(rec.draft_vs_final.triggered_rules) or "filter"
        return f"first draft passed; delivery failed after {rules}"
    if rec.draft_vs_final.effect == "helped":
        rules = ", ".join(rec.draft_vs_final.triggered_rules) or "filter"
        return f"first draft failed; delivery rescued by {rules}"
    if rec.code_fails:
        return f"code_fail: {', '.join(rec.code_fails)}"
    if rec.final_pass is True:
        return "pass"
    if rec.first_failure_stage:
        st = rec.stages.get(rec.first_failure_stage)
        if st and st.evidence:
            return _short_reason(st.evidence, 100)
        return f"failed at {rec.first_failure_stage}"
    return ""


def write_csv(run: EvalRun, path: pathlib.Path) -> pathlib.Path:
    """Write sanitized per-case CSV (no raw customer messages, drafts, or replies)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for rec in sorted(run.cases, key=lambda r: r.case_id):
            rec.ensure_all_stages()
            writer.writerow({
                "case_id": rec.case_id,
                "story": rec.story,
                "business": rec.business,
                "agent": rec.agent,
                "use_case": rec.use_case,
                "dataset_source": rec.dataset_source,
                "target_client": rec.target_client or "",
                "dataset": rec.dataset,
                "split": rec.split,
                "language": rec.language,
                "category": rec.category,
                "ambiguity": rec.ambiguity,
                "reply_group": rec.reply_group or "",
                **{s: rec.stages[s].status for s in STAGES},
                "first_failure_stage": rec.first_failure_stage or "",
                "downstream_failures": ";".join(rec.downstream_failures),
                "downstream_blocked": ";".join(rec.downstream_blocked),
                "final_pass": _fmt_bool(rec.final_pass),
                "raw_pass": _fmt_bool(rec.raw_pass),
                "quarantined": _fmt_bool(rec.quarantined),
                "provider_error": rec.provider_error or "",
                "ungraded": _fmt_bool(rec.ungraded),
                "filter_effect": rec.draft_vs_final.effect,
                "triggered_rules": ";".join(rec.draft_vs_final.triggered_rules),
                "code_fails": ";".join(rec.code_fails),
                "missing_evidence": ";".join(rec.missing_evidence),
                "input_tokens": rec.cost.input_tokens,
                "output_tokens": rec.cost.output_tokens,
                "cost_inr": f"{rec.cost.cost_inr:.4f}",
                "calls": rec.cost.calls,
                "retries": rec.cost.retries,
                "bg_failures": rec.cost.bg_failures,
                "latency_ms": f"{rec.cost.latency_ms:.1f}" if rec.cost.latency_ms is not None else "",
                "leak_flags": ";".join(rec.leak_checks.flags()),
                "leak_unknown": ";".join(rec.leak_checks.unknown_flags()),
                "prompt_hash": rec.prompt_hash,
                "reason_summary": _public_reason(rec),
            })
    return path


def render_markdown(
    run: EvalRun,
    *,
    comparison: dict[str, Any] | None = None,
    missing_notes: list[str] | None = None,
    phase2_notes: list[str] | None = None,
    extra_sections: list[str] | None = None,
) -> str:
    """Render sanitized Markdown evaluation report with stage-wise accuracy and repro metadata."""
    t = run_totals(run)
    stages = compute_stage_summary(run.cases)
    businesses = sorted({c.business for c in run.cases})
    agents = sorted({c.agent for c in run.cases})
    use_cases = sorted({c.use_case for c in run.cases})
    sources = sorted({c.dataset_source for c in run.cases})
    proxies = sorted({c.target_client for c in run.cases if c.target_client})

    lines: list[str] = [
        f"# Anril Unified Memory Evaluation Report — {run.run_id}",
        "",
        f"- **Date:** {run.created_at} | **Commit:** `{run.commit}` | **Mode:** `{run.mode}`",
        f"- **Dirty files (count):** {len(run.dirty_files)} | **Dataset version:** `{run.dataset_version or 'unknown'}` | **Prompt config hash:** `{run.prompt_config_hash or 'unknown'}` | **Prompt fingerprint:** `{run.prompt_version or 'unknown'}`",
        f"- **Engine:** `{run.engine}` | **Reply model:** `{run.reply_model or 'unknown'}` | **Extraction model:** `{run.extraction_model or 'bypassed/unknown'}` | **Judge:** `{run.judge_model or 'unknown'}`",
        f"- **Dataset:** `{run.dataset}` ({t['total_cases']} checks across {t['distinct_situations']} distinct reply situations)",
        f"- **Identity:** business=`{', '.join(businesses) or 'unknown'}` | agent=`{', '.join(agents) or 'unknown'}` | use_case=`{', '.join(use_cases) or 'unknown'}` | source=`{', '.join(sources) or 'unknown'}`" + (f" | target_client (proxy)=`{', '.join(proxies)}`" if proxies else ""),
        f"- **Delivered score:** **{t['passed']}/{t['graded']} ({_pct(t['passed'], t['graded'])})** | **Quarantined (leak):** {t['quarantined']} | **Provider errors:** {t['provider_errors']} | **Ungraded:** {t['ungraded']} | **Ambiguous rubric cases:** {t['ambiguous']}",
        f"- **Leakage / isolation checks:** {_format_leak_summary(t['leaks'], run.cases)}",
    ]

    exact_in = run.extra.get("total_input_tokens", t["input_tokens"])
    exact_out = run.extra.get("total_output_tokens", t["output_tokens"])
    exact_inr = run.extra.get("total_cost_inr", t["cost_inr"])
    exact_calls = run.extra.get("total_calls", t["calls"])
    med = f"{t['median_latency_ms']:.1f} ms" if t["median_latency_ms"] is not None else "unknown"
    lines.append(
        f"- **Usage & cost (est. INR):** {exact_calls} calls | {exact_in:,} in / {exact_out:,} out | ₹{exact_inr:.2f} | retries={t['retries']} | bg_failures={t['bg_failures']} | median latency={med}"
    )
    if run.note:
        lines.append(f"- **Note:** {run.note}")
    lines.append("")

    # Split breakdown
    lines.extend(["## Score by Split", "", "| Split | Passed | Total | Rate |", "|---|---:|---:|---:|"])
    for sp in sorted({c.split for c in run.cases}):
        sub = [c for c in run.cases if c.split == sp and c.final_pass is not None and not c.provider_error and not c.ungraded]
        p = sum(1 for c in sub if c.final_pass)
        lines.append(f"| `{sp}` | {p} | {len(sub)} | {_pct(p, len(sub))} |")
    lines.append("")

    # Stage-wise accuracy
    lines.extend([
        "## Stage-Wise Accuracy",
        "",
        "> Bypassed stages (e.g., hand-selected notes), unknown stages, and upstream-blocked N/A stages are excluded from pass-rate denominators and never counted as passes.",
        "",
        "| Stage | Pass | Fail | Unknown | Bypassed | N/A | Pass Rate (evaluated) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    for idx, stage in enumerate(STAGES, 1):
        sc = stages[stage]
        rate = _pct(sc["pass"], sc["evaluated"])
        lines.append(
            f"| {idx}. `{stage}` | {sc['pass']} | {sc['fail']} | {sc['unknown']} | {sc['bypassed']} | {sc['not_applicable']} | {rate} |"
        )
    lines.append("")

    # Category breakdown
    lines.extend(["## Score by Category (First Draft vs Delivered)", "", "| Category | First Draft | Delivered | Ambiguous |", "|---|---:|---:|---:|"])
    for cat in sorted({c.category for c in run.cases if c.category}):
        sub = [c for c in run.cases if c.category == cat and not c.provider_error and not c.ungraded]
        fd_eval = [c for c in sub if c.draft_vs_final.first_draft_pass is not None]
        fd_pass = sum(1 for c in fd_eval if c.draft_vs_final.first_draft_pass)
        dl_eval = [c for c in sub if c.final_pass is not None]
        dl_pass = sum(1 for c in dl_eval if c.final_pass)
        amb = sum(1 for c in sub if c.ambiguity == "ambiguous")
        fd_str = f"{fd_pass}/{len(fd_eval)}" if fd_eval else "unknown"
        dl_str = f"{dl_pass}/{len(dl_eval)}" if dl_eval else "unknown"
        lines.append(f"| `{cat}` | {fd_str} | {dl_str} | {amb} |")
    lines.append("")

    # First-failure breakdown
    lines.extend(["## First Observed Failure Stage", "", "| First Failure Stage | Count | Case IDs |", "|---|---:|---|"])
    grouped: dict[str, list[str]] = {}
    for c in run.cases:
        if c.first_failure_stage:
            grouped.setdefault(c.first_failure_stage, []).append(c.case_id)
    if grouped:
        for stage, ids in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            note = ""
            if stage == "first_draft":
                rescued = sorted(c.case_id for c in run.cases if c.first_failure_stage == "first_draft" and c.draft_vs_final.effect == "helped")
                if rescued:
                    note = f" *(includes {len(rescued)} rescued at delivery: {', '.join(f'`{i}`' for i in rescued)})*"
            lines.append(f"| `{stage}` | {len(ids)} | {', '.join(f'`{i}`' for i in sorted(ids))}{note} |")
    else:
        lines.append("| (none) | 0 | — |")
    lines.append("")

    # Filter effect summary
    eff = t["filter_effects"]
    hurt_ids = sorted(c.case_id for c in run.cases if c.draft_vs_final.effect == "hurt")
    helped_ids = sorted(c.case_id for c in run.cases if c.draft_vs_final.effect == "helped")
    lines.extend([
        "## Reply Filter Impact (First Draft vs Delivered)",
        "",
        f"- **Hurt (good draft spoiled):** {eff.get('hurt', 0)}" + (f" ({', '.join(f'`{i}`' for i in hurt_ids)})" if hurt_ids else ""),
        f"- **Helped (bad draft rescued):** {eff.get('helped', 0)}" + (f" ({', '.join(f'`{i}`' for i in helped_ids)})" if helped_ids else ""),
        f"- **Unchanged:** {eff.get('unchanged', 0)} | **Unknown:** {eff.get('unknown', 0)}",
        "",
    ])

    if comparison:
        lines.extend([
            f"## Paired Comparison (`{comparison['run_a']}` vs `{comparison['run_b']}`)",
            "",
            f"- **Selected:** A={comparison['selected_a']}, B={comparison['selected_b']} | **Matching:** {comparison['matching_cases']} | **Unmatched:** A={len(comparison['only_in_a'])}, B={len(comparison['only_in_b'])}",
            f"- **Graded:** {comparison['graded_shared']} | **Ungraded:** {len(comparison['ungraded_shared'])} | **Provider errors:** {len(comparison['provider_error_shared'])}",
            f"- **Score:** A `{comparison['a_graded_pass']}/{comparison['graded_shared']}` vs B `{comparison['b_graded_pass']}/{comparison['graded_shared']}` (diff `{comparison['score_diff']:+d}`)",
            f"- **Improvements:** {len(comparison['improvements'])} | **Regressions:** {len(comparison['regressions'])} | **Both pass:** {len(comparison['both_pass'])} | **Both fail:** {len(comparison['both_fail'])}",
            "",
        ])

    if run.warnings:
        lines.extend(["## Warnings", ""])
        for w in run.warnings:
            lines.append(f"- {w}")
        lines.append("")

    if extra_sections:
        for block in extra_sections:
            lines.extend([block, ""])

    if missing_notes:
        lines.extend(["## Missing Evidence & Unresolved Issues", ""])
        for note in missing_notes:
            lines.append(f"- {note}")
        lines.append("")

    if phase2_notes:
        lines.extend(["## Recommended Next Step for Phase 2", ""])
        for note in phase2_notes:
            lines.append(f"- {note}")
        lines.append("")

    lines.append(
        "> Private raw prompts, drafts, replies, and full grader reasoning are kept outside Git in `backend/evals/companion_memory/results/private/`."
    )
    return "\n".join(lines) + "\n"


def render_comparison_markdown(run_a: EvalRun, run_b: EvalRun, cmp: dict[str, Any] | None = None) -> str:
    """Render paired comparison Markdown with strictly dynamic denominators."""
    c = cmp or compare_runs(run_a, run_b)
    ta, tb = c["totals_a"], c["totals_b"]
    g = c["graded_shared"]
    lines = [
        f"# Anril Unified Evaluation Comparison — `{run_a.run_id}` vs `{run_b.run_id}`",
        "",
        f"- **Run A (baseline):** `{run_a.run_id}` (`{run_a.engine}`, full run {ta['passed']}/{ta['graded']} = {_pct(ta['passed'], ta['graded'])})",
        f"- **Run B (candidate):** `{run_b.run_id}` (`{run_b.engine}`, full run {tb['passed']}/{tb['graded']} = {_pct(tb['passed'], tb['graded'])})",
        f"- **Selected cases:** A={c['selected_a']}, B={c['selected_b']} | **Matching:** {c['matching_cases']} | **Unmatched:** only A={len(c['only_in_a'])}, only B={len(c['only_in_b'])}",
        f"- **Graded matching cases:** {g} | **Quarantined:** {len(c.get('quarantined_shared') or [])} | **Ungraded:** {len(c['ungraded_shared'])} | **Provider errors:** {len(c['provider_error_shared'])}",
        f"- **Matched score:** A `{c['a_graded_pass']}/{g}` ({_pct(c['a_graded_pass'], g)}) vs B `{c['b_graded_pass']}/{g}` ({_pct(c['b_graded_pass'], g)}) | **Score diff:** `{c['score_diff']:+d}`",
        f"- **Improvements:** **{len(c['improvements'])}** | **Regressions:** **{len(c['regressions'])}** | **Both pass:** {len(c['both_pass'])} | **Both fail:** {len(c['both_fail'])}",
        f"- **Recorded run cost:** Run A ₹{c.get('cost_a_inr', ta['cost_inr']):.2f} vs Run B ₹{c.get('cost_b_inr', tb['cost_inr']):.2f} (delta ₹{c['cost_delta_inr']:+.2f}; incremental/unrecorded runs are not directly cost-comparable)",
        "",
        "## Per-Stage Pass Delta (Shared Graded Cases Where Both Runs Recorded Stage)",
        "",
        "| Stage | Compared | Run A Pass | Run B Pass | Delta |",
        "|---|---:|---:|---:|---:|",
    ]
    for s in STAGES:
        sd = c["stage_deltas"][s]
        if sd.get("compared", 0) == 0 or sd.get("delta") is None:
            lines.append(f"| `{s}` | 0 | N/A | N/A | N/A |")
        else:
            lines.append(f"| `{s}` | {sd['compared']} | {sd['a_pass']} | {sd['b_pass']} | {sd['delta']:+d} |")
    lines.append("")

    lines.extend(["## Per-Split Breakdown (Matched Graded Cases)", "", "| Split | Run A | Run B | Delta |", "|---|---:|---:|---:|"])
    if c["by_split"]:
        for sp, row in sorted(c["by_split"].items()):
            lines.append(f"| `{sp}` | {row['a_pass']}/{row['n']} | {row['b_pass']}/{row['n']} | {row['b_pass'] - row['a_pass']:+d} |")
    else:
        lines.append("| (none) | N/A | N/A | N/A |")
    lines.append("")

    lines.extend(["## Per-Category Breakdown (Matched Graded Cases)", "", "| Category | Run A | Run B | Delta |", "|---|---:|---:|---:|"])
    if c["by_category"]:
        for cat, row in sorted(c["by_category"].items()):
            lines.append(f"| `{cat}` | {row['a_pass']}/{row['n']} | {row['b_pass']}/{row['n']} | {row['b_pass'] - row['a_pass']:+d} |")
    else:
        lines.append("| (none) | N/A | N/A | N/A |")
    lines.append("")

    lines.extend(["## Improvements (A Fail → B Pass)", ""])
    if c["improvements"]:
        lines.extend(["| Case ID | Category | Split | A First Failure | B Effect |", "|---|---|---|---|---|"])
        for row in c["improvements"]:
            lines.append(
                f"| `{row['case_id']}` | `{row['category']}` | `{row['split']}` | `{row['a_first_failure'] or 'unknown'}` | `{row['b_effect']}` |"
            )
    else:
        lines.append("- None.")
    lines.append("")

    lines.extend(["## Regressions (A Pass → B Fail)", ""])
    if c["regressions"]:
        lines.extend(["| Case ID | Category | Split | B First Failure | B Effect |", "|---|---|---|---|---|"])
        for row in c["regressions"]:
            lines.append(
                f"| `{row['case_id']}` | `{row['category']}` | `{row['split']}` | `{row['b_first_failure'] or 'unknown'}` | `{row['b_effect']}` |"
            )
    else:
        lines.append("- None.")
    lines.append("")
    return "\n".join(lines)


def write_private_appendix(run: EvalRun, path: pathlib.Path) -> pathlib.Path:
    """Write detailed private evidence (drafts, replies, memory notes, grader reasoning) to a gitignored file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# PRIVATE Local Appendix — {run.run_id}",
        "",
        "> DO NOT COMMIT. Contains raw customer/Playground conversation excerpts, drafts, and grader reasoning.",
        "",
    ]
    for rec in sorted(run.cases, key=lambda r: r.case_id):
        priv = rec.private or {}
        lines.extend([
            f"## {rec.case_id} (`{rec.category}`, `{rec.split}`, pass={rec.final_pass}, first_failure=`{rec.first_failure_stage or 'none'}`, filter_effect=`{rec.draft_vs_final.effect}`)",
            "",
        ])
        if priv.get("ask"):
            lines.append(f"- **Ask:** {priv['ask']}")
        if priv.get("expect"):
            lines.append(f"- **Expect:** {priv['expect']}")
        if rec.judge_reason:
            lines.append(f"- **Judge reason:** {rec.judge_reason}")
        if rec.draft_vs_final.triggered_rules:
            lines.append(f"- **Triggered rules:** {', '.join(rec.draft_vs_final.triggered_rules)}")
        if priv.get("memory_note"):
            lines.extend(["", "**Memory supplied:**", "```text", str(priv["memory_note"])[:2000], "```"])
        if priv.get("first_draft"):
            lines.extend(["", "**First draft:**", "```text", str(priv["first_draft"]), "```"])
        if priv.get("final_reply"):
            lines.extend(["", "**Final reply:**", "```text", str(priv["final_reply"]), "```"])
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
