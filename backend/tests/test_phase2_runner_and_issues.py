"""Regression tests for Issues 1-3, blind grading separation, and failure simulations.

All tests run strictly offline under `block_network()` with zero OpenAI/OpenRouter/Gemini spend.
"""
from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

pytest.importorskip("mem0")

from app.companion.memory_v3.structured_writer import (
    STRUCTURED_MAX_TOKENS,
    append_structured_turn_pair,
    format_structured_turn_pair_block,
    validate_and_convert_structured_response,
)
from evals.companion_memory import phase2_causal_eval as ev
from evals.companion_memory.v3_harness import block_network
from tests.fixtures.phase2_synthetic.regression12 import write_regression12


def test_issue3_all_seven_structured_classifications_and_visible_ids():
    # 1. fully_structured (simple standalone preference, NO invented actor/motive!)
    r_full = validate_and_convert_structured_response(
        json.dumps({"memory": [{"id": "0", "semantic": {"action": "Prefers tea without sugar", "evidence_type": "explicit", "source_message_ids": ["m-1"]}}]}),
        allowed_source_ids={"m-1"},
    )
    assert r_full.ok and r_full.stats["fully_structured"] == 1
    assert r_full.item_reports[0].classification == "fully_structured"
    assert r_full.raw_response

    # 2. partially_structured (missing evidence_type)
    r_part = validate_and_convert_structured_response(
        json.dumps({"memory": [{"id": "0", "semantic": {"action": "Likes morning walks"}}]})
    )
    assert r_part.ok and r_part.stats["partially_structured"] == 1
    assert "evidence_type" in r_part.item_reports[0].missing_fields

    # 3. text_only (auto-populated source_message_ids must NOT qualify it!)
    r_text = validate_and_convert_structured_response(
        json.dumps({"memory": [{"id": "0", "text": "Plain text only fact."}]}),
        allowed_source_ids={"m-2"},
        default_source_id="m-2",
    )
    assert not r_text.ok and r_text.stats["text_only"] == 1 and r_text.items == []
    assert any(e.code == "text_only_unstructured" for e in r_text.errors)

    r_ids_only = validate_and_convert_structured_response(
        json.dumps({"memory": [{"id": "0", "text": "Plain text.", "semantic": {"source_message_ids": ["m-2"]}}]}),
        allowed_source_ids={"m-2"},
    )
    assert not r_ids_only.ok and r_ids_only.stats["text_only"] == 1 and r_ids_only.items == []

    # 4. valid_empty
    r_empty = validate_and_convert_structured_response('{"memory": []}')
    assert r_empty.ok and r_empty.stats["valid_empty"] == 1

    # 5. validation_failed (incompatible fields + orphan link_relations + whitespace filler)
    r_incompat = validate_and_convert_structured_response(
        json.dumps(
            {
                "memory": [
                    {
                        "id": "0",
                        "linked_memory_ids": [],
                        "link_relations": {"0": "related"},
                        "semantic": {
                            "action": "Asked for plain packaging",
                            "request_owner": "Brother Vivek",
                            "reason": "Easier to read",
                            "reason_for": "user_request",
                            "condition": "   ",
                        },
                    }
                ]
            }
        )
    )
    assert not r_incompat.ok and r_incompat.stats["validation_failed"] == 1
    codes = {e.code for e in r_incompat.errors}
    assert "incompatible_fields" in codes
    assert "orphan_link_relation" in codes
    assert "whitespace_filler" in codes

    # Incompatible owner: "User's brother" must NOT match _USER_WORD_RE and must be rejected!
    r_bro = validate_and_convert_structured_response(
        json.dumps(
            {
                "memory": [
                    {
                        "id": "0",
                        "semantic": {
                            "action": "Asked for quiet room",
                            "request_owner": "User's brother",
                            "reason": "Needs sleep",
                            "reason_for": "user_request",
                        },
                    }
                ]
            }
        )
    )
    assert not r_bro.ok and any(e.code == "incompatible_fields" for e in r_bro.errors)

    # 6. conversion_failed (monkeypatched renderer crash is logged, never silently swallowed)
    import app.companion.memory_v3.structured_writer as sw

    orig = sw.render_semantic_memory_text
    sw.render_semantic_memory_text = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        r_conv = validate_and_convert_structured_response(
            json.dumps({"memory": [{"id": "0", "semantic": {"action": "Valid action", "evidence_type": "explicit"}}]})
        )
        assert not r_conv.ok and r_conv.stats["conversion_failed"] == 1 and r_conv.items == []
    finally:
        sw.render_semantic_memory_text = orig

    # 7. Visible id: lines inside structured Turn Pair block (backslash-safe).
    blk = format_structured_turn_pair_block(
        {"role": "user", "content": r"Path C:\new\dir"},
        {"role": "user", "content": "Confirm it."},
        previous_message_id="m-10",
        current_message_id="m-11",
    )
    assert "id: m-10" in blk and "id: m-11" in blk and r"C:\new\dir" in blk
    out = append_structured_turn_pair(
        [{"role": "system", "content": "SYS"}, {"role": "user", "content": "## Current Date\n2026-12-22\n\n# Output:"}],
        previous_message={"role": "user", "content": "Prev"},
        current_message={"role": "user", "content": "Curr"},
        previous_message_id="m-1",
        current_message_id="m-2",
    )
    assert "id: m-1" in out[1]["content"] and "id: m-2" in out[1]["content"]
    assert out[1]["content"].endswith("\n\n# Output:")
    assert STRUCTURED_MAX_TOKENS == 700


def test_issue2_exact_probe_mapping_and_two_layer_blind_separation():
    case_obj = {
        "case_id": "MULTI",
        "turns": [
            {"id": "m-1", "role": "user", "content": "First fact.", "ts": "2026-12-22T01:00:00Z"},
            {"id": "m-2", "role": "user", "content": "Second fact.", "ts": "2026-12-22T02:00:00Z"},
        ],
        # Two probes sharing the EXACT same cutoff!
        "probes": [
            ["P-1", 2, "Question one?"],
            ["P-2", 2, "Question two?"],
        ],
    }
    snap_p2 = {
        "probe_id": "P-2",
        "cutoff": 2,
        "query": "Question two?",
        "stored": [("m-1", "First fact."), ("m-2", "Second fact.")],
        "selected": ["Second fact."],
        "reasons": ["vec"],
        "context_text": "- Second fact.",
        "final_handoff_text": "2026-12-22 · priority · Second fact.",
        "priority_pins": {"language": "m-1"},
        "writer_mode": "structured_context",
        "raw_extractions": [{"turn_id": "m-2", "raw": '{"memory":[]}'}],
        "validation_errors": [],
        "structured_stats": {"valid_empty": 1},
    }
    # Layer 1 maps strictly to P-2 (NOT P-1!) and strips diagnostic/mode/schema fields.
    l1 = ev.build_semantic_blind_packet(anonymous_id="PKT-1", probe_id="P-2", case_obj=case_obj, snapshot=snap_p2)
    assert l1["probe_id"] == "P-2" and l1["question"] == "Question two?"
    assert l1["final_handoff_to_reply"] == "2026-12-22 · priority · Second fact."
    assert "writer_mode" not in l1 and "raw_extractions" not in l1 and "structured_stats" not in l1
    # Layer 2 preserves full diagnostic trace.
    l2 = ev.build_diagnostic_packet(anonymous_id="PKT-1", probe_id="P-2", case_obj=case_obj, snapshot=snap_p2)
    assert l2["writer_mode"] == "structured_context"
    assert l2["stages"]["stage_6_final_handoff_to_reply"]["priority_pins"] == {"language": "m-1"}

    # Missing probe_id (both kwarg and snapshot) raises ValueError (refuses probes[0] fallback!).
    no_pid_snap = {k: v for k, v in snap_p2.items() if k != "probe_id"}
    with pytest.raises(ValueError):
        ev.build_blind_packet(anonymous_id="PKT-X", case_obj=case_obj, snapshot=no_pid_snap)
    # Unknown probe ID raises.
    with pytest.raises(ValueError):
        ev.build_semantic_blind_packet(anonymous_id="PKT-X", probe_id="P-99", case_obj=case_obj, snapshot=snap_p2)
    # Mismatched question raises.
    bad_q = dict(snap_p2, query="Wrong question?")
    with pytest.raises(ValueError):
        ev.build_semantic_blind_packet(anonymous_id="PKT-X", probe_id="P-2", case_obj=case_obj, snapshot=bad_q)
    # Mismatched cutoff raises.
    bad_c = dict(snap_p2, cutoff=1)
    with pytest.raises(ValueError):
        ev.build_semantic_blind_packet(anonymous_id="PKT-X", probe_id="P-2", case_obj=case_obj, snapshot=bad_c)
    # Missing final_handoff_text raises (never substitutes selected/context_text!).
    no_handoff = dict(snap_p2, final_handoff_text="")
    with pytest.raises(ValueError):
        ev.build_semantic_blind_packet(anonymous_id="PKT-X", probe_id="P-2", case_obj=case_obj, snapshot=no_handoff)
    # Future/foreign memory source raises.
    leak_snap = dict(snap_p2, stored=[("m-99", "Future fact!")])
    with pytest.raises(ValueError):
        ev.build_semantic_blind_packet(anonymous_id="PKT-X", probe_id="P-2", case_obj=case_obj, snapshot=leak_snap)
    # Ambiguous duplicate probe ID raises.
    dup_case = dict(case_obj, probes=[["P-1", 2, "Q1?"], ["P-1", 2, "Q2?"]])
    with pytest.raises(ValueError):
        ev.build_semantic_blind_packet(anonymous_id="PKT-X", probe_id="P-1", case_obj=dup_case, snapshot=dict(snap_p2, probe_id="P-1", query="Q1?"))


def test_issue1_failure_simulations_timeout_429_budget_resume_concurrency_mismatch_cache(tmp_path: Path):
    cache = ev.SharedEmbeddingCache(tmp_path / "emb.json")
    # An unresolved request freezes its entire experiment. Isolate independent fault scenarios.
    def fresh(name):
        budget = ev.ExperimentBudget(cap_inr=2.0, state_path=tmp_path / (name+"-budget.json"))
        return budget, ev.ResumableLedger(tmp_path / (name+".json"), cap_inr=2.0, experiment_budget=budget)
    budget, ledger = fresh("timeout")

    def ok_embed(text, action):
        return [0.1] * ev.EMBED_DIMS, 10

    # 1. Timeout simulation
    def timeout_chat(messages, model, temp, max_tok):
        raise TimeoutError("simulated timeout")

    gw_to = ev.GuardedPhase2Gateway(tenant_id="t", ledger=ledger, embed_cache=cache, chat_transport=timeout_chat, embed_transport=ok_embed)
    with pytest.raises(TimeoutError):
        gw_to.chat(case_id="c1", kind="extract", purpose="p", model=ev.MODEL_ID, messages=[{"role": "user", "content": "a"}], temperature=0.1, max_tokens=100)
    assert ledger.rows[-1]["state"] == "unknown_billing"
    assert ledger.rows[-1]["units"] > 0  # reservation retained on potentially billed timeout!

    # 2. HTTP 429 RateLimit simulation
    def rl_chat(messages, model, temp, max_tok):
        raise ev.RateLimitError("429")

    budget, ledger = fresh("rl")
    gw_rl = ev.GuardedPhase2Gateway(tenant_id="t", ledger=ledger, embed_cache=cache, chat_transport=rl_chat, embed_transport=ok_embed)
    with pytest.raises(ev.RateLimitError):
        gw_rl.chat(case_id="c2", kind="extract", purpose="p", model=ev.MODEL_ID, messages=[{"role": "user", "content": "b"}], temperature=0.1, max_tokens=100)
    assert ledger.rows[-1]["state"] == "rate_limited"

    # 3. Missing usage simulation -> UnknownBillingError
    def no_usage_chat(messages, model, temp, max_tok):
        return {"raw": '{"memory":[]}', "model": ev.MODEL_ID, "provider": ev.PROVIDER_ID, "usage": None}

    budget, ledger = fresh("nu")
    gw_nu = ev.GuardedPhase2Gateway(tenant_id="t", ledger=ledger, embed_cache=cache, chat_transport=no_usage_chat, embed_transport=ok_embed)
    with pytest.raises(ev.UnknownBillingError):
        gw_nu.chat(case_id="c3", kind="extract", purpose="p", model=ev.MODEL_ID, messages=[{"role": "user", "content": "c"}], temperature=0.1, max_tokens=100)
    assert ledger.rows[-1]["state"] == "unknown_billing"

    # 4. Wrong model / wrong provider response simulation
    def wrong_model_chat(messages, model, temp, max_tok):
        return {"raw": '{"memory":[]}', "model": "other/expensive-model", "provider": ev.PROVIDER_ID, "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001}}

    budget, ledger = fresh("wm")
    gw_wm = ev.GuardedPhase2Gateway(tenant_id="t", ledger=ledger, embed_cache=cache, chat_transport=wrong_model_chat, embed_transport=ok_embed)
    with pytest.raises(ev.ProviderMismatchError):
        gw_wm.chat(case_id="c4", kind="extract", purpose="p", model=ev.MODEL_ID, messages=[{"role": "user", "content": "d"}], temperature=0.1, max_tokens=100)

    def wrong_prov_chat(messages, model, temp, max_tok):
        return {"raw": '{"memory":[]}', "model": ev.MODEL_ID, "provider": "RogueProvider", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001}}

    budget, ledger = fresh("wp")
    gw_wp = ev.GuardedPhase2Gateway(tenant_id="t", ledger=ledger, embed_cache=cache, chat_transport=wrong_prov_chat, embed_transport=ok_embed)
    with pytest.raises(ev.ProviderMismatchError):
        gw_wp.chat(case_id="c5", kind="extract", purpose="p", model=ev.MODEL_ID, messages=[{"role": "user", "content": "e"}], temperature=0.1, max_tokens=100)

    def missing_prov_chat(messages, model, temp, max_tok):
        return {"raw": '{"memory":[]}', "model": ev.MODEL_ID, "provider": "", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001}}

    budget, ledger = fresh("mp")
    gw_mp = ev.GuardedPhase2Gateway(tenant_id="t", ledger=ledger, embed_cache=cache, chat_transport=missing_prov_chat, embed_transport=ok_embed)
    with pytest.raises(ev.ProviderMismatchError):
        gw_mp.chat(case_id="c5b", kind="extract", purpose="p", model=ev.MODEL_ID, messages=[{"role": "user", "content": "e2"}], temperature=0.1, max_tokens=100)

    # 5. Resume without duplicate charges
    calls = {"n": 0}

    def ok_chat(messages, model, temp, max_tok):
        calls["n"] += 1
        return {"raw": '{"memory":[{"id":"0","text":"ok"}]}', "model": ev.MODEL_ID, "provider": ev.PROVIDER_ID, "usage": {"prompt_tokens": 50, "completion_tokens": 10, "cost": 0.000005}}

    budget, ledger = fresh("ledger")
    gw_ok = ev.GuardedPhase2Gateway(tenant_id="t", ledger=ledger, embed_cache=cache, chat_transport=ok_chat, embed_transport=ok_embed)
    msgs = [{"role": "user", "content": "resume-me"}]
    r1 = gw_ok.chat(case_id="c6", kind="extract", purpose="p", model=ev.MODEL_ID, messages=msgs, temperature=0.1, max_tokens=100)
    # Reopen ledger simulating restart & replay identical call -> ZERO extra provider call!
    ledger_reopen = ev.ResumableLedger(tmp_path / "ledger.json", cap_inr=2.0, experiment_budget=budget)
    gw_ok2 = ev.GuardedPhase2Gateway(tenant_id="t", ledger=ledger_reopen, embed_cache=cache, chat_transport=ok_chat, embed_transport=ok_embed)
    r2 = gw_ok2.chat(case_id="c6", kind="extract", purpose="p", model=ev.MODEL_ID, messages=msgs, temperature=0.1, max_tokens=100)
    assert r1 == r2 and calls["n"] == 1

    # 6. Embedding cache mismatch detection
    cache.put(ev.EMBED_MODEL_ID, ev.EMBED_DIMS, "embed_document", "hello", [0.2] * ev.EMBED_DIMS)
    assert cache.get(ev.EMBED_MODEL_ID, ev.EMBED_DIMS, "embed_document", "hello") is not None
    # Tamper stored vector length -> must raise EmbeddingCacheMismatchError!
    key = ev.embedding_cache_key(ev.EMBED_MODEL_ID, ev.EMBED_DIMS, "embed_document", "hello")
    raw_cache = json.loads((tmp_path / "emb.json").read_text())
    raw_cache[key]["dims"] = 128
    (tmp_path / "emb.json").write_text(json.dumps(raw_cache))
    tampered = ev.SharedEmbeddingCache(tmp_path / "emb.json")
    with pytest.raises(ev.EmbeddingCacheMismatchError):
        tampered.get(ev.EMBED_MODEL_ID, ev.EMBED_DIMS, "embed_document", "hello")

    # 7. Concurrent experiment-wide budget cap enforcement
    cb = ev.ExperimentBudget(cap_inr=1.0)
    ok_count = {"n": 0}
    cap_hits = {"n": 0}
    lock = threading.Lock()

    def worker(_):
        try:
            cb.reserve(4_000_000)  # 0.4 INR each -> at most 2 of 8 threads may succeed!
            with lock:
                ok_count["n"] += 1
        except ev.CapExceededError:
            with lock:
                cap_hits["n"] += 1

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))
    assert ok_count["n"] == 2 and cap_hits["n"] == 6
    assert cb.spent_inr() <= 1.0


def test_offline_mock_regression12_produces_12_distinct_packets_per_approach(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(ev, "REGRESSION_12_DIR", write_regression12(tmp_path / "data"))
    with block_network():
        report = ev.execute_evaluation(
            dataset_name="regression12",
            approaches=["A", "B", "C"],
            output_root=tmp_path / "reg12",
            cap_inr=50.0,
            offline_mock=True,
        )
    for app in ("A", "B", "C"):
        s = report["approaches"][app]
        assert s["packets_count"] == 12
        assert s["unique_probe_ids"] == 12
        assert s["unique_questions"] == 12
    assert report["approaches"]["C"]["structured_stats"]["fully_structured"] == 96
    assert report["approaches"]["C"]["structured_stats"]["stored_structured"] == 96
    assert report["embed_cache_hits"] > 0  # B & C reused exact embeddings computed by A!
