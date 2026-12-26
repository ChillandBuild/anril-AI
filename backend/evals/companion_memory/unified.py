"""Unified 7-stage evaluation runner, historical importer, offline replayer, and comparator.

Usage (from `backend/`):
  .venv/bin/python -m evals.companion_memory.unified --import-codex <dir>
  .venv/bin/python -m evals.companion_memory.unified --import-codex <dir> --case anbu-manjari-04
  .venv/bin/python -m evals.companion_memory.unified --mode synthetic
  .venv/bin/python -m evals.companion_memory.unified --run-fault-suite
  .venv/bin/python -m evals.companion_memory.unified --mode dry --engine card
  .venv/bin/python -m evals.companion_memory.unified --mode dry --engine card --case anbu-manjari-04
  .venv/bin/python -m evals.companion_memory.unified --compare <run_a.json> <run_b.json>

Safety invariants:
- Marks process as testing (`token_meter.mark_process_as_testing()`).
- Never modifies production DB, prompts, filters, or memory algorithms.
- `--mode synthetic`, `--mode offline`, `--run-fault-suite`, and `--import-codex` make zero network calls.
- Live runs remain disabled by default and require explicit `--max-inr` approval.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any

from evals.companion_memory import history
from evals.companion_memory.adapters import get_adapter
from evals.companion_memory.cost_estimate import estimate_run_cost
from evals.companion_memory.diagnose import compare_runs, diagnose_run
from evals.companion_memory.pipeline import (
    FIXTURES_PATH,
    load_synthetic_cases,
    render_fault_injection_report,
    run_fault_injection_suite,
    run_synthetic_suite,
)
from evals.companion_memory.stage_trace import block_live_io, check_expected_in_prompt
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
    estimate_inr,
    hash_dataset,
    hash_messages,
    hash_prompt_config,
    sha256_text,
)

HERE = pathlib.Path(__file__).resolve().parent
RESULTS_DIR = HERE / "results"
PRIVATE_DIR = RESULTS_DIR / "private"
REAL_STORIES_DIR = HERE / "real_stories"
SAVE_GOLD_DIR = HERE / "save_gold"
DEFAULT_CODEX_DIR = pathlib.Path("/Users/prem/.codex/visualizations/2026/12/18/01a289f9-945c-7dc1-8605-67e5fd82515a")


def _dirty_files() -> list[str]:
    try:
        out = subprocess.check_output(["git", "status", "--porcelain"], cwd=HERE, text=True, stderr=subprocess.DEVNULL)
        return [line[3:].strip() for line in out.splitlines() if line.strip()][:50]
    except Exception:
        return []


def _extract_rule_tags(entry: dict[str, Any], text_changed: bool) -> list[str]:
    """Map raw regeneration notes and filter hooks to stable, non-private rule tags."""
    tags: list[str] = []
    for regen in entry.get("regeneration") or []:
        joined = " ".join(str(x) for x in regen) if isinstance(regen, list) else str(regen)
        low = joined.casefold()
        if "not about " in low:
            if "topic_bleed" not in tags:
                tags.append("topic_bleed")
        elif "no sign of danger" in low:
            if "safety_rewrite" not in tags:
                tags.append("safety_rewrite")
        elif "no real opinion" in low:
            if "own_view" not in tags:
                tags.append("own_view")
        elif low.strip():
            if "friend_guard_redo" not in tags:
                tags.append("friend_guard_redo")

    for flt in entry.get("filters") or []:
        if isinstance(flt, list) and flt:
            name = str(flt[0])
            if name == "_friend_finish" and len(flt) >= 3:
                before, after = str(flt[1]).strip(), str(flt[2]).strip()
                if before != after:
                    tag = "trim_question" if (before.endswith("?") and not after.endswith("?")) else "friend_finish_edit"
                    if tag not in tags:
                        tags.append(tag)
            elif name and name not in tags:
                tags.append(name)

    if text_changed and not tags:
        tags.append("post_process_diff")
    return tags


def _infer_language(story_id: str) -> str:
    if story_id.startswith(("anbu-", "ta-en-")):
        return "ta-en"
    if story_id.startswith("ta-"):
        return "ta"
    return "en"


def _load_json(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _identity_for_story(story_id: str) -> dict[str, Any]:
    """Separate business, agent, use_case, dataset_source, and proxy target_client (Issue 6)."""
    if story_id.startswith("anbu-"):
        return {
            "business": "Anril AI Tech",
            "agent": "Anbu",
            "use_case": "ai_companion",
            "dataset_source": "historical_playground",
            "target_client": "kelir",   # proxy benchmark only; NOT Kelir production chats
        }
    return {
        "business": "Synthetic",
        "agent": story_id,
        "use_case": "generic",
        "dataset_source": "synthetic",
        "target_client": None,
    }


def import_codex_runs(
    codex_dir: pathlib.Path,
    *,
    case_filter: set[str] | None = None,
    story_filter: set[str] | None = None,
    split_filter: set[str] | None = None,
    kind_filter: set[str] | None = None,
) -> tuple[EvalRun, EvalRun, EvalRun | None]:
    """Import recorded historical runs from the codex folder at ₹0.00 cost."""
    verified = _load_json(codex_dir / "verified.json")
    unfiltered = _load_json(codex_dir / "unfiltered-results.json")
    meter = _load_json(codex_dir / "meter.json")
    unfiltered_usage = _load_json(codex_dir / "unfiltered-usage.json")
    prior32_path = codex_dir / "prior32.json"
    prior32 = _load_json(prior32_path) if prior32_path.exists() else []

    meter_by_idx = {int(row["idx"]): row for row in meter}
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    commit = history.commit()
    dirty = _dirty_files()
    ds_version = hash_dataset({"verified_ids": sorted(verified), "prior32_ids": sorted(r["id"] for r in prior32)})
    prompt_cfg_hash = hash_prompt_config({
        "source": "codex_historical_replay",
        "filters_note": "original_engine_filters",
        "system_prompt_saved": False,
    })

    def _keep(cid: str, story: str, split: str, kind: str) -> bool:
        if case_filter and cid not in case_filter:
            return False
        if story_filter and story not in story_filter:
            return False
        if split_filter and split not in split_filter:
            return False
        if kind_filter and kind not in kind_filter:
            return False
        return True

    filtered_cases: list[CaseRecord] = []
    draft_cases: list[CaseRecord] = []
    seen_meter_idxs: set[int] = set()

    for cid in sorted(verified):
        v = verified[cid]
        u = unfiltered.get(cid, {})
        story = str(v.get("story") or cid.rsplit("-", 1)[0])
        split = str(v.get("split") or "tune")
        kind = str(v.get("kind") or "")
        if not _keep(cid, story, split, kind):
            continue

        ident = _identity_for_story(story)
        ambiguity = "ambiguous" if cid in KNOWN_AMBIGUOUS_IDS else "definite"
        reply_group = SHARED_REPLY_GROUPS.get(cid)
        text_changed = bool(u.get("changed", False))
        rules = _extract_rule_tags(v, text_changed)

        call_idxs = [int(i) for i in (v.get("calls_used") or []) if int(i) in meter_by_idx]
        c_in = c_out = c_calls = 0
        c_cost = 0.0
        model_bd: dict[str, dict[str, Any]] = {}
        for idx in call_idxs:
            m = meter_by_idx[idx]
            seen_meter_idxs.add(idx)
            mi, mo = int(m.get("input") or 0), int(m.get("output") or 0)
            mdl = str(m.get("model") or "")
            mc = estimate_inr(mdl, mi, mo)
            c_in += mi
            c_out += mo
            c_cost += mc
            c_calls += 1
            entry = model_bd.setdefault(mdl, {"calls": 0, "in": 0, "out": 0, "cost_inr": 0.0})
            entry["calls"] += 1
            entry["in"] += mi
            entry["out"] += mo
            entry["cost_inr"] += mc

        # Tri-state leak checks: ONLY `expected_in_prompt` (memory_note scope) was actually checked here.
        # Future-message, cross-tenant, cross-user, and deleted checks are `None` (not evaluated on historical import).
        expect_txt = str(v.get("expect") or "")
        memory_txt = str(v.get("memory") or "")
        leaked_exp, leak_detail = check_expected_in_prompt(memory_txt, expect_txt)
        leak = LeakChecks(
            future_msg=None,
            expected_in_prompt=leaked_exp,
            cross_tenant=None,
            cross_user=None,
            deleted_resurfaced=None,
            details={**leak_detail, "scope": "memory_note_only"},
        )

        present = v.get("present")
        prompt_status = "pass" if present is True else ("fail" if present is False else "unknown")
        fd_ok = u.get("unfiltered")
        dl_ok = v.get("pass")
        fd_status = "pass" if fd_ok is True else ("fail" if fd_ok is False else "unknown")
        dl_status = "pass" if dl_ok is True else ("fail" if dl_ok is False else "unknown")

        stages = empty_stages()
        for bypassed in ("extraction", "validation", "storage", "retrieval"):
            stages[bypassed] = StageResult(
                status="bypassed",
                evidence="hand-selected memory notes bypassed storage and search",
            )
        stages["prompt"] = StageResult(
            status=prompt_status,
            evidence="verified memory note present in system prompt" if present else "memory note missing from prompt",
        )
        stages["first_draft"] = StageResult(
            status=fd_status,
            evidence=(
                "Gemini first draft passed original criteria" if fd_ok
                else ("Gemini first draft failed original criteria" if fd_ok is False else "unfiltered grade unavailable")
            ),
            details={"drafts_count": len(v.get("drafts") or [])},
        )
        stages["delivery"] = StageResult(
            status=dl_status,
            evidence=(
                f"filter rules ({', '.join(rules)}) ran; final reply {'passed' if dl_ok else 'failed'}"
                if rules else f"delivered reply {'passed' if dl_ok else 'failed'}"
            ),
            details={"code_fails": list(v.get("code_fails") or []), "triggered_rules": rules},
        )

        judged = bool(v.get("judged", True))
        judge_info = v.get("judge") or {}
        private_payload = {
            "ask": str(v.get("ask") or ""),
            "expect": expect_txt,
            "memory_note": memory_txt,
            "first_draft": str(u.get("first") or ((v.get("drafts") or [""])[0])),
            "final_reply": str(v.get("reply") or ""),
            "filters_raw": v.get("filters") or [],
            "regeneration_raw": v.get("regeneration") or [],
        }

        case_prompt_hash = hash_messages([
            {"role": "system", "content": memory_txt},
            {"role": "user", "content": str(v.get("ask") or "")},
        ])
        filtered_cases.append(CaseRecord(
            case_id=cid,
            story=story,
            **ident,
            dataset="anbu_real",
            split=split,
            language=_infer_language(story),
            category=kind,
            ambiguity=ambiguity,
            reply_group=reply_group,
            stages=stages,
            final_pass=bool(dl_ok) if (judged and dl_ok is not None) else None,
            ungraded=not judged,
            code_fails=list(v.get("code_fails") or []),
            invented=judge_info.get("invented"),
            judge_reason=str(judge_info.get("reason") or ""),
            judge_source="codex_verified",
            leak_checks=leak,
            cost=CostMetrics(
                input_tokens=c_in,
                output_tokens=c_out,
                cost_inr=c_cost,
                calls=c_calls,
                retries=max(0, len(v.get("drafts") or []) - 1),
                model_breakdown=model_bd,
            ),
            draft_vs_final=DraftVsFinal(
                text_changed=text_changed,
                triggered_rules=rules,
                first_draft_pass=bool(fd_ok) if fd_ok is not None else None,
                final_pass=bool(dl_ok) if (judged and dl_ok is not None) else None,
                drafts_count=len(v.get("drafts") or []),
            ),
            prompt_hash=case_prompt_hash,
            private=private_payload,
        ))

        u_usage = unfiltered_usage.get(cid) or {}
        u_in = int(u_usage.get("input") or 0)
        u_out = int(u_usage.get("output") or 0)
        u_cost = estimate_inr("google/gemini-3.8-flash", u_in, u_out)
        u_judge = u.get("judge") or {}
        d_stages = empty_stages()
        for bypassed in ("extraction", "validation", "storage", "retrieval"):
            d_stages[bypassed] = StageResult(
                status="bypassed",
                evidence="hand-selected memory notes bypassed storage and search",
            )
        d_stages["prompt"] = StageResult(status=prompt_status, evidence=stages["prompt"].evidence)
        d_stages["first_draft"] = StageResult(status=fd_status, evidence=stages["first_draft"].evidence)
        d_stages["delivery"] = StageResult(
            status="bypassed",
            evidence="filters bypassed (unfiltered draft evaluated directly)",
            details={"bypassed_filters": True},
        )
        draft_cases.append(CaseRecord(
            case_id=cid,
            story=story,
            **ident,
            dataset="anbu_real",
            split=split,
            language=_infer_language(story),
            category=kind,
            ambiguity=ambiguity,
            reply_group=reply_group,
            stages=d_stages,
            final_pass=bool(fd_ok) if (judged and fd_ok is not None) else None,
            ungraded=not judged,
            code_fails=[],
            invented=u_judge.get("invented"),
            judge_reason=str(u_judge.get("reason") or judge_info.get("reason") or ""),
            judge_source="regraded" if cid in unfiltered_usage else "reused",
            leak_checks=leak,
            cost=CostMetrics(
                input_tokens=u_in,
                output_tokens=u_out,
                cost_inr=u_cost,
                calls=1 if cid in unfiltered_usage else 0,
            ),
            draft_vs_final=DraftVsFinal(
                text_changed=False,
                triggered_rules=[],
                first_draft_pass=bool(fd_ok) if fd_ok is not None else None,
                final_pass=bool(fd_ok) if (judged and fd_ok is not None) else None,
                drafts_count=1,
            ),
            prompt_hash=case_prompt_hash,
            private=dict(private_payload),
        ))

    is_filtered = bool(case_filter or story_filter or split_filter or kind_filter)
    if is_filtered:
        scoped_meter = [meter_by_idx[i] for i in sorted(seen_meter_idxs)]
        kept_ids = {c.case_id for c in draft_cases}
        scoped_uu = {k: v for k, v in unfiltered_usage.items() if k in kept_ids}
    else:
        scoped_meter = meter
        scoped_uu = unfiltered_usage

    exact_meter_in = sum(int(m.get("input") or 0) for m in scoped_meter)
    exact_meter_out = sum(int(m.get("output") or 0) for m in scoped_meter)
    exact_meter_inr = sum(
        estimate_inr(str(m.get("model") or ""), int(m.get("input") or 0), int(m.get("output") or 0))
        for m in scoped_meter
    )
    filtered_run = diagnose_run(EvalRun(
        run_id="anbu-manual-filtered",
        created_at=now_iso,
        commit=commit,
        dirty_files=dirty,
        engine="manual_notes",
        engine_config={"filters_enabled": True, "memory_source": "hand_selected_notes"},
        reply_model="google/gemini-3.1-flash-lite",
        extraction_model="bypassed (hand-selected notes)",
        judge_model="google/gemini-3.8-flash",
        mode="import_codex",
        dataset="anbu_real",
        dataset_version=ds_version,
        prompt_config_hash=prompt_cfg_hash,
        prompt_version=aggregate_prompt_fingerprint(prompt_cfg_hash, filtered_cases),
        eval_settings={"filtered": is_filtered},
        selected_cases=[c.case_id for c in filtered_cases],
        note="Reproduced offline from Anbu Playground recordings (Anril AI Tech; proxy benchmark for companion use case, NOT Kelir production).",
        cases=filtered_cases,
        extra={
            "total_input_tokens": exact_meter_in,
            "total_output_tokens": exact_meter_out,
            "total_cost_inr": exact_meter_inr,
            "total_calls": len(scoped_meter),
            "unique_meter_indices_used": len(seen_meter_idxs),
            "filtered": is_filtered,
        },
    ))

    uu_in = sum(int(v.get("input") or 0) for v in scoped_uu.values())
    uu_out = sum(int(v.get("output") or 0) for v in scoped_uu.values())
    uu_inr = sum(
        estimate_inr("google/gemini-3.8-flash", int(v.get("input") or 0), int(v.get("output") or 0))
        for v in scoped_uu.values()
    )
    draft_run = diagnose_run(EvalRun(
        run_id="anbu-manual-first-draft",
        created_at=now_iso,
        commit=commit,
        dirty_files=dirty,
        engine="manual_notes_unfiltered",
        engine_config={"filters_enabled": False, "memory_source": "hand_selected_notes"},
        reply_model="google/gemini-3.1-flash-lite",
        extraction_model="bypassed (hand-selected notes)",
        judge_model="google/gemini-3.8-flash",
        mode="import_codex",
        dataset="anbu_real",
        dataset_version=ds_version,
        prompt_config_hash=prompt_cfg_hash,
        prompt_version=aggregate_prompt_fingerprint(prompt_cfg_hash, draft_cases),
        eval_settings={"filtered": is_filtered},
        selected_cases=[c.case_id for c in draft_cases],
        note="Reproduced offline from Anbu unfiltered draft recordings. Incremental judge cost only.",
        cases=draft_cases,
        extra={
            "total_input_tokens": uu_in,
            "total_output_tokens": uu_out,
            "total_cost_inr": uu_inr,
            "total_calls": len(scoped_uu),
            "filtered": is_filtered,
        },
    ))

    prior_run: EvalRun | None = None
    if prior32:
        p_cases: list[CaseRecord] = []
        for row in prior32:
            cid = str(row["id"])
            story = str(row.get("story") or cid.rsplit("-", 1)[0])
            split = str(row.get("split") or "tune")
            kind = str(row.get("kind") or "")
            if not _keep(cid, story, split, kind):
                continue
            ident = _identity_for_story(story)
            dl_ok = row.get("pass")
            judged = bool(row.get("judged", True))
            p_stages = empty_stages(status="unknown", evidence="not recorded in prior32.json")
            p_stages["storage"] = StageResult(
                status="unknown",
                evidence="only card_lines count recorded; fact-level storage evidence missing",
                details={"card_lines": row.get("card_lines")},
            )
            p_stages["retrieval"] = StageResult(
                status="unknown",
                evidence="only memory_hits count recorded; expected-fact rank missing",
                details={"memory_hits": row.get("memory_hits")},
            )
            p_stages["delivery"] = StageResult(
                status="pass" if dl_ok is True else ("fail" if dl_ok is False else "unknown"),
                evidence=f"delivered reply {'passed' if dl_ok else 'failed'} (prior Card V2 run)",
                details={"code_fails": list(row.get("code_fails") or [])},
            )
            j = row.get("judge") or {}
            p_cases.append(CaseRecord(
                case_id=cid,
                story=story,
                **ident,
                dataset="anbu_real_prior32",
                split=split,
                language=_infer_language(story),
                category=kind,
                ambiguity="ambiguous" if cid in KNOWN_AMBIGUOUS_IDS else "definite",
                reply_group=SHARED_REPLY_GROUPS.get(cid),
                stages=p_stages,
                final_pass=bool(dl_ok) if (judged and dl_ok is not None) else None,
                ungraded=not judged,
                code_fails=list(row.get("code_fails") or []),
                invented=j.get("invented"),
                judge_reason=str(j.get("reason") or ""),
                judge_source="codex_prior32",
                leak_checks=LeakChecks(),  # all None (not evaluated on historical import)
                draft_vs_final=DraftVsFinal(
                    first_draft_pass=None,
                    final_pass=bool(dl_ok) if (judged and dl_ok is not None) else None,
                    effect="unknown",
                ),
                private={
                    "ask": str(row.get("ask") or ""),
                    "expect": str(row.get("expect") or ""),
                    "final_reply": str(row.get("reply") or ""),
                    "memory_note": str(row.get("card") or ""),
                },
            ))
        prior_run = diagnose_run(EvalRun(
            run_id="anbu-card-v2-prior32",
            created_at=now_iso,
            commit="48da8f19+",
            engine="card_v2",
            reply_model="google/gemini-3.1-flash-lite",
            extraction_model="google/gemini-3.5-flash-lite",
            judge_model="google/gemini-3.8-flash",
            mode="import_codex",
            dataset="anbu_real_prior32",
            dataset_version=hash_dataset(sorted(c.case_id for c in p_cases)),
            prompt_version="historical_unknown",
            selected_cases=[c.case_id for c in p_cases],
            note="Historical Card V2 `[card_v2] rest 6` record (32 of 51 checks available). Earlier 19-check batch lacks case-level JSON.",
            cases=p_cases,
        ))

    return filtered_run, draft_run, prior_run


def _load_stories_for_dry(stories_dir: pathlib.Path | None = None) -> tuple[list[dict[str, Any]], str, str | None]:
    """Return `(stories, source_label, error_or_none)`.

    - If `stories_dir` was explicitly provided by the caller and is missing/empty, return an explicit error
      (NEVER silently fall back to synthetic fixtures!).
    - Only fall back to built-in synthetic fixtures when no `--stories-dir` was given and `real_stories/` is absent.
    """
    if stories_dir is not None:
        if not stories_dir.exists():
            return [], str(stories_dir), f"Specified --stories-dir does not exist: {stories_dir}"
        files = sorted(stories_dir.glob("*.json"))
        if not files:
            return [], str(stories_dir), f"Specified --stories-dir contains no .json files: {stories_dir}"
        return [_load_json(f) for f in files], str(stories_dir), None

    if REAL_STORIES_DIR.exists():
        files = sorted(REAL_STORIES_DIR.glob("*.json"))
        if files:
            return [_load_json(f) for f in files], str(REAL_STORIES_DIR), None
    if FIXTURES_PATH.exists():
        _, synth = load_synthetic_cases(FIXTURES_PATH)
        return synth, str(FIXTURES_PATH), None
    return [], str(REAL_STORIES_DIR), "No real_stories/ or synthetic fixtures found."


def _default_missing_notes() -> list[str]:
    return [
        "Historical hand-selected runs (35/51 and 37/51) bypassed extraction, validation, storage, and retrieval; matched end-to-end replay is required to score stages 1–4 accurately.",
        "Card V2's historical 36/51 total combines two batches; case-level JSON exists for 32/51 (`prior32.json`, 19/32) but NOT for the earlier 19-check batch (`rahul;meena;kala`, 17/19).",
        "Leak checks (`future_msg`, `cross_tenant`, `cross_user`, `deleted_resurfaced`) are reported as `not_evaluated` on historical imports because recordings bypassed storage/replay; synthetic 7-stage runs evaluate all 5 checks.",
        "Latest `save-latest.md` reports 222/251 gold items saved, marked **INVALID RUN** because 2 audit calls failed (`anbu-hemala`, `anbu-manjari`).",
        "Production `trace.py` currently drops `friend_guard` rule names silently (`_clean()` allowlist), and `_friend_finish()` rewrites are unlogged.",
        "In the working tree, `memory_card.validate_ops()` does not return per-op rejection reasons, and `card_v2/extract.py` discards `dropped`/`unquoted` counts.",
        "No real AstroTamil/Jothidar Tamil or Kelir production conversations exist yet; Anbu Playground chats belong to Anril AI Tech and serve only as a companion proxy benchmark.",
        "Migration 396 doubles `gemini-3.8-flash` rates on 2027-01-01; embedding model rates (`gemini-embedding-2`, `jina-embeddings-v5-text-small`) are not seeded in migrations and are flagged as `unknown` in cost estimates.",
    ]


def _default_phase2_notes() -> list[str]:
    return [
        "First, keep Gemini 3.1 Flash Lite, verified notes, and 50-message history fixed; test narrower reply filters offline against saved drafts to recover the 4 lost passes (`anbu-kala-05`, `anbu-manjari-04`, `anbu-meena-08`, `anbu-person-03`) without regressing the 2 rescued passes (`anbu-manjari-03`, `anbu-manjari-08`).",
        "Compare the current reply prompt against a shorter prompt making language priority explicit (app override > latest explicit user request > agent default) and handling recent distress context appropriately.",
        "Freeze one reply configuration before Phase 3/4 matched Card vs Card V2 vs improved Anril vs Mem0 comparisons.",
        "Before any new paid run, run `--mode dry` with effective-date pricing and wait for explicit approval of calls, INR estimate, and spending cap.",
    ]


def _save_run_json(run: EvalRun, path: pathlib.Path, *, include_private: bool = False) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run.to_dict(include_private=include_private), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _csv_set(raw: str | None) -> set[str] | None:
    if not raw:
        return None
    items = {x.strip() for x in raw.split(",") if x.strip()}
    return items or None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Anril unified 7-stage companion memory evaluator")
    ap.add_argument("--import-codex", type=pathlib.Path, default=None, help="Import recorded codex reports offline (₹0)")
    ap.add_argument("--mode", choices=("offline", "synthetic", "dry", "live"), default="offline")
    ap.add_argument("--engine", default=None, help="Memory adapter: card, manual_notes, mem0, anril_v3")
    ap.add_argument("--stories-dir", type=pathlib.Path, default=None, help="Override stories directory for --mode dry")
    ap.add_argument("--recording", type=pathlib.Path, default=None, help="Optional JSONL recording cache for --mode dry")
    ap.add_argument("--only", default=None, help="Comma-separated story IDs")
    ap.add_argument("--case", default=None, help="Comma-separated check IDs")
    ap.add_argument("--split", default=None, help="Comma-separated splits: tune,holdout,unseen")
    ap.add_argument("--kind", default=None, help="Comma-separated categories")
    ap.add_argument("--reply-model", default=None)
    ap.add_argument("--extraction-model", default=None)
    ap.add_argument("--judge-model", default=None)
    ap.add_argument("--pricing-date", default=None, help="Effective date YYYY-MM-DD for pricing lookup")
    ap.add_argument("--compare", nargs=2, type=pathlib.Path, default=None, help="Compare two saved run JSONs")
    ap.add_argument("--run-fault-suite", action="store_true", help="Run real 7-stage fault-injection integration suite (₹0)")
    ap.add_argument("--max-inr", type=float, default=0.0, help="Hard INR spending cap (required >0 for --mode live)")
    ap.add_argument("--out-dir", type=pathlib.Path, default=RESULTS_DIR)
    args = ap.parse_args(argv)

    try:
        from app.services import token_meter
        token_meter.mark_process_as_testing()
    except Exception:
        pass

    case_filter = _csv_set(args.case)
    story_filter = _csv_set(args.only)
    split_filter = _csv_set(args.split)
    kind_filter = _csv_set(args.kind)

    if args.compare:
        run_a = EvalRun.from_dict(_load_json(args.compare[0]))
        run_b = EvalRun.from_dict(_load_json(args.compare[1]))
        md = render_comparison_markdown(run_a, run_b)
        out = args.out_dir / "unified-comparison.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        print(f"Wrote {out}")
        return 0

    if args.run_fault_suite:
        with block_live_io():
            results = run_fault_injection_suite()
        report_md = render_fault_injection_report(results)
        out = args.out_dir / "fault-injection-report.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report_md, encoding="utf-8")
        passed = sum(1 for r in results if r["detected"])
        print(f"Fault injection: {passed}/{len(results)} scenarios detected -> {out}")
        return 0 if passed == len(results) else 1

    if args.mode == "synthetic":
        if args.engine is not None:
            requested = args.engine.strip().lower()
            if requested in ("mem0", "anril_v3"):
                print(
                    f"REFUSED: --mode synthetic does not support unimplemented engine {args.engine!r}. "
                    "Omit --engine (or pass 'simulated') to run the synthetic 7-stage fixture pipeline.",
                    file=sys.stderr,
                )
                return 2
            if requested not in ("simulated", "simulated_7stage"):
                print(
                    f"REFUSED: --mode synthetic uses the simulated 7-stage fixture runner, not {args.engine!r}. "
                    "Omit --engine or pass 'simulated'.",
                    file=sys.stderr,
                )
                return 2
        try:
            with block_live_io():
                run = run_synthetic_suite(
                    case_filter=case_filter,
                    split_filter=split_filter,
                    kind_filter=kind_filter,
                    engine_name="simulated_7stage",
                    commit=history.commit(),
                    dirty_files=_dirty_files(),
                )
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        out_dir = args.out_dir
        runs_dir = out_dir / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        run_md = render_markdown(run)
        # Write immutable per-run artifacts so simultaneous/repeated experiments never overwrite each other.
        run_md_path = runs_dir / f"{run.run_id}.md"
        run_md_path.write_text(run_md, encoding="utf-8")
        run_csv_path = write_csv(run, runs_dir / f"{run.run_id}.csv")
        # Maintain convenience latest-report aliases.
        md_path = out_dir / "unified-synthetic-latest.md"
        md_path.write_text(run_md, encoding="utf-8")
        csv_path = write_csv(run, out_dir / "unified-synthetic-cases.csv")
        print(f"Wrote {run_md_path} (alias: {md_path})")
        print(f"Wrote {run_csv_path} (alias: {csv_path})")
        return 0

    if args.mode == "dry":
        adapter = get_adapter(args.engine or "card", extraction_model=args.extraction_model)
        stories, source_label, load_err = _load_stories_for_dry(args.stories_dir)
        if load_err:
            print(f"ERROR: {load_err}", file=sys.stderr)
            return 2
        quote = estimate_run_cost(
            stories,
            engine=adapter.name,
            case_filter=case_filter,
            story_filter=story_filter,
            split_filter=split_filter,
            kind_filter=kind_filter,
            reply_model=args.reply_model,
            extraction_model=args.extraction_model,
            judge_model=args.judge_model,
            on=args.pricing_date,
            recording_path=args.recording,
        )
        quote["dataset_source"] = source_label
        quote["adapter_implemented"] = getattr(adapter, "is_implemented", True)
        print(json.dumps(quote, indent=2))
        if quote["status"] != "ok":
            return 2
        if args.max_inr:
            if not quote.get("pricing_complete", False):
                print(
                    f"REFUSED: pricing incomplete (unknown operations: {quote.get('unknown_priced_operations')}); "
                    f"cannot guarantee --max-inr ₹{args.max_inr}.",
                    file=sys.stderr,
                )
                return 2
            if (quote.get("estimated_inr") or 0.0) > args.max_inr:
                print(f"REFUSED: estimated ₹{quote['estimated_inr']} exceeds --max-inr ₹{args.max_inr}", file=sys.stderr)
                return 2
        return 0

    if args.mode == "live":
        if args.max_inr <= 0:
            print("REFUSED: --mode live requires an explicit --max-inr <cap> after approval.", file=sys.stderr)
            return 2
        print("Live unified replay is disabled in Phase 1; run --mode dry for a cost quote first.", file=sys.stderr)
        return 2

    if args.import_codex:
        with block_live_io():
            filtered_run, draft_run, prior_run = import_codex_runs(
                args.import_codex,
                case_filter=case_filter,
                story_filter=story_filter,
                split_filter=split_filter,
                kind_filter=kind_filter,
            )
        cmp_draft_vs_filtered = compare_runs(draft_run, filtered_run)
        out_dir = args.out_dir
        priv_dir = out_dir / "private"

        _save_run_json(filtered_run, priv_dir / "run-manual-filtered.private.json", include_private=True)
        _save_run_json(draft_run, priv_dir / "run-manual-first-draft.private.json", include_private=True)
        if prior_run:
            _save_run_json(prior_run, priv_dir / "run-card-v2-prior32.private.json", include_private=True)

        extra_blocks = []
        if prior_run:
            cmp_prior = compare_runs(prior_run, filtered_run)
            g = cmp_prior["graded_shared"]
            extra_blocks.append(
                "## Cross-Check vs Prior Card V2 Batch (`prior32.json`)\n\n"
                f"- **Matched graded cases:** {g} (selected: A={cmp_prior['selected_a']}, B={cmp_prior['selected_b']}; unmatched: A={len(cmp_prior['only_in_a'])}, B={len(cmp_prior['only_in_b'])}; ungraded: {len(cmp_prior['ungraded_shared'])}; provider errors: {len(cmp_prior['provider_error_shared'])})\n"
                f"- **Score:** Card V2 `{cmp_prior['a_graded_pass']}/{g}` vs hand-selected `{cmp_prior['b_graded_pass']}/{g}` "
                f"(diff `{cmp_prior['score_diff']:+d}`; both pass: {len(cmp_prior['both_pass'])}, both fail: {len(cmp_prior['both_fail'])}, "
                f"improved: {len(cmp_prior['improvements'])}, regressed: {len(cmp_prior['regressions'])}).\n"
                "- Different memory inputs and sampling times; directional reference only."
            )

        md_path = out_dir / "unified-latest.md"
        md_path.write_text(
            render_markdown(
                filtered_run,
                comparison=cmp_draft_vs_filtered,
                missing_notes=_default_missing_notes(),
                phase2_notes=_default_phase2_notes(),
                extra_sections=extra_blocks,
            ),
            encoding="utf-8",
        )
        csv_path = write_csv(filtered_run, out_dir / "unified-cases.csv")

        cmp_md = render_comparison_markdown(draft_run, filtered_run, cmp_draft_vs_filtered)
        if prior_run:
            cmp_md += "\n---\n\n" + render_comparison_markdown(prior_run, filtered_run)
        cmp_path = out_dir / "unified-comparison.md"
        cmp_path.write_text(cmp_md, encoding="utf-8")

        appendix_path = write_private_appendix(filtered_run, priv_dir / "unified-appendix.md")

        print(f"Wrote {md_path}")
        print(f"Wrote {csv_path}")
        print(f"Wrote {cmp_path}")
        print(f"Wrote {appendix_path} (gitignored)")
        return 0

    print("Specify --import-codex <dir>, --mode synthetic, --run-fault-suite, --mode dry, or --compare <a.json> <b.json>.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
