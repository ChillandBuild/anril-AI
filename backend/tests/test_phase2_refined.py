"""Offline regression checks for the opt-in second prompt experiment."""
from dataclasses import replace

import pytest

from evals.companion_memory.phase2.candidate_prompt import (
    astrotamil_proxy_profile,
    build_candidate_messages,
    candidate_config_hash,
    kelir_proxy_profile,
)
from tests.fixtures.phase2_synthetic import history as synthetic_history


def render(profile, **kwargs):
    return build_candidate_messages(profile, refined=True, **kwargs)[0]["content"]


@pytest.mark.parametrize("request_text,expected", [
    ("Can we talk in English?", "English"),
    ("Please reply in Hindi.", "Hindi"),
    ("Enkitta Tamil la pesunga", "Tamil (Tamil script)"),
    ("Tanglish la pesu", "Tanglish"),
    ("தமிழில் பேசுங்கள்", "Tamil (Tamil script)"),
    ("हिंदी में बात करो", "Hindi"),
])
def test_pref_survives_later_switch_of_script(request_text, expected):
    profile = kelir_proxy_profile(rules=[
        "LANGUAGE FIRST: Otherwise use the language of the person's LAST message.",
        "Never share private details.",
    ])
    history = [
        {"role": "user", "content": request_text},
        {"role": "assistant", "content": "Speak in French"},
        {"role": "user", "content": "I study French."},
    ]
    system = render(profile, history=history, user_message="Epdi irukka?")
    assert f"Reply in {expected}" in system.split("[LANGUAGE")[-1]
    assert "LAST message" not in system
    assert "Never share private details." in system


def test_app_then_latest_explicit_request_then_saved_preference_then_default():
    profile = astrotamil_proxy_profile()
    ctx = dict(memory="- 2026-12-19 · User asked to speak in English.", user_message="Hello")
    assert "Reply in Tamil (Tamil script)" in render(profile, user_message="I enjoy English films")
    assert "Reply in English" in render(profile, **ctx)
    ctx["history"] = [{"role": "user", "content": "Speak in Hindi please"}]
    assert "Reply in Hindi" in render(profile, **ctx)
    ctx["user_message"] = "Switch to Tanglish"
    assert "Reply in Tanglish" in render(profile, **ctx)
    assert "Reply in English" in render(replace(profile, reply_language_override="en"), **ctx)


def test_refinement_keeps_old_prompt_reproducible_and_preserves_history():
    profile = kelir_proxy_profile()
    context = dict(history=[{"role": "user", "content": "I gave the book to my cousin."}],
                   memory="The appointment is at 7:15.", user_message="When is it?")
    before = build_candidate_messages(profile, **context)
    after = build_candidate_messages(profile, refined=True, **context)
    assert before == build_candidate_messages(profile, refined=False, **context)
    assert after[1:] == before[1:]
    assert after[0]["content"].count(context["memory"]) == 1
    assert after[0]["content"] != before[0]["content"]
    assert candidate_config_hash(profile, refined=True) != candidate_config_hash(profile)


def test_mirroring_is_only_a_fallback_and_translation_is_not_a_switch():
    profile = kelir_proxy_profile(rules=[
        "LANGUAGE FIRST: Otherwise use the language of the person's LAST message.",
    ])
    assert "Match the user's latest language" in render(profile, user_message="Hello")
    history = [{"role": "user", "content": "Englishla pesunga"},
               {"role": "user", "content": "Translate this into Hindi"},
               {"role": "user", "content": "My friend said 'speak in Tamil'."}]
    assert "Reply in English" in render(profile, history=history, user_message="Hi!")
    assert "Reply in Hindi" in render(profile, history=history, user_message="I prefer Hindi")


def test_refined_handoff_uses_the_targeted_set_and_an_independent_cache(tmp_path, monkeypatch):
    import asyncio

    from app.services import gemini_client
    from evals.companion_memory.phase2 import runner

    codex_dir = synthetic_history.install(monkeypatch, tmp_path / "codex")
    calls = []

    async def fake(messages, *, tenant_id, model, purpose, fallback, **kwargs):
        assert tenant_id == runner.DEFAULT_EVAL_TENANT and fallback is False
        calls.append(purpose)
        gemini_client.record_tokens(tenant_id, purpose, "gemini", model.split("/")[-1], 110, 10)
        if purpose == "companion_eval":
            assert "CHAT SO FAR" in messages[-1]["content"]
            return '{"pass":true, "invented":false, "reason":"mock"}'
        system = messages[0]["content"]
        assert system.count("[REPLY PRIORITIES]") == 1
        assert "LANGUAGE FIRST:" not in system and "[MEMORY]" in system
        return "Sari, puriyudhu."

    def run():
        return asyncio.run(runner.run_phase2_experiment(
            refined=True, codex_dir=codex_dir, cap_inr=25, llm_chat=fake, ledger_path=tmp_path / "v3.json",
            out_dir=tmp_path, write_artifacts=False,
        ))

    report = run()
    assert report["run_c"].selected_cases == list(runner.TARGETED_TUNE_IDS)
    assert all(case.split == "tune" for case in report["run_d"].cases)
    assert "targeted-v3" in report["run_d"].run_id
    assert report["cmp_A_vs_C"]["a_graded_pass"] == 10
    assert report["cmp_B_vs_D"]["a_graded_pass"] == 11
    assert len(calls) >= 36
    before = len(calls)
    restarted = run()
    # The same mocked draft can cause identical redo requests within the first pass.
    assert restarted["cache_hits"] == before + report["cache_hits"]
    assert restarted["provider_calls_this_run"] == 0 and len(calls) == before
    assert restarted["spent_inr"] == report["spent_inr"]
