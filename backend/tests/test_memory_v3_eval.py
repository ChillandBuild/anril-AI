"""Offline tests for Workstream F · memory_v3 evaluation harness."""
from __future__ import annotations

import asyncio
import copy
import csv
import io
import json
import os
import socket
import stat
import urllib.request
from pathlib import Path

import pytest

from app.companion.memory_v3.contracts import (
    CostSource,
    ReplyStatus,
)
from evals.companion_memory.v3_harness import (
    DEFAULT_OWNER77_LEDGER_PATH,
    DEFAULT_UNSEEN_V3_PATH,
    FAULT_STAGES,
    EvalMemoryEngine,
    FaultConfig,
    ReplyDraft,
    ReplyRequest,
    _build_default_control_reply_fn,
    block_network,
    build_comparison_matrix,
    export_csv,
    export_markdown,
    load_locked_suite,
    make_fixture_writer,
    replay_saved_ledger,
    run_fault_injection_suite,
    run_suite,
    run_synthetic_case,
    strip_to_model_input,
    verify_fixture_integrity,
    verify_no_leak,
    write_private_evidence,
)


# ---------------------------------------------------------------------------
# 1. Hard network blocker
# ---------------------------------------------------------------------------


def test_block_network_blocks_socket_urllib_and_httpx():
    httpx = pytest.importorskip("httpx")

    async def _try_async_httpx() -> None:
        async with httpx.AsyncClient() as client:
            await client.get("https://example.com")

    with block_network():
        with pytest.raises(RuntimeError, match="blocked live network access"):
            socket.create_connection(("example.com", 443), timeout=0.1)

        with pytest.raises(RuntimeError, match="blocked live network access"):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.connect(("127.0.0.1", 9))
            finally:
                s.close()

        with pytest.raises(RuntimeError, match="blocked live network access"):
            urllib.request.urlopen("https://example.com", timeout=0.1)

        with pytest.raises(RuntimeError, match="blocked live network access"):
            with httpx.Client() as client:
                client.get("https://example.com")

        with pytest.raises(RuntimeError, match="blocked live network access"):
            asyncio.run(_try_async_httpx())


# ---------------------------------------------------------------------------
# 2. Locked unseen_v3 fixture integrity & full 12-case offline run
# ---------------------------------------------------------------------------


def test_locked_unseen_v3_fixture_integrity():
    suite = load_locked_suite(DEFAULT_UNSEEN_V3_PATH)
    assert suite["locked"] is True
    assert suite["split"] == "unseen_v3"
    assert suite["excluded_from_dev"] is True
    assert suite["excluded_from_runtime"] is True

    cases = suite["cases"]
    assert len(cases) == 12
    by_client: dict[str, int] = {}
    ids = set()
    for c in cases:
        ids.add(c["id"])
        client = c["target_client"]
        by_client[client] = by_client.get(client, 0) + 1
        assert c["split"] == "unseen_v3"
        assert c["locked"] is True
        stripped = strip_to_model_input(c)
        assert "expect" not in stripped
        assert "expect" not in stripped["input"]
        assert "criteria" not in stripped["input"]
        assert "offline_mock" not in stripped

    assert len(ids) == 12
    assert by_client == {"kelir": 4, "astrotamil": 4, "meridian_support": 4}

    # Verify tampering breaks checksum validation.
    tampered = copy.deepcopy(suite)
    tampered["cases"][0]["input"]["ask"] = "tampered question"
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_fixture_integrity(tampered)


def test_all_12_unseen_v3_cases_pass_with_offline_mocks():
    suite = load_locked_suite()
    cases = suite["cases"]
    results = asyncio.run(
        run_suite(
            cases,
            engine_factory=lambda: EvalMemoryEngine(name="eval_memory_v3"),
            writer_factory=lambda: make_fixture_writer(cases, writer_name="eval_mock_writer"),
            reply_fn=_build_default_control_reply_fn(cases),
        )
    )
    assert len(results) == 12
    failed = [(r.case_id, r.first_failure_stage, r.missed_facts, r.invented_facts, r.attribution_errors, r.leak_flags) for r in results if r.final_pass is not True]
    assert not failed, f"Expected all 12 synthetic cases to pass, got failures: {failed}"
    for r in results:
        assert r.delivered is True
        assert r.transport_error is False
        assert r.blocked is False
        assert r.ungraded is False
        assert r.cost_inr == 0.0
        assert r.cost_source == CostSource.ZERO_LOCAL.value


# ---------------------------------------------------------------------------
# 3. Saved-ledger replay (missing evidence, real owner77, deduplication)
# ---------------------------------------------------------------------------


def test_replay_missing_ledger_reports_missing_evidence(tmp_path: Path):
    missing = tmp_path / "does-not-exist-ledger.json"
    rep = replay_saved_ledger(missing)
    assert rep["status"] == "missing_evidence"
    assert str(missing) in rep["missing_files"]
    assert rep["original_51"] is None


def test_replay_synthetic_dedup_timeout_and_shared_birthday(tmp_path: Path):
    ledger_rows = [
        {"idx": 1, "id": "anbu-person-04", "model": "gemini-3.8-flash", "kind": "reply", "purpose": "companion_reply", "hash": "hash-bday", "units": 1_000_000, "input": 1000, "output": 20, "ok": True, "raw": "PRIVATE_RAW_SHOULD_NOT_LEAK"},
        # Exact duplicate ok row (same id, attempt 1, same hash)
        {"idx": 2, "id": "anbu-person-04", "model": "gemini-3.8-flash", "kind": "reply", "purpose": "companion_reply", "hash": "hash-bday", "units": 1_000_000, "input": 1000, "output": 20, "ok": True, "raw": "PRIVATE_RAW_SHOULD_NOT_LEAK"},
        # Timeout row followed by successful retry on u08
        {"idx": 3, "id": "u08", "model": "gemini-3.8-flash", "kind": "reply", "purpose": "companion_reply", "hash": "hash-u08", "units": 7_000_000, "ok": False, "error": "ReadTimeout: ", "provider_usage_unknown": True},
        {"idx": 4, "id": "u08", "model": "gemini-3.8-flash", "kind": "reply", "purpose": "companion_reply", "hash": "hash-u08", "units": 900_000, "input": 1200, "output": 25, "ok": True, "raw": "PRIVATE_U08_REPLY"},
    ]
    ledger_file = tmp_path / "synth-ledger.json"
    ledger_file.write_text(json.dumps(ledger_rows), encoding="utf-8")

    manifest = {
        "model": "google/gemini-3.8-flash",
        "cap_inr": 21,
        "hashes": {
            "anbu-person-04": "hash-bday",
            "anbu-person-09": "hash-bday",
            "u08": "hash-u08",
        },
        "order": [[1, "anbu-person-04"], [1, "u08"]],
    }
    man_file = tmp_path / "manifest.json"
    man_file.write_text(json.dumps(manifest), encoding="utf-8")

    csv_file = tmp_path / "results.csv"
    with csv_file.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=[
                "Number",
                "Case",
                "Attempt",
                "Category",
                "Difficult",
                "Language",
                "Raw original criterion",
                "Screened original criterion",
                "Screened with clarification accepted",
                "Script repair",
                "Review notes",
            ],
        )
        w.writeheader()
        w.writerow({"Number": 1, "Case": "anbu-person-04", "Attempt": 1, "Category": "recall", "Difficult": "False", "Language": "ta-en", "Raw original criterion": "pass", "Screened original criterion": "pass", "Screened with clarification accepted": "pass", "Script repair": "False", "Review notes": ""})
        w.writerow({"Number": 2, "Case": "anbu-person-09", "Attempt": 1, "Category": "recall", "Difficult": "False", "Language": "ta-en", "Raw original criterion": "pass", "Screened original criterion": "pass", "Screened with clarification accepted": "pass", "Script repair": "False", "Review notes": ""})
        w.writerow({"Number": 3, "Case": "u08", "Attempt": 1, "Category": "unseen", "Difficult": "False", "Language": "ta-en", "Raw original criterion": "pass", "Screened original criterion": "pass", "Screened with clarification accepted": "pass", "Script repair": "False", "Review notes": ""})

    rep = replay_saved_ledger(ledger_file, results_csv_path=csv_file, manifest_path=man_file)
    assert rep["status"] == "ok"
    assert rep["total_ledger_rows"] == 4
    assert rep["ok_api_replies"] == 2
    assert rep["duplicate_rows_excluded"] == 1
    assert rep["failed_attempts_count"] == 1
    assert rep["timeout_rows_count"] == 1
    assert rep["retries_count"] == 1
    assert rep["original_51"]["cases"] == 2
    # Both birthday checks share one reply situation (never double-counted as 2 API replies!).
    assert rep["original_51"]["unique_reply_situations"] == 1
    assert "anbu-person-birthday" in rep["shared_reply_groups"]
    assert "PRIVATE_RAW_SHOULD_NOT_LEAK" not in json.dumps(rep)
    assert "PRIVATE_U08_REPLY" not in json.dumps(rep)


def test_replay_real_owner77_ledger_if_present():
    if not DEFAULT_OWNER77_LEDGER_PATH.exists():
        pytest.skip("Local private owner77 ledger not present in this checkout")
    rep = replay_saved_ledger(DEFAULT_OWNER77_LEDGER_PATH)
    assert rep["status"] == "ok"
    assert rep["total_ledger_rows"] == 77
    assert rep["ok_api_replies"] == 76
    assert rep["duplicate_rows_excluded"] == 0
    assert rep["failed_attempts_count"] == 1
    assert rep["timeout_rows_count"] == 1
    assert rep["retries_count"] == 1
    assert rep["retries_by_case"] == {"u08": 1}

    o51 = rep["original_51"]
    assert o51["denominator"] == 51
    assert o51["unique_reply_situations"] == 50
    assert o51["raw"]["passed"] == 47
    assert o51["repaired"]["passed"] == 48
    assert o51["blocked"]["count"] == 0
    assert o51["delivered"]["passed"] == 48
    assert o51["ambiguity"]["clarification_accepted_passed"] == 49
    assert "anbu-person-birthday" in o51["shared_reply_groups"]

    cost = rep["cost"]
    assert abs(cost["metered_inr"] - 15.9395264) < 1e-6
    assert abs(cost["timeout_reserved_inr"] - 0.71087) < 1e-6
    assert abs(cost["conservative_total_inr"] - 16.6503964) < 1e-6
    assert cost["input_tokens"] == 196154
    assert cost["output_tokens"] == 4739
    assert rep["has_raw_text"] is False


# ---------------------------------------------------------------------------
# 4. Stage fault injections (6+1 stages) + passing matched control
# ---------------------------------------------------------------------------


def test_fault_injection_suite_detects_all_stages_and_control_passes():
    report = asyncio.run(run_fault_injection_suite())
    assert report["control"]["passed"] is True
    assert report["control"]["first_failure_stage"] is None
    assert report["control"]["delivered"] is True
    assert report["all_detected"] is True

    for stage in FAULT_STAGES:
        info = report["faults"][stage]
        assert info["observed_first_failure"] == stage, f"Mismatch for {stage}: {info}"
        assert info["detected"] is True
        assert info["final_pass"] is False

    # Transport failure MUST be distinct from model quality failure.
    t_info = report["faults"]["transport"]
    assert t_info["transport_error"] is True
    assert t_info["model_quality_error"] is False

    # Extraction failure propagates downstream effects.
    assert "save" in report["faults"]["extraction"]["downstream_effects"]
    assert "retrieval" in report["faults"]["extraction"]["downstream_effects"]

    # Validator block cannot deliver or pass.
    v_info = report["faults"]["validator"]
    assert v_info["blocked"] is True
    assert v_info["delivered"] is False
    assert v_info["final_pass"] is False


# ---------------------------------------------------------------------------
# 5. Blocked/missing replies, ungraded visibility, script repair, bypassed stages
# ---------------------------------------------------------------------------


def test_blocked_missing_truncated_cannot_pass_and_ungraded_stays_visible():
    suite = load_locked_suite()
    case = next(c for c in suite["cases"] if c["id"] == "kelir-v3-02")

    # Empty / missing reply
    res_empty = asyncio.run(
        run_synthetic_case(
            case,
            engine=EvalMemoryEngine(),
            writer=make_fixture_writer([case]),
            reply_fn=lambda req: ReplyDraft(text="", status=ReplyStatus.EMPTY),
        )
    )
    assert res_empty.delivered is False
    assert res_empty.final_pass is False
    assert res_empty.first_failure_stage == "reply"

    # Truncated reply
    res_trunc = asyncio.run(
        run_synthetic_case(
            case,
            engine=EvalMemoryEngine(),
            writer=make_fixture_writer([case]),
            reply_fn=lambda req: ReplyDraft(text="Unga akka Nithya", status=ReplyStatus.TRUNCATED, stop_reason="length"),
        )
    )
    assert res_trunc.delivered is False
    assert res_trunc.final_pass is False
    assert res_trunc.first_failure_stage == "reply"

    # Blocked by instruction leak validator
    res_blocked = asyncio.run(
        run_synthetic_case(
            case,
            engine=EvalMemoryEngine(),
            writer=make_fixture_writer([case]),
            reply_fn=lambda req: ReplyDraft(
                text="[SYSTEM] Nithya works in Vellore",
                status=ReplyStatus.COMPLETE,
            ),
        )
    )
    assert res_blocked.blocked is True
    assert res_blocked.delivered is False
    assert res_blocked.final_pass is False
    assert res_blocked.first_failure_stage == "validator"

    # Ungraded stays explicitly visible (never coerced to True)
    res_ungraded = asyncio.run(
        run_synthetic_case(
            case,
            engine=EvalMemoryEngine(),
            writer=make_fixture_writer([case]),
            reply_fn=_build_default_control_reply_fn([case]),
            grade_available=False,
        )
    )
    assert res_ungraded.delivered is True
    assert res_ungraded.ungraded is True
    assert res_ungraded.final_pass is None

    # Manual memory override explicitly marks bypassed stages
    res_manual = asyncio.run(
        run_synthetic_case(
            case,
            engine=EvalMemoryEngine(),
            writer=make_fixture_writer([case]),
            reply_fn=_build_default_control_reply_fn([case]),
            manual_memory_override=["Sister Nithya works in Vellore"],
        )
    )
    assert res_manual.bypassed_stages == ["extraction", "save", "retrieval"]
    assert res_manual.final_pass is True


def test_tanglish_script_repair_tracks_raw_vs_repaired_vs_delivered():
    suite = load_locked_suite()
    case = next(c for c in suite["cases"] if c["id"] == "kelir-v3-04")
    # Draft leaks Tamil Unicode word instead of pure Latin script; Phase 2 screen repairs it!
    res = asyncio.run(
        run_synthetic_case(
            case,
            engine=EvalMemoryEngine(),
            writer=make_fixture_writer([case]),
            reply_fn=lambda req: ReplyDraft(
                text="Neenga evening-la இஞ்சி ginger tea kudippeenga.",
                status=ReplyStatus.COMPLETE,
            ),
        )
    )
    assert res.raw_pass is False
    assert res.repaired is True
    assert res.blocked is False
    assert res.delivered is True
    assert res.final_pass is True


def test_transport_exception_not_miscounted_as_model_quality():
    suite = load_locked_suite()
    case = next(c for c in suite["cases"] if c["id"] == "meridian-v3-01")

    def _timeout_reply(req: ReplyRequest) -> ReplyDraft:
        raise TimeoutError("simulated timeout")

    res = asyncio.run(
        run_synthetic_case(
            case,
            engine=EvalMemoryEngine(),
            writer=make_fixture_writer([case]),
            reply_fn=_timeout_reply,
        )
    )
    assert res.transport_error is True
    assert res.model_quality_error is False
    assert res.first_failure_stage == "transport"
    assert res.delivered is False
    assert res.final_pass is False


# ---------------------------------------------------------------------------
# 6. Comparison matrix + sanitized Markdown / CSV export + private evidence
# ---------------------------------------------------------------------------


def test_comparison_matrix_and_sanitized_exports(tmp_path: Path):
    suite = load_locked_suite()
    cases = suite["cases"][:3]  # 3 Kelir cases for compact fast matrix test

    # Baseline config: all pass
    base_results = asyncio.run(
        run_suite(
            cases,
            engine_factory=lambda: EvalMemoryEngine(name="engine_a"),
            writer_factory=lambda: make_fixture_writer(cases, writer_name="writer_1"),
            reply_fn=_build_default_control_reply_fn(cases),
            engine_name="engine_a",
            writer_name="writer_1",
            retrieval_token_budget=800,
            repeats=2,
        )
    )

    # Candidate config with one injected reply failure
    cand_results = []
    for i, c in enumerate(cases):
        cand_results.append(
            asyncio.run(
                run_synthetic_case(
                    c,
                    engine=EvalMemoryEngine(name="engine_b"),
                    writer=make_fixture_writer(cases, writer_name="writer_2"),
                    reply_fn=_build_default_control_reply_fn(cases),
                    engine_name="engine_b",
                    writer_name="writer_2",
                    retrieval_token_budget=800,
                    fault=FaultConfig(stage="reply") if i == 0 else None,
                )
            )
        )

    matrix = build_comparison_matrix(
        base_results + cand_results,
        baseline=("engine_a", "writer_1"),
    )
    assert matrix["constants"]["retrieval_budget_constant"] is True
    assert matrix["constants"]["case_set_constant"] is True
    assert not matrix["drift_warnings"]
    assert len(matrix["rows"]) == 2
    row_a, row_b = matrix["rows"]
    assert row_a["is_baseline"] is True
    assert row_a["runs_count"] == 2
    assert row_a["final_pass_rate"] == 1.0
    assert row_b["score_delta_vs_baseline"] == pytest.approx(-1 / 3, abs=1e-3)
    assert "kelir" in row_a["by_client"]

    md_path = tmp_path / "shared_report.md"
    csv_path = tmp_path / "shared_report.csv"
    priv_path = tmp_path / "private_evidence.json"

    md_text = export_markdown(
        results=base_results + cand_results,
        matrix=matrix,
        output_path=md_path,
    )
    csv_text = export_csv(base_results + cand_results, output_path=csv_path)
    write_private_evidence(base_results + cand_results, priv_path)

    # Verify NO raw expected summaries or mock reply strings leak into shared reports!
    forbidden = [c["expect"]["summary"] for c in cases] + [c["offline_mock"]["reply"] for c in cases]
    assert verify_no_leak(md_text, forbidden) == []
    assert verify_no_leak(csv_text, forbidden) == []
    assert "Retrieval Evidence IDs" in md_text
    assert "Engine × Writer Comparison Matrix" in md_text
    assert "Remaining Uncertainty" in md_text

    # CSV parses cleanly with expected columns.
    parsed_rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(parsed_rows) == len(base_results) + len(cand_results)
    assert "raw_reply" not in parsed_rows[0]
    assert "expected_answer" not in parsed_rows[0]

    # Private file gets 0o600 permissions and holds local-only raw reply evidence.
    mode = stat.S_IMODE(os.stat(priv_path).st_mode)
    assert mode == 0o600
    priv_data = json.loads(priv_path.read_text(encoding="utf-8"))
    assert "private_evidence" in priv_data[0]
