"""Offline unit and integration tests for Phase 2 candidate prompt, config hashing,
integer-unit persisted SpendingLedger, exact historical judge context & fingerprints,
real `engine._friend_guard` filter reuse, strict tenant isolation, and end-to-end pipeline.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
from datetime import date

import httpx
import pytest

from evals.companion_memory.phase2.candidate_prompt import (
    AgentProfile,
    astrotamil_proxy_profile,
    build_candidate_messages,
    candidate_config_hash,
    candidate_messages_hash,
    kelir_proxy_profile,
    profile_from_character,
)
from evals.companion_memory.phase2.runner import (
    DEFAULT_EVAL_TENANT,
    FRIEND_REDOS,
    JUDGE_MAX_TOKENS,
    JUDGE_MODEL,
    JUDGE_NATIVE,
    JUDGE_TEMPERATURE,
    MAX_REPLY_ATTEMPTS,
    REPLY_MAX_TOKENS,
    REPLY_MODEL,
    REPLY_NATIVE,
    TARGETED_TUNE_IDS,
    UNITS_PER_INR,
    BudgetExceededError,
    SpendingLedger,
    TenantIsolationError,
    UnresolvedChargeError,
    UsageMissingError,
    _history_with_ts_for_case,
    _metered_call_scope,
    build_judge_messages,
    estimate_phase2_experiment,
    main as phase2_main,
    run_existing_engine_filters,
    run_phase2_experiment,
    units_for_tokens,
    verify_baseline_comparability,
    verify_judge_fingerprints,
)
from tests.fixtures.phase2_synthetic import history as synthetic_history

CODEX_DIR = pathlib.Path("/Users/prem/.codex/visualizations/2026/12/18/01a289f9-945c-7dc1-8605-67e5fd82515a")

# The two historical checks need local-only data: the recordings folder and the git-ignored real.py.
_REAL_PY = pathlib.Path(__file__).parents[1] / "evals/companion_memory/real.py"
_MISSING_HISTORY = [str(p) for p in (CODEX_DIR, _REAL_PY) if not p.exists()]
needs_real_history = pytest.mark.skipif(
    bool(_MISSING_HISTORY),
    reason=f"Missing local-only private historical data: {', '.join(_MISSING_HISTORY)}",
)


@pytest.fixture
def synthetic_codex(tmp_path_factory, monkeypatch):
    return synthetic_history.install(monkeypatch, tmp_path_factory.mktemp("codex"))


def _emit_tokens(model: str, tenant_id: str | None, in_tok: int, out_tok: int, purpose: str = "companion_reply") -> None:
    from app.services import gemini_client as gc

    native = (model or "").split("/", 1)[-1]
    gc.record_tokens(tenant_id, purpose, "gemini", native, in_tok, out_tok)


def test_language_priority_order_and_last_position_across_languages():
    for code, expected_label in (
        ("en", "English"),
        ("hi", "Hindi"),
        ("ta", "Tamil (Tamil script)"),
        ("ta-en", "Tanglish"),
    ):
        prof = kelir_proxy_profile(reply_language_override=code)
        msgs = build_candidate_messages(
            prof,
            memory="User previously asked for English.",
            history=[{"role": "user", "content": "Vanakkam machi"}],
            user_message="Inniki enna plan?",
        )
        sys_text = msgs[0]["content"]
        assert sys_text.rstrip().endswith(
            "Ignore conflicting language styles from history or sample lines."
        )
        assert expected_label in sys_text[sys_text.rfind("[LANGUAGE"):]

    prof_default = kelir_proxy_profile()
    msgs_no_ov = build_candidate_messages(
        prof_default,
        memory="User asked to speak in Hindi.",
        user_message="Eppadi irukka?",
    )
    lang_block = msgs_no_ov[0]["content"].split("[LANGUAGE — highest priority]")[-1]
    assert "explicitly asked for a language" in lang_block
    assert "until they explicitly ask to switch" in lang_block
    assert "Tanglish" in lang_block


def test_generic_configurability_and_respectful_disagreement_wording():
    kelir = kelir_proxy_profile()
    astro = astrotamil_proxy_profile()
    generic = AgentProfile(name="Helpdesk", role="clinic assistant", default_language="en", use_case="generic")

    for prof in (kelir, astro, generic):
        text = build_candidate_messages(prof, user_message="hi")[0]["content"].casefold()
        for forbidden in ("kelir", "astrotamil", "anbu", "manjari", "kala", "meena", "selvi", "salem", "coimbatore"):
            assert forbidden not in text
        assert "respectful disagreement" in text
        assert "blind agreement" in text

    assert "[KNOWLEDGE]" not in build_candidate_messages(kelir, user_message="hi")[0]["content"]
    assert "When answering from [KNOWLEDGE]" in build_candidate_messages(astro, user_message="hi")[0]["content"]


def test_candidate_prompt_is_significantly_shorter_than_current_prompt():
    from app.companion import engine

    existing = engine._build(
        {"name": "Companion", "language": "ta-en", "industry": "general", "chart_guard": False},
        "calm", None, "Sample memory.", [], "Hello",
    )[0]["content"]
    candidate = build_candidate_messages(
        kelir_proxy_profile(), memory="Sample memory.", user_message="Hello"
    )[0]["content"]
    assert len(candidate) < len(existing) * 0.6


def test_candidate_config_hash_includes_full_rule_contents_and_excludes_dataset():
    p_concise = kelir_proxy_profile(rules=["Be concise"])
    p_expansive = kelir_proxy_profile(rules=["Be expansive"])
    assert candidate_config_hash(p_concise) != candidate_config_hash(p_expansive)

    base_h = candidate_config_hash(p_concise)
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], name="Other")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], role="Other role")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], style="Formal")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], goals=["Listen"])) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], backstory="Bio")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], temperament="Calm")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], sample_lines=["Hi!"])) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], helpline_text="108")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], mood="warm")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], default_language="en")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], reply_language_override="hi")) != base_h
    assert candidate_config_hash(kelir_proxy_profile(rules=["Be concise"], has_knowledge=True)) != base_h

    m1 = build_candidate_messages(p_concise, memory="Fact A", history=[{"role": "user", "content": "x"}], user_message="Q1")
    m2 = build_candidate_messages(p_concise, memory="Fact B", history=[{"role": "user", "content": "x"}], user_message="Q1")
    m3 = build_candidate_messages(p_concise, memory="Fact A", history=[{"role": "user", "content": "y"}], user_message="Q1")
    m4 = build_candidate_messages(p_concise, memory="Fact A", history=[{"role": "user", "content": "x"}], user_message="Q2")
    assert len({candidate_messages_hash(m1), candidate_messages_hash(m2), candidate_messages_hash(m3), candidate_messages_hash(m4)}) == 4


def test_profile_from_character_preserves_persona_and_rules():
    prof = profile_from_character({
        "name": "Anbu",
        "role": "Friendly listener",
        "speaking_style": "Warm Tanglish",
        "backstory": "Companion",
        "temperament": "Calm",
        "goals": "Listen well",
        "sample_lines": "Vanakkam!\nEpdi irukkeenga?",
        "rules": "Rule one\nRule two",
        "language": "ta-en",
        "industry": "general",
        "default_mood": "calm",
    })
    assert prof.name == "Anbu"
    assert prof.rules == ["Rule one", "Rule two"]
    assert prof.sample_lines == ["Vanakkam!", "Epdi irukkeenga?"]


# ---------------------------------------------------------------------------
# BLOCKER 1: Real SpendingLedger integer-unit accounting & cap enforcement
# ---------------------------------------------------------------------------


def test_ledger_recorded_usage_replay_never_exceeds_25_inr_cap(tmp_path):
    """Replay ALL 108 historical meter.json rows (actual spend ₹26.81) against a ₹25 cap.
    Previously, char/3 estimation let ₹26.26 slip under a ₹25 cap.
    Now integer-unit reservation + actual token reconciliation MUST keep spend <= ₹25.00.
    """
    if not CODEX_DIR.exists():
        pytest.skip("Local codex recordings unavailable")

    meter = json.loads((CODEX_DIR / "meter.json").read_text(encoding="utf-8"))
    ledger_path = tmp_path / "ledger.json"
    ledger = SpendingLedger(cap_inr=25.0, ledger_path=ledger_path, on="2026-12-19")
    actual_replayed_units = 0
    stopped = False

    for rec in meter:
        model = f"google/{rec['model']}"
        max_tok = JUDGE_MAX_TOKENS if rec["kind"] == "judge" else REPLY_MAX_TOKENS
        # Size message content using recorded input tokens so reservation mirrors real prompt size
        # (2 bytes/tok matches conservative compact JSON/ASCII; real Tamil UTF-8 is even larger/safer)
        msg = [{"role": "user", "content": "x" * max(1, int(rec["input"]) * 2)}]
        try:
            row = ledger.reserve(
                case_id=rec["id"],
                kind=rec["kind"],
                model=model,
                tenant_id=DEFAULT_EVAL_TENANT,
                messages=msg,
                max_tokens=max_tok,
                temperature=0.0 if rec["kind"] == "judge" else 0.5,
                purpose="companion_eval" if rec["kind"] == "judge" else "companion_reply",
            )
        except BudgetExceededError:
            stopped = True
            break
        ledger.reconcile_usage(
            row,
            provider_model=rec["model"],
            input_tokens=int(rec["input"]),
            output_tokens=int(rec["output"]),
            raw=rec["raw"],
        )
        actual_replayed_units += int(rec["units"])

    assert stopped is True
    assert ledger.spent_inr <= 25.0
    assert actual_replayed_units / UNITS_PER_INR <= 25.0
    assert ledger.total_units() == actual_replayed_units
    # Reload persisted ledger: budget CANNOT reset across restarts!
    reloaded = SpendingLedger(cap_inr=25.0, ledger_path=ledger_path, on="2026-12-19")
    assert reloaded.total_units() == ledger.total_units()
    assert reloaded.calls_made == ledger.calls_made


def test_ledger_missing_usage_keeps_reservation_and_429_zeroes(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    ledger = SpendingLedger(cap_inr=50.0, ledger_path=ledger_path, on="2026-12-19")

    # 1. Missing token usage raises UsageMissingError and retains FULL reservation on disk
    async def no_usage_llm(messages, **kwargs):
        return "Hello without usage"

    async def _run_missing():
        async with _metered_call_scope(
            ledger,
            raw_llm=no_usage_llm,
            eval_tenant_id=DEFAULT_EVAL_TENANT,
            case_id="c1",
            kind="reply",
            model=REPLY_MODEL,
            purpose="companion_reply",
            temperature=0.5,
            max_tokens=REPLY_MAX_TOKENS,
            messages=[{"role": "user", "content": "hi"}],
        ) as (exec_call, row):
            await exec_call()

    with pytest.raises(UsageMissingError):
        asyncio.run(_run_missing())
    assert ledger.calls_made == 1
    assert ledger.records[0]["reconciled"] is False
    assert ledger.records[0]["units"] == ledger.records[0]["reserve_units"] > 0

    # Reloaded ledger still counts the full kept reservation and refuses further calls!
    reloaded = SpendingLedger(cap_inr=50.0, ledger_path=ledger_path, on="2026-12-19")
    assert reloaded.total_units() == ledger.records[0]["reserve_units"]
    with pytest.raises(UnresolvedChargeError):
        reloaded.assert_no_unresolved()

    # 2. HTTP 429 on a clean ledger is confirmed non-billable -> zeroes units and marks reconciled
    ledger_429 = SpendingLedger(cap_inr=50.0, ledger_path=tmp_path / "ledger-429.json", on="2026-12-19")
    req = httpx.Request("POST", "https://example.invalid")
    resp = httpx.Response(429, request=req)

    async def rate_limited_llm(messages, **kwargs):
        raise httpx.HTTPStatusError("rate limited", request=req, response=resp)

    async def _run_429():
        async with _metered_call_scope(
            ledger_429,
            raw_llm=rate_limited_llm,
            eval_tenant_id=DEFAULT_EVAL_TENANT,
            case_id="c2",
            kind="reply",
            model=REPLY_MODEL,
            purpose="companion_reply",
            temperature=0.5,
            max_tokens=REPLY_MAX_TOKENS,
            messages=[{"role": "user", "content": "hi"}],
        ) as (exec_call, _row):
            await exec_call()

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(_run_429())
    assert ledger_429.calls_made == 1
    assert ledger_429.records[0]["status"] == 429
    assert ledger_429.records[0]["units"] == 0
    assert ledger_429.records[0]["reconciled"] is True

    # 3. Migration 396: gemini-3.8-flash doubles on 2027-01-01
    u_2026 = units_for_tokens(JUDGE_MODEL, 1000, 1000, on=date(2026, 12, 31))
    u_2027 = units_for_tokens(JUDGE_MODEL, 1000, 1000, on=date(2027, 1, 1))
    assert u_2027 > u_2026 * 1.99


# ---------------------------------------------------------------------------
# BLOCKER 2: Exact historical judge context & strict baseline comparability
# ---------------------------------------------------------------------------


@needs_real_history
def test_historical_judge_fingerprints_match_18_of_18_and_51_of_51():
    res_18 = verify_judge_fingerprints(list(TARGETED_TUNE_IDS), codex_dir=CODEX_DIR)
    assert res_18["checked"] == 18
    assert res_18["matched"] == 18
    assert res_18["mismatched"] == []
    assert res_18["all_match"] is True

    verified = json.loads((CODEX_DIR / "verified.json").read_text(encoding="utf-8"))
    res_51 = verify_judge_fingerprints(sorted(verified), codex_dir=CODEX_DIR)
    assert res_51["checked"] == 51
    assert res_51["matched"] == 51
    assert res_51["all_match"] is True


def test_verify_baseline_comparability_validates_settings_and_catches_tampering(synthetic_codex):
    verified = json.loads((synthetic_codex / "verified.json").read_text(encoding="utf-8"))
    unfiltered = json.loads((synthetic_codex / "unfiltered-results.json").read_text(encoding="utf-8"))

    ok = verify_baseline_comparability(verified, unfiltered, list(TARGETED_TUNE_IDS), codex_dir=synthetic_codex)
    assert ok["comparable"] is True
    assert ok["issues"] == []
    assert ok["judge_fingerprints_matched"] == 18
    assert ok["baseline_A_first_draft_pass"] == 10
    assert ok["baseline_B_filtered_pass"] == 11
    assert ok["eval_tenant_id"] == DEFAULT_EVAL_TENANT

    # Tamper memory note -> rejected
    bad_mem = json.loads(json.dumps(verified))
    bad_mem[TARGETED_TUNE_IDS[0]]["memory"] = "   "
    chk_mem = verify_baseline_comparability(bad_mem, unfiltered, list(TARGETED_TUNE_IDS), codex_dir=synthetic_codex)
    assert chk_mem["comparable"] is False
    assert any("empty memory note" in i for i in chk_mem["issues"])

    # Tamper reply text -> SHA-256 judge fingerprint mismatch caught!
    bad_rep = json.loads(json.dumps(verified))
    bad_rep[TARGETED_TUNE_IDS[0]]["reply"] = "Tampered reply text."
    chk_rep = verify_baseline_comparability(bad_rep, unfiltered, list(TARGETED_TUNE_IDS), codex_dir=synthetic_codex)
    assert chk_rep["comparable"] is False
    assert any("fingerprint mismatch" in i for i in chk_rep["issues"])

    # Tamper pass flag -> caught!
    bad_pass = json.loads(json.dumps(verified))
    bad_pass[TARGETED_TUNE_IDS[0]]["pass"] = not bad_pass[TARGETED_TUNE_IDS[0]]["pass"]
    chk_pass = verify_baseline_comparability(bad_pass, unfiltered, list(TARGETED_TUNE_IDS), codex_dir=synthetic_codex)
    assert chk_pass["comparable"] is False
    assert any("pass flag mismatch" in i for i in chk_pass["issues"])


def test_build_judge_messages_includes_exact_chat_so_far_block(synthetic_codex):
    from evals.companion_memory import real

    story = real.load()[0]
    probe = story["probes"][0]
    msgs = build_judge_messages(real, story, probe, "Sample reply")
    assert msgs[0]["content"] == real.JUDGE_RULES
    assert "CHAT SO FAR:\n```" in msgs[1]["content"]
    assert f"KIND: {probe['kind']}" in msgs[1]["content"]
    assert f"CORRECT REPLY MUST: {probe['expect']}" in msgs[1]["content"]
    assert f"PERSON'S MESSAGE: {real.ask_of(story, probe)}" in msgs[1]["content"]
    assert "REPLY:\n```\nSample reply\n```" in msgs[1]["content"]


# ---------------------------------------------------------------------------
# BLOCKER 3: Exact real `engine._friend_guard` & `_friend_finish` reuse
# ---------------------------------------------------------------------------


def test_run_existing_engine_filters_reuses_real_friend_guard_and_handles_dates():
    """Verify:
    1. Full original prompt_msgs + assistant draft + redo_note are passed on redo.
    2. FRIEND_REDOS=2 is respected.
    3. `_SAID_TEXT` as str prevents drop_unsaid_dates TypeError.
    4. Exact parity with direct engine._friend_guard + engine._friend_finish.
    """
    from app.companion import engine, friend_guard

    character = {"id": "eval-test", "name": "Anbu", "language": "ta-en", "industry": "general", "chart_guard": False}
    prompt_msgs = [
        {"role": "system", "content": "[MEMORY]\n- 2026-01-10 · User's exam is on March 15."},
        {"role": "user", "content": "Vanakkam, enakku exam tension irukku."},
        {"role": "assistant", "content": "Sari, sollunga epdi irukku?"},
        {"role": "user", "content": "Konjam bayama irukku."},
    ]
    # Draft in Tamil script when lang="ta-en" (Tanglish) triggers real friend_guard.wrong_script & redo!
    bad_draft = "வணக்கம், பயமா இருக்கா? March 25 la ellam sari aagidum."
    good_redo = "March 15 exam kitta varudhu, puriyudhu ungalukku epdi irukkum nu."

    captured_redos = []
    ledger = SpendingLedger(cap_inr=20.0, on="2026-12-19")

    async def fake_llm(messages, max_tokens=700, tenant_id=None, *, purpose="companion_reply",
                       temperature=0.5, model=None, fallback=None):
        assert tenant_id == DEFAULT_EVAL_TENANT
        assert fallback is False
        captured_redos.append(messages)
        _emit_tokens(model or REPLY_MODEL, tenant_id, 200, 30, purpose=purpose)
        return good_redo

    # Confirm bad_draft actually triggers friend_guard.problems
    assert friend_guard.problems(bad_draft, ["Sari, sollunga epdi irukku?"],
                                 message="Konjam bayama irukku.",
                                 previous="Vanakkam, enakku exam tension irukku.",
                                 lang="ta-en",
                                 said=[m["content"] for m in prompt_msgs if m["role"] == "user"])

    final_text, rules, redos_made, redo_drafts = asyncio.run(run_existing_engine_filters(
        prompt_msgs=prompt_msgs,
        first_draft=bad_draft,
        character=character,
        ask="Konjam bayama irukku.",
        memory_note="2026-01-10 · User's exam is on March 15.",
        eval_tenant_id=DEFAULT_EVAL_TENANT,
        case_id="filter-parity-01",
        ledger=ledger,
        raw_llm=fake_llm,
    ))
    assert redos_made == 1
    assert "friend_guard_redo" in rules
    assert redo_drafts == [good_redo]
    # Redo MUST carry original prompt_msgs + assistant draft + redo_note user turn
    assert len(captured_redos[0]) == len(prompt_msgs) + 2
    assert captured_redos[0][:len(prompt_msgs)] == prompt_msgs
    assert captured_redos[0][-2] == {"role": "assistant", "content": bad_draft}
    assert captured_redos[0][-1]["role"] == "user"
    # Direct parity check against engine._friend_finish on the same draft & ContextVars
    prev_tok = engine._PREVIOUS_MESSAGE.set("Vanakkam, enakku exam tension irukku.")
    ear_tok = engine._EARLIER_REPLIES.set(("Sari, sollunga epdi irukku?",))
    known_tok = engine._KNOWN_TEXT.set("Vanakkam, enakku exam tension irukku.\nKonjam bayama irukku.\n2026-01-10 · User's exam is on March 15.")
    said_tok = engine._SAID_TEXT.set("Vanakkam, enakku exam tension irukku.\nKonjam bayama irukku.")
    try:
        direct_final = engine._friend_finish(engine._visible(good_redo), character, "Konjam bayama irukku.")
    finally:
        engine._PREVIOUS_MESSAGE.reset(prev_tok)
        engine._EARLIER_REPLIES.reset(ear_tok)
        engine._KNOWN_TEXT.reset(known_tok)
        engine._SAID_TEXT.reset(said_tok)
    assert final_text == direct_final
    # Date from memory note (March 15) preserved; no TypeError from _SAID_TEXT!
    assert "March 15" in final_text
    assert engine._SAID_TEXT.get() is None  # ContextVar cleanly reset!
    assert engine._KNOWN_TEXT.get() is None


def test_friend_guard_redo_respects_friend_redos_2_and_propagates_budget_error():
    from app.companion import engine

    character = {"id": "eval-test-2", "name": "Anbu", "language": "ta-en", "industry": "general", "chart_guard": False}
    prompt_msgs = [
        {"role": "system", "content": "[MEMORY]\n- None."},
        {"role": "user", "content": "Konjam bore adikudhu."},
    ]
    # Wrong script (Tamil script when lang="ta-en") always triggers friend_guard.wrong_script
    bad_draft = "வணக்கம், என்ன பண்றீங்க?"

    # 1. Both redos stay bad -> stops after exactly FRIEND_REDOS (2) attempts
    ledger_ok = SpendingLedger(cap_inr=20.0, on="2026-12-19")
    redo_count = 0

    async def always_bad_llm(messages, max_tokens=700, tenant_id=None, *, purpose="companion_reply",
                             temperature=0.5, model=None, fallback=None):
        nonlocal redo_count
        redo_count += 1
        _emit_tokens(model or REPLY_MODEL, tenant_id, 150, 25, purpose=purpose)
        # Return distinct wrong-script drafts so redo #2 sends a distinct request
        return f"{bad_draft} ({redo_count})"

    asyncio.run(run_existing_engine_filters(
        prompt_msgs=prompt_msgs,
        first_draft=bad_draft,
        character=character,
        ask="Konjam bore adikudhu.",
        memory_note="",
        eval_tenant_id=DEFAULT_EVAL_TENANT,
        case_id="redos-2",
        ledger=ledger_ok,
        raw_llm=always_bad_llm,
    ))
    assert redo_count == FRIEND_REDOS == 2
    assert ledger_ok.calls_made == 2

    # 2. BudgetExceededError inside engine._friend_guard redo MUST NOT be swallowed!
    ledger_tiny = SpendingLedger(cap_inr=0.05, on="2026-12-19")
    raw_calls = 0

    async def should_not_run(messages, **kwargs):
        nonlocal raw_calls
        raw_calls += 1
        return "should not happen"

    with pytest.raises(BudgetExceededError):
        asyncio.run(run_existing_engine_filters(
            prompt_msgs=prompt_msgs,
            first_draft=bad_draft,
            character=character,
            ask="Konjam bore adikudhu.",
            memory_note="",
            eval_tenant_id=DEFAULT_EVAL_TENANT,
            case_id="redos-cap",
            ledger=ledger_tiny,
            raw_llm=should_not_run,
        ))
    assert raw_calls == 0
    assert ledger_tiny.blocked_calls == 1
    assert engine._SAID_TEXT.get() is None


# ---------------------------------------------------------------------------
# BLOCKER 4: Strict tenant isolation
# ---------------------------------------------------------------------------


def test_tenant_isolation_rejects_none_and_wrong_tenant():
    ledger = SpendingLedger(cap_inr=50.0, on="2026-12-19")
    for bad_tenant in (None, "", "other-tenant-uuid"):
        with pytest.raises(TenantIsolationError):
            ledger.reserve(
                case_id="t1",
                kind="reply",
                model=REPLY_MODEL,
                tenant_id=bad_tenant,  # type: ignore[arg-type]
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=REPLY_MAX_TOKENS,
                temperature=0.5,
                purpose="companion_reply",
            )
    assert ledger.calls_made == 0

    # record_tokens returning wrong tenant is also caught!
    async def wrong_tenant_meter(messages, max_tokens=700, tenant_id=None, **kwargs):
        _emit_tokens(REPLY_MODEL, "wrong-tenant-uuid", 100, 10)
        return "ok"

    async def _run():
        async with _metered_call_scope(
            ledger,
            raw_llm=wrong_tenant_meter,
            eval_tenant_id=DEFAULT_EVAL_TENANT,
            case_id="t2",
            kind="reply",
            model=REPLY_MODEL,
            purpose="companion_reply",
            temperature=0.5,
            max_tokens=REPLY_MAX_TOKENS,
            messages=[{"role": "user", "content": "hi"}],
        ) as (exec_call, _row):
            await exec_call()

    with pytest.raises(TenantIsolationError):
        asyncio.run(_run())


# ---------------------------------------------------------------------------
# Cost estimate, CLI guard & end-to-end mocked 18-check C+D pipeline
# ---------------------------------------------------------------------------


def test_strict_max_cost_math_uses_friend_redos_2_and_token_limits(synthetic_codex):
    targeted = estimate_phase2_experiment(scope="targeted", codex_dir=synthetic_codex, on="2026-12-19")
    full = estimate_phase2_experiment(scope="full", codex_dir=synthetic_codex, on="2026-12-19")

    assert FRIEND_REDOS == 2 and MAX_REPLY_ATTEMPTS == 3
    assert targeted["eval_tenant_id"] == DEFAULT_EVAL_TENANT
    assert targeted["checks"] == 18
    assert targeted["distinct_reply_situations"] == 18
    assert targeted["baseline_comparability"]["baseline_A_first_draft_pass"] == 10
    assert targeted["baseline_comparability"]["baseline_B_filtered_pass"] == 11
    assert targeted["baseline_comparability"]["judge_fingerprints_matched"] == 18
    assert targeted["strict_reservation_bound_no_http_retry"]["reply_calls"] == 54
    assert targeted["strict_reservation_bound_no_http_retry"]["judge_calls"] == 36
    assert targeted["strict_reservation_bound_no_http_retry"]["total_calls"] == 90
    assert targeted["strict_reservation_bound_with_1x_http_retry"]["total_calls"] == 180
    assert targeted["strict_reservation_bound_no_http_retry"]["max_inr"] > targeted["realistic_estimate"]["estimated_inr"]

    # Full scope: 51 checks across 50 distinct reply situations (anbu-person-04 & 09 share reply)
    assert full["checks"] == 51
    assert full["distinct_reply_situations"] == 50
    assert full["baseline_comparability"]["baseline_A_first_draft_pass"] == 37
    assert full["baseline_comparability"]["baseline_B_filtered_pass"] == 35
    assert full["baseline_comparability"]["judge_fingerprints_matched"] == 51
    assert full["strict_reservation_bound_no_http_retry"]["reply_calls"] == 150
    assert full["strict_reservation_bound_no_http_retry"]["judge_calls"] == 102


def test_live_cli_stays_disabled_without_approved_and_max_inr(capsys):
    assert phase2_main(["--mode", "live"]) == 2
    assert "disabled" in capsys.readouterr().err.lower()
    assert phase2_main(["--mode", "live", "--max-inr", "50"]) == 2
    assert "--approved" in capsys.readouterr().err.lower()
    assert phase2_main(["--mode", "live", "--approved"]) == 2
    assert "--max-inr" in capsys.readouterr().err.lower()


def test_mocked_end_to_end_targeted_18_check_pipeline_and_budget_stop(tmp_path, synthetic_codex):
    calls_seen: list[tuple[str, str | None, str | None, bool | None]] = []

    async def fake_llm(messages, max_tokens=300, tenant_id=None, *, purpose="ai_reply",
                       temperature=0.4, model=None, fallback=None):
        calls_seen.append((purpose, model, tenant_id, fallback))
        assert tenant_id == DEFAULT_EVAL_TENANT
        assert fallback is False
        if purpose == "companion_eval":
            assert "CHAT SO FAR:\n```" in messages[1]["content"]
            assert model == JUDGE_MODEL
            assert temperature == JUDGE_TEMPERATURE
            _emit_tokens(JUDGE_NATIVE, tenant_id, 4500, 40, purpose=purpose)
            return json.dumps({"pass": True, "invented": False, "reason": "mocked pass"})
        assert model == REPLY_MODEL
        _emit_tokens(REPLY_NATIVE, tenant_id, 3000, 50, purpose=purpose)
        return "Romba nalla vishayam, unga kooda pesuradhu sandhosham."

    ledger_file = tmp_path / "full-ledger.json"
    res = asyncio.run(run_phase2_experiment(
        scope="targeted",
        cap_inr=100.0,
        llm_chat=fake_llm,
        codex_dir=synthetic_codex,
        out_dir=tmp_path,
        ledger_path=ledger_file,
        on="2026-12-19",
        run_filters=True,
        write_artifacts=True,
    ))
    assert res["budget_stopped"] is False
    assert res["cmp_A_vs_C"]["graded_shared"] == 18
    assert res["cmp_A_vs_C"]["a_graded_pass"] == 10
    assert res["cmp_B_vs_D"]["graded_shared"] == 18
    assert res["cmp_B_vs_D"]["a_graded_pass"] == 11
    assert res["spent_inr"] <= 100.0
    assert res["calls_made"] == len(calls_seen)
    assert all(r["reconciled"] for r in res["ledger"].records)
    assert all(r["tenant_id"] == DEFAULT_EVAL_TENANT for r in res["ledger"].records)
    assert ledger_file.exists()
    assert res["run_c"].run_id != res["run_d"].run_id
    assert pathlib.Path(res["artifacts"]["run_c_md"]).exists()
    assert pathlib.Path(res["artifacts"]["run_d_md"]).exists()
    assert pathlib.Path(res["artifacts"]["comparison_md"]).exists()
    assert any(c.judge_source == "reused_from_C" for c in res["run_d"].cases)

    # Tight budget stops cleanly mid-run BEFORE exceeding cap!
    tight_ledger = tmp_path / "tight-ledger.json"
    res_stop = asyncio.run(run_phase2_experiment(
        scope="targeted",
        cap_inr=2.0,
        llm_chat=fake_llm,
        codex_dir=synthetic_codex,
        out_dir=tmp_path,
        ledger_path=tight_ledger,
        on="2026-12-19",
        run_filters=True,
        write_artifacts=False,
    ))
    assert res_stop["budget_stopped"] is True
    assert res_stop["blocked_calls"] >= 1
    assert res_stop["spent_inr"] <= 2.0
    assert len(res_stop["run_c"].cases) < len(TARGETED_TUNE_IDS)


# ---------------------------------------------------------------------------
# CORRECTION 1: Safe experiment resumption, unresolved-charge stop, timeout propagation
# ---------------------------------------------------------------------------


def test_resumption_reuses_completed_responses_and_stops_on_unresolved_5th(tmp_path, synthetic_codex):
    """Simulate:
    - Run 1 completes 4 requests, then hits a timeout on the 5th request.
    - Restart 1 with the SAME ledger MUST make ZERO provider calls and stop with UnresolvedChargeError.
    - Also test a clean 4-completed-calls ledger (e.g., interrupted between calls):
      Restart 2 MUST reuse all 4 cached responses with 0 duplicate calls and preserve cumulative spend.
    """
    ledger_path = tmp_path / "private" / "resume-ledger.json"
    provider_calls = 0

    async def fail_on_5th(messages, max_tokens=300, tenant_id=None, *, purpose="ai_reply",
                          temperature=0.4, model=None, fallback=None):
        nonlocal provider_calls
        provider_calls += 1
        if provider_calls == 5:
            raise httpx.ReadTimeout("simulated provider timeout")
        if purpose == "companion_eval":
            _emit_tokens(JUDGE_NATIVE, tenant_id, 4000, 40, purpose=purpose)
            return json.dumps({"pass": True, "invented": False, "reason": "ok"})
        _emit_tokens(REPLY_NATIVE, tenant_id, 2500, 35, purpose=purpose)
        return "Romba nalla vishayam, puriyudhu."

    r1 = asyncio.run(run_phase2_experiment(
        scope="targeted",
        cap_inr=100.0,
        llm_chat=fail_on_5th,
        codex_dir=synthetic_codex,
        out_dir=tmp_path,
        ledger_path=ledger_path,
        on="2026-12-19",
        run_filters=True,
        write_artifacts=False,
    ))
    assert r1["budget_stopped"] is True
    assert "ReadTimeout" in r1["stop_reason"]
    assert provider_calls == 5
    assert r1["calls_made"] == 5
    assert len(r1["unresolved_charges"]) == 1
    assert r1["unresolved_charges"][0]["idx"] == 5
    assert r1["unresolved_charges"][0]["reconciled"] is False
    # Private ledger permissions are 0o600
    assert (ledger_path.stat().st_mode & 0o777) == 0o600

    # Restart with unresolved 5th call -> MUST make 0 provider calls & refuse auto-retry!
    restart_calls = 0

    async def must_not_be_called(messages, max_tokens=300, tenant_id=None, *, purpose="ai_reply",
                                 temperature=0.4, model=None, fallback=None):
        nonlocal restart_calls
        restart_calls += 1
        if purpose == "companion_eval":
            _emit_tokens(JUDGE_NATIVE, tenant_id, 4000, 40, purpose=purpose)
            return json.dumps({"pass": True, "invented": False, "reason": "ok"})
        _emit_tokens(REPLY_NATIVE, tenant_id, 2500, 35, purpose=purpose)
        return "Romba nalla vishayam, puriyudhu."

    r2 = asyncio.run(run_phase2_experiment(
        scope="targeted",
        cap_inr=100.0,
        llm_chat=must_not_be_called,
        codex_dir=synthetic_codex,
        out_dir=tmp_path,
        ledger_path=ledger_path,
        on="2026-12-19",
        run_filters=True,
        write_artifacts=False,
    ))
    assert r2["budget_stopped"] is True
    assert "unresolved" in r2["stop_reason"].lower()
    assert restart_calls == 0
    assert len(r2["unresolved_charges"]) == 1

    # Now simulate clean ledger containing ONLY the 4 completed rows (no unresolved row)
    clean_rows = json.loads(ledger_path.read_text(encoding="utf-8"))[:4]
    completed_4_hashes = {r["hash"] for r in clean_rows}
    clean_ledger_path = tmp_path / "private" / "clean-4-ledger.json"
    clean_ledger_path.parent.mkdir(parents=True, exist_ok=True)
    clean_ledger_path.write_text(json.dumps(clean_rows), encoding="utf-8")
    spend_after_4 = sum(int(x["units"]) for x in clean_rows) / UNITS_PER_INR
    sent_hashes_on_resume: set[str] = set()

    async def resume_llm(messages, max_tokens=300, tenant_id=None, *, purpose="ai_reply",
                         temperature=0.4, model=None, fallback=None):
        nonlocal restart_calls
        from evals.companion_memory.phase2.runner import request_digest
        restart_calls += 1
        sent_hashes_on_resume.add(request_digest(messages, model or REPLY_MODEL, temperature, max_tokens, purpose))
        if purpose == "companion_eval":
            _emit_tokens(JUDGE_NATIVE, tenant_id, 4000, 40, purpose=purpose)
            return json.dumps({"pass": True, "invented": False, "reason": "ok"})
        _emit_tokens(REPLY_NATIVE, tenant_id, 2500, 35, purpose=purpose)
        return "Romba nalla vishayam, puriyudhu."

    r3 = asyncio.run(run_phase2_experiment(
        scope="targeted",
        cap_inr=100.0,
        llm_chat=resume_llm,
        codex_dir=synthetic_codex,
        out_dir=tmp_path,
        ledger_path=clean_ledger_path,
        on="2026-12-19",
        run_filters=True,
        write_artifacts=True,
    ))
    assert r3["budget_stopped"] is False
    # Zero of the 4 completed requests were ever re-sent to the provider!
    assert sent_hashes_on_resume.isdisjoint(completed_4_hashes)
    assert r3["cache_hits"] >= 4
    assert r3["provider_calls_this_run"] == r3["calls_made"] - 4
    assert restart_calls == r3["provider_calls_this_run"]
    assert r3["spent_inr"] > spend_after_4
    assert all(r["reconciled"] for r in r3["ledger"].records)
    # Public markdown/CSV must NOT leak cached raw response text
    pub_md = pathlib.Path(r3["artifacts"]["run_d_md"]).read_text(encoding="utf-8")
    assert "Romba nalla vishayam, puriyudhu." not in pub_md


def test_timeout_during_friend_guard_redo_is_not_swallowed():
    from app.companion import engine

    character = {"id": "eval-timeout", "name": "Anbu", "language": "ta-en", "industry": "general", "chart_guard": False}
    prompt_msgs = [
        {"role": "system", "content": "[MEMORY]\n- None."},
        {"role": "user", "content": "Konjam bore adikudhu."},
    ]
    bad_draft = "வணக்கம், என்ன பண்றீங்க?"
    ledger = SpendingLedger(cap_inr=20.0, on="2026-12-19")

    async def timeout_llm(messages, **kwargs):
        raise httpx.ReadTimeout("redo timed out")

    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(run_existing_engine_filters(
            prompt_msgs=prompt_msgs,
            first_draft=bad_draft,
            character=character,
            ask="Konjam bore adikudhu.",
            memory_note="",
            eval_tenant_id=DEFAULT_EVAL_TENANT,
            case_id="redo-timeout",
            ledger=ledger,
            raw_llm=timeout_llm,
        ))
    assert ledger.calls_made == 1
    assert ledger.records[0]["reconciled"] is False
    assert ledger.records[0]["units"] == ledger.records[0]["reserve_units"] > 0
    assert "ReadTimeout" in ledger.records[0]["error"]
    with pytest.raises(UnresolvedChargeError):
        ledger.assert_no_unresolved()
    assert engine._SAID_TEXT.get() is None


# ---------------------------------------------------------------------------
# CORRECTION 2: Strengthened baseline validation rejects altered notes & first drafts
# ---------------------------------------------------------------------------


def test_baseline_validation_rejects_altered_memory_note_first_draft_and_grade(synthetic_codex):
    verified = json.loads((synthetic_codex / "verified.json").read_text(encoding="utf-8"))
    unfiltered = json.loads((synthetic_codex / "unfiltered-results.json").read_text(encoding="utf-8"))
    cid = TARGETED_TUNE_IDS[0]

    # 1. Altered NON-EMPTY memory note -> MUST fail against frozen cards.py manifest!
    bad_mem = json.loads(json.dumps(verified))
    bad_mem[cid]["memory"] = "- 2026-01-01 · Altered non-empty memory note."
    chk_mem = verify_baseline_comparability(bad_mem, unfiltered, list(TARGETED_TUNE_IDS), codex_dir=synthetic_codex)
    assert chk_mem["comparable"] is False
    assert any("cards.py" in i for i in chk_mem["issues"])

    # 2. Altered first-draft text in verified.json -> MUST fail vs meter.json!
    bad_draft = json.loads(json.dumps(verified))
    bad_draft[cid]["drafts"][0] = "Tampered raw draft."
    chk_draft = verify_baseline_comparability(bad_draft, unfiltered, list(TARGETED_TUNE_IDS), codex_dir=synthetic_codex)
    assert chk_draft["comparable"] is False
    assert any("first draft text mismatch" in i for i in chk_draft["issues"])

    # 3. Altered first-draft grade (`unfiltered` flipped) -> MUST fail!
    bad_grade = json.loads(json.dumps(unfiltered))
    bad_grade[cid]["unfiltered"] = not bad_grade[cid]["unfiltered"]
    chk_grade = verify_baseline_comparability(verified, bad_grade, list(TARGETED_TUNE_IDS), codex_dir=synthetic_codex)
    assert chk_grade["comparable"] is False
    assert any("unfiltered pass grade mismatch" in i for i in chk_grade["issues"])

    # 4. Altered first-draft text in unfiltered-results.json -> MUST fail!
    bad_u_first = json.loads(json.dumps(unfiltered))
    bad_u_first[cid]["first"] = "Tampered visible draft."
    chk_u_first = verify_baseline_comparability(verified, bad_u_first, list(TARGETED_TUNE_IDS), codex_dir=synthetic_codex)
    assert chk_u_first["comparable"] is False
    assert any("unfiltered first-draft text mismatch" in i for i in chk_u_first["issues"])


# ---------------------------------------------------------------------------
# CORRECTION 3: Historical delivery parity (incl. anbu-hemala-02 & anbu-kala-01)
# ---------------------------------------------------------------------------


@needs_real_history
def test_historical_delivery_parity_exact_18_of_18_and_51_of_51():
    from evals.companion_memory import real
    from app.companion import engine

    verified = json.loads((CODEX_DIR / "verified.json").read_text(encoding="utf-8"))
    stories = {s["id"]: s for s in real.load()}

    async def _replay_all(ids: list[str]) -> list[str]:
        mismatches: list[str] = []
        for cid in ids:
            v = verified[cid]
            story = stories[v["story"]]
            probe = next(p for p in story["probes"] if p["id"] == cid)
            ch = dict(story["character"])
            ch.setdefault("tenant_id", real.TENANT)
            ch.setdefault("id", f"eval-{story['id']}")
            probe_at = real._probe_time(story, probe)
            lim = int(ch.get("history_messages") or 50)
            hist_ts = _history_with_ts_for_case(real, story, probe, limit=lim)
            hist = [{"role": m["role"], "content": m["content"]} for m in hist_ts]
            ask = real.ask_of(story, probe)
            pm = engine._build(ch, str(ch.get("default_mood") or "calm"), None, v["memory"], hist, ask)
            drafts = list(v["drafts"])
            idx = [1]
            ledger = SpendingLedger(cap_inr=50.0, on="2026-12-19")

            async def replay_llm(messages, max_tokens=700, tenant_id=None, *, purpose="companion_reply",
                                 temperature=0.5, model=None, fallback=None):
                i = idx[0]
                idx[0] += 1
                _emit_tokens(REPLY_NATIVE, tenant_id, 100, 10, purpose=purpose)
                return drafts[i] if i < len(drafts) else drafts[-1]

            got, _, _, _ = await run_existing_engine_filters(
                prompt_msgs=pm,
                first_draft=drafts[0],
                character=ch,
                ask=ask,
                memory_note=v["memory"],
                eval_tenant_id=DEFAULT_EVAL_TENANT,
                case_id=cid,
                ledger=ledger,
                raw_llm=replay_llm,
                history_with_ts=hist_ts,
                timezone_name=story.get("timezone"),
                probe_at=probe_at,
                person=story.get("person"),
                mood=str(ch.get("default_mood") or "calm"),
            )
            if got != v["reply"]:
                mismatches.append(cid)
        return mismatches

    assert asyncio.run(_replay_all(list(TARGETED_TUNE_IDS))) == []
    assert asyncio.run(_replay_all(sorted(verified))) == []
