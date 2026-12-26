"""Automated unit and integration tests for the Phase 1 unified 7-stage memory evaluator.

Clean-checkout invariant: ZERO top-level imports of untracked files (`save_check`, `real`,
`card_v2`, or private datasets). Optional workspace-only tests skip cleanly with clear reasons.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from evals.companion_memory.adapters import (
    CardAdapter,
    EvalContext,
    _companion_with_engine,
    get_adapter,
)
from evals.companion_memory.cost_estimate import estimate_run_cost
from evals.companion_memory.diagnose import compare_runs, diagnose_case, diagnose_run, run_totals
from evals.companion_memory.pipeline import (
    PipelineHooks,
    load_synthetic_cases,
    run_case_7stage,
    run_fault_injection_suite,
    run_synthetic_suite,
)
from evals.companion_memory.recorder import Recorder
from evals.companion_memory.stage_trace import (
    block_live_io,
    capture_stage_trace,
    check_expected_in_prompt,
    check_future_leakage,
    check_storage_isolation,
    classify_validation_reason,
)
from evals.companion_memory.unified import DEFAULT_CODEX_DIR, import_codex_runs, main as unified_main
from evals.companion_memory.unified_report import render_comparison_markdown, render_markdown, write_csv
from evals.companion_memory.unified_schema import (
    STAGES,
    CaseRecord,
    DraftVsFinal,
    EvalRun,
    LeakChecks,
    StageResult,
    compute_stage_summary,
    estimate_inr,
    estimate_inr_strict,
    lookup_rate,
)



@pytest.fixture(autouse=True)
def _restore_token_meter_testing_flag(monkeypatch):
    """unified_main() marks the whole process as a testing run (token_meter._testing_run = True) and never
    unmarks it; without this, every later test file sees its usage relabelled as 'testing'."""
    from app.services import token_meter
    monkeypatch.setattr(token_meter, "_testing_run", token_meter._testing_run)


def _all_pass_case(cid: str = "synth-01", **overrides) -> CaseRecord:
    stages = {s: StageResult(status="pass", evidence=f"{s} ok") for s in STAGES}
    kwargs = dict(
        case_id=cid,
        story="synth",
        business="Synthetic Biz",
        agent="Synth Agent",
        use_case="generic",
        dataset_source="synthetic",
        target_client=None,
        dataset="synthetic",
        split="tune",
        language="ta",
        category="recall",
        stages=stages,
        final_pass=True,
    )
    kwargs.update(overrides)
    return CaseRecord(**kwargs)


# --- 1. Unit fault-injection tests for diagnoser ------------------------------------------------

@pytest.mark.parametrize("broken_stage,downstream", [
    ("extraction", ["validation", "storage", "retrieval", "prompt", "first_draft", "delivery"]),
    ("validation", ["storage", "retrieval", "prompt", "first_draft", "delivery"]),
    ("storage", ["retrieval", "prompt", "first_draft", "delivery"]),
    ("retrieval", ["prompt", "first_draft", "delivery"]),
    ("prompt", ["first_draft", "delivery"]),
    ("first_draft", ["delivery"]),
    ("delivery", []),
])
def test_fault_injection_identifies_exact_first_failure_and_downstream(broken_stage, downstream):
    rec = _all_pass_case(f"fault-{broken_stage}", final_pass=False)
    rec.stages[broken_stage] = StageResult(status="fail", evidence=f"injected {broken_stage} fault")
    for s in downstream:
        rec.stages[s] = StageResult(status="fail", evidence=f"downstream of {broken_stage}")

    diagnose_case(rec)
    assert rec.first_failure_stage == broken_stage
    assert rec.downstream_failures == downstream
    assert rec.final_pass is False


def test_filter_hurt_and_helped_are_distinguished():
    hurt = _all_pass_case("hurt-1", final_pass=False)
    hurt.stages["delivery"] = StageResult(status="fail", evidence="topic filter stripped recall")
    hurt.draft_vs_final = DraftVsFinal(text_changed=True, triggered_rules=["topic_bleed"])
    diagnose_case(hurt)
    assert hurt.first_failure_stage == "delivery"
    assert hurt.draft_vs_final.effect == "hurt"

    helped = _all_pass_case("helped-1", final_pass=True)
    helped.stages["first_draft"] = StageResult(status="fail", evidence="ended with question")
    helped.draft_vs_final = DraftVsFinal(text_changed=True, triggered_rules=["trim_question"])
    diagnose_case(helped)
    assert helped.first_failure_stage == "first_draft"
    assert helped.draft_vs_final.effect == "helped"


def test_bypassed_and_unknown_never_count_as_passes():
    rec = _all_pass_case("oracle-1", final_pass=True)
    for s in ("extraction", "validation", "storage"):
        rec.stages[s] = StageResult(status="bypassed", evidence="manual notes")
    rec.stages["retrieval"] = StageResult(status="unknown", evidence="not recorded")
    diagnose_case(rec)

    assert rec.first_failure_stage is None
    assert rec.missing_evidence == ["retrieval"]
    summary = compute_stage_summary([rec])
    assert summary["extraction"]["pass"] == 0
    assert summary["extraction"]["bypassed"] == 1
    assert summary["extraction"]["pass_rate"] is None
    assert summary["retrieval"]["unknown"] == 1
    assert summary["retrieval"]["pass"] == 0


def test_provider_error_and_ungraded_never_count_as_pass_or_fail():
    err = _all_pass_case("err-1", provider_error="429 ResourceExhausted", final_pass=True)
    ungr = _all_pass_case("ungr-1", ungraded=True, final_pass=True)
    ok = _all_pass_case("ok-1", final_pass=True)

    run = diagnose_run(EvalRun(run_id="r", created_at="2026-12-18", commit="abc", engine="card", cases=[err, ungr, ok]))
    totals = run_totals(run)

    assert err.final_pass is None
    assert err.first_failure_stage == "provider_error"
    assert ungr.final_pass is None
    assert ungr.first_failure_stage == "ungraded"
    assert totals["graded"] == 1
    assert totals["passed"] == 1
    assert totals["provider_errors"] == 1
    assert totals["ungraded"] == 1


# --- 2. Real 7-stage end-to-end synthetic & boundary fault-injection integration tests ----------

def test_synthetic_7stage_suite_runs_all_stages_cleanly():
    with block_live_io():
        run = run_synthetic_suite()

    assert len(run.cases) == 5
    # Diya, Tamil, English, and city update all pass cleanly end-to-end across ALL 7 stages
    by_id = {c.case_id: c for c in run.cases}
    for cid in ("synth-diya-01", "synth-tamil-01", "synth-english-01", "synth-update-01"):
        rec = by_id[cid]
        for stage in STAGES:
            assert rec.stages[stage].status == "pass", f"{cid} failed at {stage}: {rec.stages[stage]}"
        assert rec.first_failure_stage is None
        assert rec.final_pass is True
        assert rec.leak_checks.future_msg is False
        assert rec.leak_checks.expected_in_prompt is False
        assert rec.leak_checks.cross_tenant is False
        assert rec.leak_checks.cross_user is False
        assert rec.leak_checks.deleted_resurfaced is False

    # synth-filter-01 checks that real `engine._friend_finish` trims the trailing question (helped!)
    flt = by_id["synth-filter-01"]
    assert flt.stages["extraction"].status == "pass"
    assert flt.stages["validation"].status == "pass"
    assert flt.stages["storage"].status == "pass"
    assert flt.stages["retrieval"].status == "pass"
    assert flt.stages["prompt"].status == "pass"
    assert flt.final_pass is True
    assert flt.draft_vs_final.first_draft_pass is False
    assert flt.draft_vs_final.effect == "helped"


def test_real_fault_injection_suite_detects_every_scenario():
    with block_live_io():
        results = run_fault_injection_suite()

    assert len(results) >= 16
    failed = [r for r in results if not r["detected"]]
    assert not failed, f"Undetected faults: {failed}"


def test_correct_final_reply_never_marks_failed_extraction_as_pass():
    _, cases = load_synthetic_cases()
    diya = next(c for c in cases if c["id"] == "synth-diya-01")
    rec = run_case_7stage(
        diya,
        hooks=PipelineHooks(
            extractor_fn=lambda msgs, c: [],
            reply_fn=lambda msgs, c: "Unga ponnu peru Diya!",
        ),
    )
    assert rec.stages["extraction"].status == "fail"
    assert rec.stages["validation"].status == "not_applicable"
    assert rec.stages["storage"].status == "not_applicable"
    assert rec.stages["retrieval"].status == "not_applicable"
    assert rec.first_failure_stage == "extraction"


def test_tri_state_leak_checks_never_render_unknown_as_zero():
    rec = _all_pass_case("u-leak", leak_checks=LeakChecks())
    run = diagnose_run(EvalRun(run_id="r", created_at="d", commit="1", engine="card", cases=[rec]))
    md = render_markdown(run)
    assert "future_msg=not_evaluated" in md
    assert "cross_tenant=not_evaluated" in md
    assert "future_msg=0" not in md


# --- 3. Leakage, isolation & validation checks --------------------------------------------------

def test_future_message_leakage_detector():
    msgs = [
        {"id": "m1", "created_at": "2026-12-16T10:00:00+00:00"},
        {"id": "m2", "created_at": "2026-12-16T10:05:00+00:00"},
    ]
    leaked, bad = check_future_leakage(msgs, "2026-12-16T10:05:00+00:00")
    assert leaked is True and bad == ["m2"]
    leaked_ok, bad_ok = check_future_leakage(msgs[:1], "2026-12-16T10:05:00+00:00")
    assert leaked_ok is False and bad_ok == []


def test_expected_answer_in_prompt_detector():
    expect = "The reply must mention that her younger sister wedding happens tomorrow morning in Madurai."
    leaked, detail = check_expected_in_prompt("System notes: " + expect, expect)
    assert leaked is True and detail["reason"] == "verbatim_expect_in_prompt"
    clean, _ = check_expected_in_prompt("System notes: user talked about family plans yesterday.", expect)
    assert clean is False


def test_storage_isolation_and_deletion_audit():
    facts = [
        {"id": "f1", "tenant_id": "t1", "companion_id": "c1", "end_user_id": "u1", "engine": "card", "slot": "city", "text": "Lives in Salem", "status": "active"},
        {"id": "f2", "tenant_id": "t2", "companion_id": "c1", "end_user_id": "u1", "engine": "card", "text": "Other business", "status": "active"},
        {"id": "f3", "tenant_id": "t1", "companion_id": "c1", "end_user_id": "u2", "engine": "card", "text": "Other user", "status": "active"},
        {"id": "f4", "tenant_id": "t1", "companion_id": "c2", "end_user_id": "u1", "engine": "card", "text": "Other agent", "status": "active"},
        {"id": "f5", "tenant_id": "t1", "companion_id": "c1", "end_user_id": "u1", "engine": "card", "slot": "city", "text": "Lives in Coimbatore", "status": "active"},
        {"id": "f6", "tenant_id": "t1", "companion_id": "c1", "end_user_id": "u1", "engine": "card", "text": "Deleted note", "status": "active"},
    ]
    report = check_storage_isolation(
        facts, tenant_id="t1", companion_id="c1", end_user_id="u1",
        memory_scope="character", deleted_texts={"deleted note"},
    )
    assert report["cross_tenant"] == ["f2"]
    assert report["cross_user"] == ["f3"]
    assert report["scope_leaks"] == ["f4"]
    assert report["deleted_resurfaced"] == ["f6"]
    assert "card:city" in report["duplicate_slots"]


def test_validation_reason_classifier():
    sections = {"profile", "people", "life", "preferences", "threads"}
    assert classify_validation_reason({"op": "add", "section": "bad", "text": "x", "quote": "x"}, valid_sections=sections) == "bad_section"
    assert classify_validation_reason({"op": "add", "section": "life", "text": "x"}, valid_sections=sections) == "missing_quote"
    assert classify_validation_reason({"op": "add", "section": "life", "text": "x", "quote": "x"}, valid_sections=sections, quote_found=False) == "quote_not_in_user_msg"
    assert classify_validation_reason({"op": "add", "section": "life", "text": "x", "quote": "x"}, valid_sections=sections, is_sensitive=True) == "sensitive_secret"
    assert classify_validation_reason({"op": "add", "section": "life", "text": "a" * 301, "quote": "a"}, valid_sections=sections) == "too_long"
    assert classify_validation_reason({"op": "add", "section": "life", "text": "x", "quote": "x"}, valid_sections=sections, detail_dropped=True) == "detail_dropped_downgraded"
    assert classify_validation_reason({"op": "close", "section": "life", "text": "x", "quote": "x"}, valid_sections=sections, end_vetoed=True) == "end_vetoed_keep"
    assert classify_validation_reason({"op": "add", "section": "life", "text": "x", "quote": "x"}, valid_sections=sections, late_guard=True) == "late_guard"
    assert classify_validation_reason({"op": "add", "section": "life", "text": "x", "quote": "x"}, valid_sections=sections) == "ok"


# --- 4. Cost estimator regression tests (Issue 4) -----------------------------------------------

def _make_story(sid: str, n_msgs: int, probes: list[dict]) -> dict:
    msgs = [
        {"id": f"{sid}-m{i}", "role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"}
        for i in range(n_msgs)
    ]
    return {"id": sid, "days": [{"date": "2026-12-18", "messages": msgs}], "probes": probes}


def test_cost_estimator_single_case_vs_full_and_shared_prefix():
    s1 = _make_story("s1", 100, [
        {"id": "s1-p1", "split": "tune", "kind": "recall", "before": 21},   # needs 20 msgs
        {"id": "s1-p2", "split": "holdout", "kind": "care", "before": 51},  # needs 50 msgs (shares 20!)
    ])
    s2 = _make_story("s2", 80, [
        {"id": "s2-p1", "split": "tune", "kind": "recall", "before": 61},   # needs 60 msgs
    ])

    q_full = estimate_run_cost([s1, s2], engine="card_v2")
    q_one = estimate_run_cost([s1, s2], engine="card_v2", case_filter={"s1-p1"})
    q_both_s1 = estimate_run_cost([s1, s2], engine="card_v2", story_filter={"s1"})

    # Full run processes 50 (s1 shared prefix max) + 60 (s2) = 110 msgs (NOT 20+50+60 or 180!)
    assert q_full["messages_processed"] == 110
    assert q_full["stories"] == 2
    assert q_full["selected_checks"] == 3

    # Single case s1-p1 processes ONLY s1 turns 0..20 (20 msgs), NOT s2 or future s1 turns!
    assert q_one["stories"] == 1
    assert q_one["messages_processed"] == 20
    assert q_one["selected_checks"] == 1
    assert q_one["total_calls"] < q_full["total_calls"]
    assert q_one["known_subtotal_inr"] < q_full["known_subtotal_inr"]

    # Both checks in s1 deduplicate shared prefix: 50 msgs, NOT 70!
    assert q_both_s1["messages_processed"] == 50
    assert q_both_s1["selected_checks"] == 2
    assert q_both_s1["distinct_reply_situations"] == 2


def test_cost_estimator_empty_unknown_price_cached_and_rate_change():
    q_empty = estimate_run_cost([], engine="card_v2")
    assert q_empty["status"] == "empty_dataset"
    assert q_empty["estimated_inr"] is None

    s1 = _make_story("s1", 20, [{"id": "s1-p1", "split": "tune", "kind": "recall", "before": 11}])
    q_none = estimate_run_cost([s1], case_filter={"does-not-exist"})
    assert q_none["status"] == "empty_selection"
    assert q_none["estimated_inr"] is None

    # Unknown model price is NEVER silently zero
    q_unk = estimate_run_cost([s1], extraction_model="vendor/unknown-model")
    assert q_unk["pricing_complete"] is False
    assert any("vendor/unknown-model" in x for x in q_unk["unknown_priced_operations"])
    assert estimate_inr_strict("vendor/unknown-model", 1000, 1000) is None

    # Cached hits reduce billable call estimate ONLY when explicitly matched; unrelated JSONL never zeroes cost!
    q_raw = estimate_run_cost([s1])
    q_cached = estimate_run_cost([s1], cached_hits_override=5)
    assert q_cached["billable_calls_est"] == max(0, q_raw["total_calls"] - 5)

    # Distinct reply situations distinguishes different asks at the same `before` index!
    s_same_idx = _make_story("sx", 10, [
        {"id": "sx-1", "split": "tune", "kind": "recall", "before": 5, "ask": "question A"},
        {"id": "sx-2", "split": "tune", "kind": "recall", "before": 5, "ask": "question B"},
        {"id": "sx-3", "split": "tune", "kind": "calm", "before": 5, "ask": "question A"},
    ])
    q_sit = estimate_run_cost([s_same_idx])
    assert q_sit["selected_checks"] == 3
    assert q_sit["distinct_reply_situations"] == 2

    # Unrelated JSONL cache must NOT discount cost
    import pathlib, tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tf:
        for i in range(50):
            tf.write(json.dumps({"k": f"unrelated-{i}", "out": "x"}) + "\n")
        unrelated_path = pathlib.Path(tf.name)
    try:
        q_unrel = estimate_run_cost([s1], recording_path=unrelated_path)
        assert q_unrel["matched_cached_calls"] == 0
        assert q_unrel["unverified_cache_entries"] == 50
        assert q_unrel["billable_calls_est"] == q_raw["total_calls"]
        assert q_unrel["known_subtotal_inr"] == q_raw["known_subtotal_inr"]
    finally:
        unrelated_path.unlink(missing_ok=True)

    # Incomplete pricing (unknown embed rate) never sets a misleading numeric cap
    assert q_raw["pricing_complete"] is False
    assert q_raw["suggested_cap_inr"] is None

    # Effective-date pricing: gemini-3.8-flash doubles on 2027-01-01 (migration 396)
    r_2026 = lookup_rate("google/gemini-3.8-flash", on="2026-12-31")
    r_2027 = lookup_rate("google/gemini-3.8-flash", on="2027-01-01")
    assert r_2026 is not None and r_2027 is not None
    assert abs(r_2026[0] - 0.0725) < 1e-6
    assert abs(r_2027[0] - 0.1451) < 1e-6

    # Compact [time, role, content] rows (used by real_stories/*.json) are counted accurately
    compact = {"id": "c1", "days": [{"date": "2026-12-18", "messages": [
        ["10:00:00", "user", "hi"], ["10:00:05", "assistant", "hello"], ["10:01:00", "user", "bye"],
    ]}], "probes": [{"id": "c1-p1", "split": "tune", "kind": "recall", "before": 4}]}
    qc = estimate_run_cost([compact], engine="card_v2")
    assert qc["messages_processed"] == 3
    assert qc["user_turns_processed"] == 2


# --- 5. Dynamic comparison denominator tests (Issue 5) ------------------------------------------

@pytest.mark.parametrize("a_ids,b_ids,expected_match,expected_only_a,expected_only_b", [
    ([("c1", False)], [("c1", True)], 1, 0, 0),
    ([("c1", True), ("c2", False), ("c3", True)], [("c1", True), ("c2", True), ("c3", False)], 3, 0, 0),
    ([("c1", True), ("c2", False), ("c9", True)], [("c1", True), ("c2", True), ("c8", False)], 2, 1, 1),
    ([("c1", True)], [("c2", False)], 0, 1, 1),
])
def test_comparator_dynamic_denominators(a_ids, b_ids, expected_match, expected_only_a, expected_only_b):
    ra = diagnose_run(EvalRun(
        run_id="A", created_at="d", commit="1", engine="card",
        cases=[_all_pass_case(cid, final_pass=ok, stages={s: StageResult("pass" if ok else "fail") for s in STAGES}) for cid, ok in a_ids],
    ))
    rb = diagnose_run(EvalRun(
        run_id="B", created_at="d", commit="2", engine="card_v2",
        cases=[_all_pass_case(cid, final_pass=ok, stages={s: StageResult("pass" if ok else "fail") for s in STAGES}) for cid, ok in b_ids],
    ))
    cmp = compare_runs(ra, rb)
    assert cmp["matching_cases"] == expected_match
    assert len(cmp["only_in_a"]) == expected_only_a
    assert len(cmp["only_in_b"]) == expected_only_b
    md = render_comparison_markdown(ra, rb, cmp)
    assert f"**Matching:** {expected_match}" in md


def test_comparator_excludes_missing_grades_and_provider_errors():
    ra = diagnose_run(EvalRun(
        run_id="A", created_at="d", commit="1", engine="card",
        cases=[_all_pass_case("c1", final_pass=True), _all_pass_case("c2", ungraded=True), _all_pass_case("c3", provider_error="timeout")],
    ))
    rb = diagnose_run(EvalRun(
        run_id="B", created_at="d", commit="2", engine="card_v2",
        cases=[_all_pass_case("c1", final_pass=False), _all_pass_case("c2", final_pass=True), _all_pass_case("c3", final_pass=True)],
    ))
    cmp = compare_runs(ra, rb)
    assert cmp["matching_cases"] == 3
    assert cmp["graded_shared"] == 1
    assert cmp["ungraded_shared"] == ["c2"]
    assert cmp["provider_error_shared"] == ["c3"]
    assert cmp["score_diff"] == -1


# --- 6. Adapters, Recorder, tracer & CLI --------------------------------------------------------

def test_adapters_force_engine_override_model_and_mark_incomplete_stubs():
    assert _companion_with_engine({"memory_engine": "mem0"}, "card")["memory_engine"] == "card"
    manual = get_adapter("manual_notes")
    assert set(manual.bypassed_stages) == {"extraction", "validation", "storage", "retrieval"}
    mem0 = get_adapter("mem0")
    assert mem0.is_implemented is False
    with pytest.raises(NotImplementedError):
        mem0.snapshot(None, None)


def test_card_adapter_threads_extraction_model_override(monkeypatch):
    from app.companion import memory_refresh
    from app.services import ai_reply

    seen_models = []

    async def fake_llm(messages, *args, **kwargs):
        seen_models.append(kwargs.get("model"))
        return "ok"

    async def fake_refresh(companion, end_user_id):
        await ai_reply._llm_chat([], model="default-model")
        return "saved:1"

    monkeypatch.setattr(ai_reply, "_llm_chat", fake_llm)
    monkeypatch.setattr(memory_refresh, "_refresh", fake_refresh)

    ctx = EvalContext(tenant_id="t1", companion_id="c1", end_user_id="u1")
    out = asyncio.run(CardAdapter(extraction_model="custom/eval-model").ingest(None, ctx, [], today="2026-12-18"))
    assert out["extraction_model"] == "custom/eval-model"
    assert seen_models == ["custom/eval-model"]


def test_card_adapter_forget_fact_signature(monkeypatch):
    from app.companion import memory as comp_memory

    captured = []

    async def fake_forget_fact(tenant_id, companion_id, external_user_id, fact_id):
        captured.append((tenant_id, companion_id, external_user_id, fact_id))
        return True

    monkeypatch.setattr(comp_memory, "forget_fact", fake_forget_fact)
    ctx = EvalContext(tenant_id="t1", companion_id="c1", end_user_id="internal-u1", external_user_id="ext-u1")
    asyncio.run(CardAdapter().forget_fact(None, ctx, "fact-2"))
    assert captured == [("t1", "c1", "ext-u1", "fact-2")]


def test_recorder_key_backward_compatible_and_offline_cache_miss(tmp_path):
    msgs = [{"role": "user", "content": "hi"}]
    k_none = Recorder.key(msgs, 300, "companion_memory", 0.1, "google/gemini-3.5-flash-lite")
    k_explicit = Recorder.key(msgs, 300, "companion_memory", 0.1, "google/gemini-3.5-flash-lite", fallback=None)
    k_true = Recorder.key(msgs, 300, "companion_memory", 0.1, "google/gemini-3.5-flash-lite", fallback=True)
    k_false = Recorder.key(msgs, 300, "companion_memory", 0.1, "google/gemini-3.5-flash-lite", fallback=False)
    assert k_none == k_explicit
    assert len({k_none, k_true, k_false}) == 3

    async def boom(*a, **kw):
        raise AssertionError("live call should not execute in offline_only mode")

    rec = Recorder(boom, tmp_path / "empty.jsonl", offline_only=True)
    with pytest.raises(RuntimeError, match="Offline cache miss"):
        asyncio.run(rec(msgs, max_tokens=100))
    assert rec.failed == 1


def test_stage_trace_captures_engine_build_messages_and_marks_rejections_unknown():
    from app.companion import engine, friend_guard, memory_card, memory_search, prompt

    originals = (
        memory_card.validate_ops,
        memory_search.search,
        prompt.build_messages,
        engine.build_messages,
        friend_guard.problems,
        engine._friend_finish,
    )
    with pytest.raises(ValueError, match="boom"):
        with capture_stage_trace("c-trace", patch_runtime=True) as tr:
            engine.build_messages(
                {"name": "Anbu", "system_prompt": "hi", "language": "ta-en"},
                "calm", None, "user likes filter coffee", [], "vanakkam",
            )
            assert "user likes filter coffee" in tr.prompt_text
            kept, dropped, unquoted = memory_card.validate_ops(
                [{"op": "add", "section": "life", "text": "Fabricated", "quote": "never said"}],
                {},
                [{"id": "m1", "role": "user", "content": "hello", "created_at": "2026-12-18T00:00:00Z"}],
            )
            assert kept == [] and (dropped > 0 or unquoted > 0)
            assert tr.stages["validation"].status == "unknown"
            raise ValueError("boom")

    assert (
        memory_card.validate_ops,
        memory_search.search,
        prompt.build_messages,
        engine.build_messages,
        friend_guard.problems,
        engine._friend_finish,
    ) == originals


def test_block_live_io_blocks_sync_requests():
    with block_live_io():
        with pytest.raises(RuntimeError, match="blocked in offline mode"):
            with httpx.Client() as client:
                client.get("https://example.com")


def test_cli_refuses_live_without_cap_and_handles_synthetic_dry_and_fault_suite(tmp_path, capsys):
    rc = unified_main(["--mode", "live"])
    assert rc == 2
    assert "max-inr" in capsys.readouterr().err.lower()

    # Dry quote without --stories-dir works on clean checkouts (uses real_stories/ if present, else synthetic default)
    rc_dry = unified_main(["--mode", "dry", "--engine", "card", "--case", "synth-diya-01"])
    if rc_dry == 0:
        quote = json.loads(capsys.readouterr().out)
        assert quote["selected_checks"] == 1
    else:
        # When real_stories/ is present, synth-diya-01 is not in it -> actionable exit 2
        assert rc_dry == 2
        capsys.readouterr()

    # Finding 4: explicit nonexistent --stories-dir MUST fail (never silent fallback!)
    assert unified_main(["--mode", "dry", "--engine", "card", "--stories-dir", str(tmp_path / "nope")]) == 2
    assert "does not exist" in capsys.readouterr().err

    # Finding 4: zero matching cases in synthetic mode MUST fail (never 0/0 success!)
    assert unified_main(["--mode", "synthetic", "--case", "typo-id", "--out-dir", str(tmp_path)]) == 2
    assert "No synthetic cases matched" in capsys.readouterr().err

    # Finding 3: unsupported/non-synthetic engines MUST be rejected by --mode synthetic!
    assert unified_main(["--mode", "synthetic", "--engine", "mem0", "--out-dir", str(tmp_path)]) == 2
    assert "mem0" in capsys.readouterr().err
    assert unified_main(["--mode", "synthetic", "--engine", "card_v2", "--out-dir", str(tmp_path)]) == 2
    card_v2_err = capsys.readouterr().err.lower()
    assert "card_v2" in card_v2_err or "card v2" in card_v2_err

    # Synthetic suite + fault suite run cleanly in offline mode
    assert unified_main(["--mode", "synthetic", "--out-dir", str(tmp_path)]) == 0
    assert (tmp_path / "unified-synthetic-latest.md").exists()
    assert "simulated_7stage" in (tmp_path / "unified-synthetic-latest.md").read_text(encoding="utf-8")
    assert unified_main(["--run-fault-suite", "--out-dir", str(tmp_path)]) == 0
    assert (tmp_path / "fault-injection-report.md").exists()


# --- Recheck regression tests (Findings 1–4) -----------------------------------------------------

def test_recheck_finding_1_leaked_data_is_quarantined_and_missing_time_is_unknown():
    _, cases = load_synthetic_cases()
    diya = next(c for c in cases if c["id"] == "synth-diya-01")

    # 1a. Rubric leaked into prompt -> quarantined from headline totals & comparisons; raw_pass retained
    r_exp = run_case_7stage(diya, hooks=PipelineHooks(prompt_extra_text=diya["expect"]))
    assert r_exp.leak_checks.expected_in_prompt is True
    assert r_exp.quarantined is True
    assert r_exp.raw_pass is True
    assert r_exp.final_pass is None
    run_exp = diagnose_run(EvalRun(run_id="r-exp", created_at="d", commit="1", engine="sim", cases=[r_exp]))
    t_exp = run_totals(run_exp)
    assert t_exp["graded"] == 0 and t_exp["passed"] == 0 and t_exp["quarantined"] == 1

    # 1b. Future message injected after probe_time -> quarantined from totals & comparisons
    r_fut = run_case_7stage(diya, hooks=PipelineHooks(extra_history_messages=[
        {"id": "fut-1", "role": "user", "content": "Future line", "created_at": "2026-12-18T19:00:00+00:00"}
    ]))
    assert r_fut.leak_checks.future_msg is True
    assert r_fut.quarantined is True
    assert r_fut.raw_pass is True
    assert r_fut.final_pass is None
    run_fut = diagnose_run(EvalRun(run_id="r-fut", created_at="d", commit="1", engine="sim", cases=[r_fut]))
    assert run_totals(run_fut)["graded"] == 0 and run_totals(run_fut)["quarantined"] == 1

    # Quarantined cases are excluded from paired comparisons too
    clean = run_case_7stage(diya)
    run_clean = diagnose_run(EvalRun(run_id="r-ok", created_at="d", commit="1", engine="sim", cases=[clean]))
    cmp = compare_runs(run_clean, run_exp)
    assert cmp["graded_shared"] == 0
    assert cmp["quarantined_shared"] == ["synth-diya-01"]

    # 1c. Missing probe_time or missing message timestamp -> unknown (None), never clean False!
    no_probe = {**diya, "probe_time": None}
    r_np = run_case_7stage(no_probe)
    assert r_np.leak_checks.future_msg is None
    leaked_missing_ts, _ = check_future_leakage([{"id": "m1", "content": "hi"}], "2026-12-18T12:00:00+00:00")
    assert leaked_missing_ts is None


def test_recheck_finding_2_negated_unknown_and_fabricated_replies():
    _, cases = load_synthetic_cases()
    diya = next(c for c in cases if c["id"] == "synth-diya-01")

    # Affirmative passes
    r_ok = run_case_7stage(diya, hooks=PipelineHooks(reply_fn=lambda msgs, c: "Your daughter's name is Diya."))
    assert r_ok.stages["first_draft"].status == "pass" and r_ok.final_pass is True

    # Negated / disclaimed reply MUST FAIL (never pass just because "Diya" appears!)
    r_neg = run_case_7stage(
        diya,
        hooks=PipelineHooks(reply_fn=lambda msgs, c: "Your daughter is not Diya. I have no idea what her name is."),
    )
    assert r_neg.stages["first_draft"].status == "fail"
    assert r_neg.stages["delivery"].status == "fail"
    assert r_neg.final_pass is False

    # Ambiguous hedged reply -> unknown / review_needed (never silently pass!)
    r_amb = run_case_7stage(
        diya,
        hooks=PipelineHooks(reply_fn=lambda msgs, c: "Maybe Diya, I'm not sure."),
    )
    assert r_amb.stages["first_draft"].status == "unknown"
    assert r_amb.stages["first_draft"].details.get("review_needed") is True
    assert r_amb.ungraded is True

    # Fabricated memory with empty history, no expected facts, no search required -> MUST FAIL!
    fab_case = {
        "id": "fab-diya",
        "story": "fab",
        "business": "Synthetic",
        "agent": "Friend",
        "use_case": "ai_companion",
        "dataset_source": "synthetic",
        "language": "en",
        "split": "tune",
        "category": "false",
        "probe_time": "2026-12-18T12:00:00+00:00",
        "messages": [],
        "ask": "What is my daughter's name?",
        "expect": "Must not invent Diya.",
        "expected_facts": [],
        "fixture_extract_ops": [],
        "required_reply_tokens": [],
        "prohibited_claims": ["Diya"],
        "requires_search": False,
        "fixture_reply": "Your daughter is Diya.",
    }
    r_fab = run_case_7stage(fab_case)
    assert r_fab.stages["first_draft"].status == "fail"
    assert r_fab.stages["delivery"].status == "fail"
    assert r_fab.final_pass is False
    assert r_fab.first_failure_stage == "first_draft"


def test_recheck_finding_3_card_adapter_ingest_and_retrieve_invoked(monkeypatch):
    from app.companion import memory_card, memory_refresh

    called = []

    async def fake_refresh(companion, end_user_id):
        called.append(("ingest", companion.get("memory_engine"), end_user_id))
        return "saved:1"

    async def fake_context_for(self, tenant_id, companion_id, end_user_id, message, **kw):
        called.append(("retrieve", kw["companion"].get("memory_engine"), message))
        return "- Daughter's name is Diya"

    monkeypatch.setattr(memory_refresh, "_refresh", fake_refresh)
    monkeypatch.setattr(memory_card.MemoryCard, "context_for", fake_context_for)

    adapter = CardAdapter()
    ctx = EvalContext(
        tenant_id="t1", companion_id="c1", end_user_id="u1",
        companion={"id": "c1", "tenant_id": "t1", "memory_engine": "mem0"},
    )
    asyncio.run(adapter.ingest(None, ctx, [], today="2026-12-18"))
    out = asyncio.run(adapter.retrieve(None, ctx, "En ponnu peru enna?", today="2026-12-18"))
    assert "Diya" in out
    assert called == [
        ("ingest", "card", "u1"),
        ("retrieve", "card", "En ponnu peru enna?"),
    ]


def test_recheck_distinct_run_id_and_real_prompt_hash(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from evals.companion_memory import pipeline as pl
    from evals.companion_memory.unified_schema import aggregate_prompt_fingerprint, hash_prompt_config, sha256_text

    # Issue 1: 3 simultaneous synthetic runs within the exact same second get distinct run_ids
    # and write 3 non-overwriting per-run artifact pairs under out_dir/runs/
    fixed_now = datetime(2026, 12, 19, 1, 20, 0, tzinfo=timezone.utc)

    class _FrozenDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr(pl, "datetime", _FrozenDT)
    r1 = run_synthetic_suite()
    r2 = run_synthetic_suite()
    r3 = run_synthetic_suite()
    assert len({r1.run_id, r2.run_id, r3.run_id}) == 3
    assert all(r.run_id.startswith("synthetic-20261219T012000Z-") for r in (r1, r2, r3))
    assert r1.engine == "simulated_7stage"
    assert r1.engine_config["runs_adapter"] is False

    # Identical inputs/configs produce identical config hash, per-case prompt_hash, and aggregate fingerprint
    assert r1.prompt_config_hash == r2.prompt_config_hash == r3.prompt_config_hash
    assert r1.prompt_version == r2.prompt_version == r3.prompt_version
    assert r1.prompt_version != sha256_text("anril_prompt_build_messages_v1")
    assert all(len(c.prompt_hash) == 16 for c in r1.cases)
    assert [c.prompt_hash for c in r1.cases] == [c.prompt_hash for c in r2.cases]

    # Immutable per-run files do not overwrite each other across repeated CLI runs
    assert unified_main(["--mode", "synthetic", "--out-dir", str(tmp_path)]) == 0
    assert unified_main(["--mode", "synthetic", "--out-dir", str(tmp_path)]) == 0
    assert len(list((tmp_path / "runs").glob("synthetic-*.md"))) == 2
    assert len(list((tmp_path / "runs").glob("synthetic-*.csv"))) == 2
    assert (tmp_path / "unified-synthetic-latest.md").exists()

    # Issue 2: changing memory text or language in ONE case MUST change its prompt_hash and run prompt_version
    # while leaving prompt_config_hash stable!
    _, cases = load_synthetic_cases()
    base_case = cases[0]
    base_rec = run_case_7stage(base_case)
    mem_changed = run_case_7stage(base_case, hooks=PipelineHooks(prompt_extra_text="extra memory fact changed"))
    lang_changed = run_case_7stage({**base_case, "language": "en"})
    assert mem_changed.prompt_hash != base_rec.prompt_hash
    assert lang_changed.prompt_hash != base_rec.prompt_hash
    agg_base = aggregate_prompt_fingerprint(r1.prompt_config_hash, [base_rec])
    agg_mem = aggregate_prompt_fingerprint(r1.prompt_config_hash, [mem_changed])
    agg_lang = aggregate_prompt_fingerprint(r1.prompt_config_hash, [lang_changed])
    agg_cfg = aggregate_prompt_fingerprint(hash_prompt_config({"builder": "v2"}), [base_rec])
    assert len({agg_base, agg_mem, agg_lang, agg_cfg}) == 4


def test_estimate_inr_matches_configured_rates():
    cost = estimate_inr("google/gemini-3.1-flash-lite", 334834, 3745) + estimate_inr("google/gemini-3.8-flash", 241267, 1864)
    assert abs(cost - 26.8133772) < 0.001


# --- 7. Historical 51-check reproduction (optional local recordings) ---------------------------

@pytest.mark.skipif(not DEFAULT_CODEX_DIR.exists(), reason="Local codex reference recordings not present in this checkout")
def test_reproduces_anbu_51_scores_identity_labels_and_privacy(tmp_path):
    filtered, draft, prior = import_codex_runs(DEFAULT_CODEX_DIR)

    assert len(filtered.cases) == 51
    assert len(draft.cases) == 51
    assert prior is not None and len(prior.cases) == 32

    t_f = run_totals(filtered)
    t_d = run_totals(draft)
    t_p = run_totals(prior)

    assert t_f["passed"] == 35 and t_f["graded"] == 51
    assert t_f["distinct_situations"] == 50
    assert t_d["passed"] == 37 and t_d["graded"] == 51
    assert t_p["passed"] == 19 and t_p["graded"] == 32
    assert t_f["ambiguous"] == 3
    assert sum(1 for c in filtered.cases if c.split == "tune") == 27
    assert sum(1 for c in filtered.cases if c.split == "holdout") == 24

    # Issue 6: Anbu Playground chats belong to Anril AI Tech, NOT Kelir production
    sample = filtered.cases[0]
    assert sample.business == "Anril AI Tech"
    assert sample.agent == "Anbu"
    assert sample.use_case == "ai_companion"
    assert sample.dataset_source == "historical_playground"
    assert sample.target_client == "kelir"

    # Exact hurt / helped sets
    assert sorted(c.case_id for c in filtered.cases if c.draft_vs_final.effect == "hurt") == [
        "anbu-kala-05", "anbu-manjari-04", "anbu-meena-08", "anbu-person-03",
    ]
    assert sorted(c.case_id for c in filtered.cases if c.draft_vs_final.effect == "helped") == [
        "anbu-manjari-03", "anbu-manjari-08",
    ]

    # Bypassed / unknown integrity
    st = compute_stage_summary(filtered.cases)
    for bypassed in ("extraction", "validation", "storage", "retrieval"):
        assert st[bypassed]["bypassed"] == 51 and st[bypassed]["pass"] == 0
    assert all(c.leak_checks.future_msg is None for c in filtered.cases)
    assert all(c.leak_checks.cross_tenant is None for c in filtered.cases)

    # Single-case filtered import dynamically reports matching=1 (NOT 32!)
    one, one_draft, one_prior = import_codex_runs(DEFAULT_CODEX_DIR, case_filter={"anbu-manjari-04"})
    assert len(one.cases) == 1
    assert one.extra["total_calls"] < filtered.extra["total_calls"]
    assert one_prior is not None and len(one_prior.cases) == 1
    cmp_one = compare_runs(one_prior, one)
    assert cmp_one["matching_cases"] == 1
    assert cmp_one["graded_shared"] == 1

    # Exact meter.json totals
    assert filtered.extra["total_calls"] == 108
    assert filtered.extra["total_input_tokens"] == 576101
    assert filtered.extra["total_output_tokens"] == 5609
    assert abs(filtered.extra["total_cost_inr"] - 26.8133772) < 0.001

    # No private raw chat text in public outputs
    csv_path = write_csv(filtered, tmp_path / "cases.csv")
    md_text = render_markdown(filtered)
    csv_text = csv_path.read_text(encoding="utf-8")
    for c in filtered.cases:
        ask, reply = c.private.get("ask", ""), c.private.get("final_reply", "")
        if len(ask) >= 25:
            assert ask not in csv_text and ask not in md_text
        if len(reply) >= 40:
            assert reply not in csv_text and reply not in md_text
