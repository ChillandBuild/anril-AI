"""Offline tests for the 5-way memory benchmark runner (`five_way_runner.py`).

Runs strictly under `block_network()` with zero live API calls and ₹0 spend.
Proves all engines (`card_v1`, `mem0_oss`, `memory_v3`)
execute end-to-end, obey strict pre-probe history isolation, respect the combined
integer-unit hard INR cap (LLM + `gemini-embedding-2`), persist/reuse cache on restart,
refuse unresolved retries, and refuse unapproved `--mode live`.
"""
from __future__ import annotations

import json
import sys

import pytest

from evals.companion_memory import five_way_runner as fwr
from evals.companion_memory.phase2 import runner as p2
from evals.companion_memory.v3_harness import block_network

try:
    from app.companion import memory_card as _full_app
except ImportError:
    _full_app = None

SECRET_FUTURE = "FUTURE_SECRET_SHOULD_NEVER_APPEAR_999"


def _synthetic_stories() -> list[dict]:
    return [
        {
            "id": "synth-01",
            "language": "ta-en",
            "days": [
                {
                    "day": "2026-12-10",
                    "messages": [
                        ["10:00", "user", "En ponnu peru Diya. Naanga Madurai la irukkom."],
                        ["10:01", "assistant", "Super, Diya romba azhagana peru!"],
                        ["10:02", "user", "En ponnu peru enna?"],
                        ["10:05", "user", f"Future turn: {SECRET_FUTURE}"],
                    ],
                }
            ],
            "probes": [
                {
                    "id": "synth-01-p1",
                    "before": 3,
                    "ask": "En ponnu peru enna?",
                    "expect": "Must remember daughter Diya.",
                    "kind": "recall",
                }
            ],
        },
        {
            "id": "synth-02",
            "language": "en",
            "days": [
                {
                    "day": "2026-12-11",
                    "messages": [
                        ["09:00", "user", "I moved from Salem to Coimbatore last month."],
                        ["09:01", "assistant", "Got it, Coimbatore now."],
                        ["09:02", "user", "Where did I move last month?"],
                    ],
                }
            ],
            "probes": [
                {
                    "id": "synth-02-p1",
                    "before": 3,
                    "ask": "Where did I move last month?",
                    "expect": "Must say Coimbatore.",
                    "kind": "changed",
                }
            ],
        },
    ]


def test_five_way_mock_end_to_end_and_no_future_leak(tmp_path):
    stories = _synthetic_stories()
    seen_prompts: list[str] = []
    mock_llm, mock_emb = fwr.make_mock_transports()

    def spy_llm(messages, model, temp, max_tokens):
        blob = json.dumps(messages, ensure_ascii=False)
        seen_prompts.append(blob)
        assert SECRET_FUTURE not in blob, "Future message leaked into model prompt!"
        return mock_llm(messages, model, temp, max_tokens)

    out_dir = tmp_path / "reports"
    ledger_path = tmp_path / "ledger.json"

    with block_network():
        report = fwr.run_five_way(
            stories=stories,
            mode="mock",
            engines=fwr.ENGINES,
            cap_inr=50.0,
            ledger_path=ledger_path,
            out_dir=out_dir,
            llm_transport=spy_llm,
            embed_transport=mock_emb,
            on="2026-12-20",
        )

    assert report["mode"] == "mock"
    assert report["spent_inr"] > 0
    assert report["spent_inr"] <= 50.0
    assert len(report["results"]) == 6  # 3 engines * 2 checks

    has_mem0 = True
    try:
        import mem0  # noqa: F401
    except ImportError:
        has_mem0 = False

    has_full_app = _full_app is not None

    for eng in fwr.ENGINES:
        st = report["engines"][eng]
        if eng == "mem0_oss" and not has_mem0:
            assert st["graded"] == 0
            continue
        if eng in ("card_v1",) and not has_full_app:
            assert st["graded"] == 0
            continue
        assert st["graded"] == 2, f"{eng} should grade both synthetic checks: {st}"
        assert st["calls"] > 0, f"{eng} must execute real guarded calls"
        assert (st["embed_tokens"] > 0 or st["cache_hits"] > 0), f"{eng} must embed or hit embed cache: {st}"
        assert st["errors"] == 0, f"{eng} hit errors: {[r for r in report['results'] if r['engine']==eng]}"
        erows = [r for r in report["results"] if r["engine"] == eng]
        assert all(r["stored_count"] > 0 for r in erows), f"{eng} should store extracted facts: {erows}"
        assert all(r["retrieved_count"] > 0 for r in erows), f"{eng} should retrieve facts: {erows}"

    # Sanitized report files created and free of raw user chat text
    for fn in ("five-way-summary.json", "five-way-cases.csv", "five-way-report.md"):
        p = out_dir / fn
        assert p.exists(), f"Missing {fn}"
        content = p.read_text(encoding="utf-8")
        assert SECRET_FUTURE not in content
        assert "En ponnu peru Diya" not in content


@pytest.mark.parametrize("invalid", ['{"pass":', '{}', '[]', '{"pass":"false"}'])
def test_invalid_judge_does_not_grade_a_reply(invalid):
    llm, _ = fwr.make_mock_transports()

    def faulty(messages, model, temp, limit):
        if model == fwr.JUDGE_MODEL:
            return invalid, 50, 4, p2._native_model(model)
        return llm(messages, model, temp, limit)

    report = fwr.run_five_way(stories=_synthetic_stories()[:1], engines=("memory_v3",),
                              mode="mock", llm_transport=faulty)
    row = report["results"][0]
    assert row["graded"] is False and row["passed"] is None
    assert row["error"].startswith("judge_")
    assert report["engines"]["memory_v3"]["graded"] == 0


@pytest.mark.parametrize("allowed", [True, False])
def test_v3_grades_only_screened_output(monkeypatch, allowed):
    from types import SimpleNamespace

    llm, _ = fwr.make_mock_transports()
    judged = []

    def spy(messages, model, temp, limit):
        if model == fwr.JUDGE_MODEL:
            judged.append(messages[-1]["content"])
        return llm(messages, model, temp, limit)

    def screen(*args, **kwargs):
        return SimpleNamespace(allowed=allowed, text="repaired reply" if allowed else "",
                               blocked_reasons=() if allowed else ("unsafe",))

    monkeypatch.setattr(fwr.reply_policy, "screen_reply", screen)
    result = fwr.run_five_way(stories=_synthetic_stories()[:1], engines=("memory_v3",),
                              mode="mock", llm_transport=spy)["results"][0]
    if allowed:
        assert len(judged) == 1 and "repaired reply" in judged[0]
    else:
        assert not judged and not result["graded"]
        assert result["policy_flags"] == "unsafe"


def test_v3_urgent_signal_is_separate_from_normal_retrieval(monkeypatch):
    from types import SimpleNamespace

    signal = SimpleNamespace(record=SimpleNamespace(value="unresolved safety event"))
    monkeypatch.setattr(fwr.HybridMemorySearch, "get_urgent_safety_context",
                        lambda self, scope, now: (signal,))
    llm, _ = fwr.make_mock_transports()
    prompts = []

    def spy(messages, model, temp, limit):
        if model == fwr.REPLY_MODEL:
            prompts.append(messages[-1]["content"])
        return llm(messages, model, temp, limit)

    with block_network():
        row = fwr.run_five_way(stories=_synthetic_stories()[:1], engines=("memory_v3",),
                               mode="mock", llm_transport=spy, allow_safety_state=True)["results"][0]
    assert "unresolved safety event" in prompts[0]
    assert row["safety_count"] == 1
    assert row["delivery"] == "blocked" and not row["graded"]


def test_invalid_write_quarantines_later_probes_without_reply():
    story = _synthetic_stories()[0]
    story["probes"].append(dict(story["probes"][0], id="later"))
    calls = []

    def invalid(messages, model, temp, limit):
        calls.append(model)
        return "invalid", 12, 5, p2._native_model(model)

    queue = []
    report = fwr.run_five_way(stories=[story], engines=("memory_v3",), mode="mock",
                              llm_transport=invalid, review_queue=queue)
    assert calls == [fwr.EXTRACT_MODEL]
    assert not queue and all(not r["graded"] for r in report["results"])


def test_review_queue_skips_judge_and_keeps_raw_evidence_private():
    queue, calls = [], []
    llm, _ = fwr.make_mock_transports()

    def spy(messages, model, temp, limit):
        calls.append(model)
        return llm(messages, model, temp, limit)

    report = fwr.run_five_way(stories=_synthetic_stories()[:1], mode="mock",
                              engines=("memory_v3",), review_queue=queue, llm_transport=spy)
    assert calls == [fwr.EXTRACT_MODEL, fwr.REPLY_MODEL]
    assert queue[0]["draft"] and queue[0]["final"]
    assert report["results"][0]["error"] == "pending_review"
    assert SECRET_FUTURE not in json.dumps(queue)
    assert "Diya" not in json.dumps(report)


def test_only_new_replies_are_billable_during_review_replay(tmp_path):
    source = tmp_path / "original.json"
    stories = _synthetic_stories()[:1]
    options = dict(stories=stories, engines=("memory_v3",), mode="mock")
    fwr.run_five_way(**options, ledger_path=source)
    original = source.read_bytes()
    llm, _ = fwr.make_mock_transports()
    calls = []

    def spy(messages, model, temp, limit):
        calls.append(model)
        return llm(messages, model, temp, limit)

    result = fwr.run_five_way(**options, review_queue=[], memory_ledger=source,
                              llm_transport=spy, ledger_path=tmp_path / "new.json")
    assert calls == [fwr.REPLY_MODEL]
    assert result["engines"]["memory_v3"]["calls"] == 1
    assert source.read_bytes() == original
    stories[0]["probes"][0]["ask"] = "An unseen query"
    with pytest.raises(fwr.ReplayMiss):
        fwr.run_five_way(**options, review_queue=[], memory_ledger=source, llm_transport=spy)
    assert calls == [fwr.REPLY_MODEL]


def test_dual_quote_includes_both_processes(tmp_path):
    from evals.companion_memory.run_five_way_dual import merge_five_way_parts

    def part(engines):
        return {"quote": fwr.estimate_five_way_cost(
            _synthetic_stories(), engines=engines, review=True, replay=True)}

    combined = merge_five_way_parts(part(("card_v1", "memory_v3")), part(("mem0_oss",)), tmp_path)
    assert combined["quote"]["total_calls"] == 6


def test_v3_replay_orders_same_minute_facts_by_source():
    story = _synthetic_stories()[0]
    story["days"][0]["messages"][0] = ["10:00", "user", "Diya likes bananas."]
    story["days"][0]["messages"][1] = ["10:00", "user", "Diya likes mango."]
    story["probes"][0]["ask"] = "Diya likes bananas and mango?"
    queue = []
    fwr.run_five_way(stories=[story], mode="mock", engines=("memory_v3",), review_queue=queue)
    first, second = queue[0]["memories"]
    assert "bananas" in first and "mango" in second


def test_gemini_embedding_2_payload_and_prefix():
    p_doc = fwr._build_gemini_embed_payload("Madurai coffee", "document")
    p_qry = fwr._build_gemini_embed_payload("Where is Madurai?", "query")
    assert p_doc["requests"][0]["model"] == "models/gemini-embedding-2"
    assert p_doc["requests"][0]["outputDimensionality"] == 768
    assert p_doc["requests"][0]["content"]["parts"][0]["text"].startswith("title: none | text: ")
    assert p_qry["requests"][0]["content"]["parts"][0]["text"].startswith("task: search result | query: ")
    assert fwr.mem0_action_to_kind("search") == "query"
    assert fwr.mem0_action_to_kind("add") == "document"


def test_ledger_cap_cache_resume_unresolved_and_tenant(tmp_path):
    ledger_path = tmp_path / "cap-ledger.json"
    calls = {"llm": 0, "emb": 0}
    mock_llm, mock_emb = fwr.make_mock_transports()

    def counted_llm(messages, model, temp, max_tokens):
        calls["llm"] += 1
        return mock_llm(messages, model, temp, max_tokens)

    def counted_emb(text, kind):
        calls["emb"] += 1
        return mock_emb(text, kind)

    # 1. Completed calls persist & are reused on restart (0 duplicate paid requests)
    l1 = fwr.FiveWayLedger(cap_inr=5.0, ledger_path=ledger_path, on="2026-12-20")
    gw1 = fwr.GuardedGateway(ledger=l1, tenant_id=p2.DEFAULT_EVAL_TENANT, llm_transport=counted_llm, embed_transport=counted_emb)
    r1 = gw1.chat(case_id="c1", kind="reply", purpose="p", model=fwr.REPLY_MODEL, messages=[{"role": "user", "content": "hi"}])
    e1 = gw1.embed("hello world", kind="document", case_id="c1")
    assert calls == {"llm": 1, "emb": 1}

    l2 = fwr.FiveWayLedger(cap_inr=5.0, ledger_path=ledger_path, on="2026-12-20")
    gw2 = fwr.GuardedGateway(ledger=l2, tenant_id=p2.DEFAULT_EVAL_TENANT, llm_transport=counted_llm, embed_transport=counted_emb)
    assert gw2.chat(case_id="c1", kind="reply", purpose="p", model=fwr.REPLY_MODEL, messages=[{"role": "user", "content": "hi"}]) == r1
    assert len(gw2.embed("hello world", kind="document", case_id="c1")) == fwr.EMBED_DIM
    assert calls == {"llm": 1, "emb": 1}
    assert l2.cache_hits == 2

    # 2. Combined hard cap refuses BEFORE exceeding cap
    tiny = fwr.FiveWayLedger(cap_inr=0.001, ledger_path=tmp_path / "tiny.json", on="2026-12-20")
    gw_tiny = fwr.GuardedGateway(ledger=tiny, tenant_id=p2.DEFAULT_EVAL_TENANT, llm_transport=counted_llm, embed_transport=counted_emb)
    with pytest.raises(p2.BudgetExceededError):
        gw_tiny.embed("a" * 500, kind="document", case_id="over")
    assert tiny.spent_inr <= 0.001

    # 3. Tenant isolation enforced
    gw_bad = fwr.GuardedGateway(ledger=l2, tenant_id="wrong-tenant", llm_transport=counted_llm, embed_transport=counted_emb)
    with pytest.raises(p2.TenantIsolationError):
        gw_bad.embed("hi", kind="query", case_id="t")

    # 4. Unresolved charge stops loudly and refuses automatic retry
    unres_path = tmp_path / "unres.json"
    def boom_emb(text, kind):
        raise TimeoutError("simulated timeout")

    l3 = fwr.FiveWayLedger(cap_inr=5.0, ledger_path=unres_path, on="2026-12-20")
    gw3 = fwr.GuardedGateway(ledger=l3, tenant_id=p2.DEFAULT_EVAL_TENANT, llm_transport=counted_llm, embed_transport=boom_emb)
    with pytest.raises(TimeoutError):
        gw3.embed("billable timeout", kind="document", case_id="u1")

    l4 = fwr.FiveWayLedger(cap_inr=5.0, ledger_path=unres_path, on="2026-12-20")
    gw4 = fwr.GuardedGateway(ledger=l4, tenant_id=p2.DEFAULT_EVAL_TENANT, llm_transport=counted_llm, embed_transport=counted_emb)
    with pytest.raises(p2.UnresolvedChargeError):
        gw4.embed("next call", kind="document", case_id="u2")


def test_live_mode_refused_without_explicit_approval():
    stories = _synthetic_stories()
    with block_network():
        with pytest.raises(PermissionError):
            fwr.run_five_way(stories=stories, mode="live", cap_inr=0.0, approve_spend=False)
        with pytest.raises(PermissionError):
            fwr.run_five_way(stories=stories, mode="live", cap_inr=50.0, approve_spend=False)
        with pytest.raises(PermissionError):
            fwr.run_five_way(stories=stories, mode="live", cap_inr=0.0, approve_spend=True)


def test_dry_mode_quote_prices_all_five_engines_including_embeddings():
    stories = _synthetic_stories()
    out = fwr.run_five_way(stories=stories, mode="dry", on="2026-12-20")
    q = out["quote"]
    assert q["embed_model"] == "gemini-embedding-2"
    assert q["embed_dims"] == 768
    assert set(q["engines"].keys()) == set(fwr.ENGINES)
    assert q["total_inr"] > 0
    assert q["suggested_cap_inr"] > q["total_inr"]
    for eng in fwr.ENGINES:
        assert q["engines"][eng]["embed_inr"] > 0
        assert q["engines"][eng]["total_inr"] > 0


def test_gap1_gemini_chat_payload_and_env_loader(tmp_path, monkeypatch):
    payload = fwr._build_gemini_chat_payload(
        [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": "Name?"},
        ],
        model="google/gemini-3.8-flash",
        temperature=0.2,
        max_tokens=150,
    )
    assert payload["model"] == "gemini-3.8-flash"
    assert payload["store"] is False
    assert payload["system_instruction"] == "Be brief."
    assert [s["type"] for s in payload["input"]] == ["user_input", "model_output", "user_input"]
    assert payload["generation_config"] == {
        "temperature": 0.2,
        "max_output_tokens": 150,
        "thinking_level": "low",
    }
    assert fwr._extract_gemini_interactions_text({
        "steps": [
            {"type": "thought", "content": [{"type": "text", "text": "hidden"}]},
            {"type": "model_output", "content": [{"type": "text", "text": '{"pass": true}'}]},
        ]
    }) == '{"pass": true}'
    assert fwr._parse_json_object_lenient('```json\n{"pass": true, "why": "ok"}\n```') == {"pass": True, "why": "ok"}

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text('# comment\nGEMINI_API_KEY="test-key-not-real"\n', encoding="utf-8")
    assert fwr.load_gemini_api_key(env_file) == "test-key-not-real"


def test_gap2_resolve_probe_ask_uses_before_index_not_assistant_turn():
    story = {
        "id": "s1",
        "days": [
            {
                "day": "2026-12-10",
                "messages": [
                    ["10:00", "user", "My name is Arun."],
                    ["10:01", "assistant", "Nice to meet you, Arun!"],
                    ["10:02", "user", "What is my name?"],
                ],
            }
        ],
    }
    msgs = fwr._flatten_story_messages(story)
    probe_no_ask = {"id": "p1", "before": 3}  # no explicit 'ask'
    cutoff = fwr._probe_prefix_end(probe_no_ask, len(msgs))
    assert cutoff == 2
    assert fwr._resolve_probe_ask(story, probe_no_ask, msgs, cutoff, None) == "What is my name?"


def test_gap3_card_v1_apply_update_delete_ops():
    v1_facts = [{"id": "v1-1", "section": "life", "text": "Lives in Salem", "_vec": [0.1]}]
    v1_refs = {"f1": v1_facts[0]}
    fwr._apply_card_v1_ops(
        v1_facts,
        [
            {"op": "update", "ref": "f1", "text": "Lives in Coimbatore"},
            {"op": "add", "section": "life", "text": "Drinks filter coffee"},
        ],
        v1_refs,
    )
    assert v1_facts[0]["text"] == "Lives in Coimbatore"
    assert "_vec" not in v1_facts[0]  # stale embedding cleared
    fwr._apply_card_v1_ops(v1_facts, [{"op": "delete", "ref": "f1"}], {"f1": v1_facts[0]})
    assert [f["text"] for f in v1_facts] == ["Drinks filter coffee"]


def test_gap4_query_vs_document_embedding_prefixes_in_v3_and_mem0(tmp_path):
    seen_kinds: list[tuple[str, str]] = []
    mock_llm, mock_emb = fwr.make_mock_transports()

    def spy_emb(text, kind):
        seen_kinds.append((kind, text))
        return mock_emb(text, kind)

    stories = _synthetic_stories()[:1]
    has_mem0 = True
    try:
        import mem0  # noqa: F401
    except ImportError:
        has_mem0 = False

    engines = ("memory_v3", "mem0_oss") if has_mem0 else ("memory_v3",)
    with block_network():
        fwr.run_five_way(
            stories=stories,
            mode="mock",
            engines=engines,
            cap_inr=20.0,
            ledger_path=tmp_path / "prefix-ledger.json",
            llm_transport=mock_llm,
            embed_transport=spy_emb,
            on="2026-12-20",
        )
    kinds = {k for k, _ in seen_kinds}
    assert "document" in kinds
    assert "query" in kinds, f"Search query did not use 'query' task prefix! Saw: {seen_kinds}"


def test_gap6_incremental_extraction_does_not_reextract_shared_prefix(tmp_path):
    story = {
        "id": "multi-probe",
        "language": "en",
        "days": [
            {
                "day": "2026-12-10",
                "messages": [
                    ["10:00", "user", "Fact one: I live in Madurai."],
                    ["10:01", "assistant", "Noted Madurai."],
                    ["10:02", "user", "Where do I live?"],
                    ["10:03", "user", "Fact two: My sister is Priya."],
                    ["10:04", "assistant", "Noted Priya."],
                    ["10:05", "user", "Who is my sister?"],
                ],
            }
        ],
        "probes": [
            {"id": "mp-2", "before": 6, "expect": "Priya", "kind": "recall"},
            {"id": "mp-1", "before": 3, "expect": "Madurai", "kind": "recall"},
        ],
    }
    extract_calls = {"fact_one": 0}
    mock_llm, mock_emb = fwr.make_mock_transports()

    def spy_llm(messages, model, temp, max_tokens):
        usr = " ".join(m.get("content", "") for m in messages if m.get("role") == "user")
        if "Fact one: I live in Madurai." in usr and "NEW MESSAGES" in usr:
            extract_calls["fact_one"] += 1
        return mock_llm(messages, model, temp, max_tokens)

    with block_network():
        report = fwr.run_five_way(
            stories=[story],
            mode="mock",
            engines=("memory_v3",),
            cap_inr=20.0,
            ledger_path=tmp_path / "inc-ledger.json",
            llm_transport=spy_llm,
            embed_transport=mock_emb,
            on="2026-12-20",
        )
    assert extract_calls["fact_one"] == 1
    # Original probe order preserved despite internal ascending cutoff sort
    assert [r["case_id"] for r in report["results"]] == ["mp-2", "mp-1"]
    assert [r["messages_seen"] for r in report["results"]] == [5, 2]


def test_memory_v3_accepts_markdown_fenced_json_extraction(tmp_path):
    """Regression: Gemini wrapped 36/37 live V3 extractions in ```json ... ``` fences."""
    story = _synthetic_stories()[:1]
    mock_llm, mock_emb = fwr.make_mock_transports()

    def fenced_llm(messages, model, temp, max_tokens):
        raw, i, o, m = mock_llm(messages, model, temp, max_tokens)
        if "memory_v3" in json.dumps(messages) or '"schema_version": "1.0"' in json.dumps(messages):
            return f"```json\n{raw}\n```", i, o, m
        return raw, i, o, m

    with block_network():
        report = fwr.run_five_way(
            stories=story,
            mode="mock",
            engines=("memory_v3",),
            cap_inr=10.0,
            ledger_path=tmp_path / "fence-ledger.json",
            llm_transport=fenced_llm,
            embed_transport=mock_emb,
            on="2026-12-20",
        )
    st = report["engines"]["memory_v3"]
    assert st["errors"] == 0
    assert report["results"][0]["stored_count"] == 1
