"""Runs the 6-stage offline memory pipeline evaluation harness and asserts honest verdicts."""

from __future__ import annotations

from evals.memory_pipeline_eval import run_all_stages


def test_six_stage_offline_memory_pipeline_eval(tmp_path):
    report = run_all_stages(tmp_path)
    stages = {s["stage"]: s for s in report["stages"]}
    assert set(stages) == {
        "1_extraction",
        "2_corrections",
        "3_storage",
        "4_retrieval",
        "5_context_assembly",
        "6_reply_grounding",
    }
    for name, st in stages.items():
        assert st["passed"] == st["total"], f"{name} failures: {st['failures']}"
    assert stages["1_extraction"]["metrics"]["pii_leaks"] == 0
    r4 = stages["4_retrieval"]["metrics"]
    assert r4["phase4_mrr"] > r4["baseline_mrr"]
    assert r4["stale_leaks"] == 0
    assert r4["max_latency_ms"] < 50.0
    # Separate honest verdicts: live accuracy & production stay NO-GO until approved real evals pass.
    assert report["verdicts"]["memory_accuracy_live"].startswith("NO-GO")
    assert report["verdicts"]["production_readiness"] == "NO-GO"
