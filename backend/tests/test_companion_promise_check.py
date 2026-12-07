"""Tests for platform promise-word checking (no guarantee / 100% / Tamil promise words in replies)."""

from app.companion import promise_check
from app.companion.packs.astrology import PROMISE_WORDS
from tests.test_companion_chart_guard import APP_DATA, _guard
from tests.test_companion_engine import env, reply  # noqa: F401  (env is a fixture)


def test_promise_sentence_found():
    assert promise_check.DEFAULT_PROMISE_WORDS == ("guarantee", "100%")
    text = (
        "உங்க ஜாதகப்படி நல்ல மாற்றம் வர வாய்ப்பு இருக்கு. "
        "கண்டிப்பா அடுத்த வருஷம் வேலை கிடைக்கும்! "
        "It is a Guarantee in life. "
        "2100% is not a match, and guaranteed stays clear, but 100% sure fails."
    )
    found = promise_check.promise_sentences(text, PROMISE_WORDS)
    assert found == [
        "கண்டிப்பா அடுத்த வருஷம் வேலை கிடைக்கும்!",
        "It is a Guarantee in life.",
        "2100% is not a match, and guaranteed stays clear, but 100% sure fails.",
    ]
    assert promise_check.promise_sentences("2027-ல் நல்ல வாய்ப்பு இருக்கு.", PROMISE_WORDS) == []


def test_advice_with_promise_word_caught_for_now():
    # Intentionally caught for now even when the promise word sits inside caring advice rather than a forecast.
    text = "கவலைப்படாதீங்க. மருத்துவரை கண்டிப்பா பாருங்க."
    assert promise_check.promise_sentences(text, PROMISE_WORDS) == ["மருத்துவரை கண்டிப்பா பாருங்க."]


def test_engine_promise_redo_then_cut(env):  # noqa: F811
    _guard(env)
    bad = "[mood: calm] [used: none] குரு உங்கள் 8-ம் வீட்டில் இருக்கிறார். கண்டிப்பா வேலை கிடைக்கும்."
    env.state["replies"] = [bad, bad]
    r = reply(env.jothidar["id"], "Velai kidaikuma?", app_data=APP_DATA)
    assert len(env.state["llm"]) == 2
    assert "no promise words: say it as a chance (கண்டிப்பா)" in env.state["llm"][1]["messages"][-1]["content"]
    assert "கண்டிப்பா" not in r.text
    assert "குரு உங்கள் 8-ம் வீட்டில் இருக்கிறார்." in r.text
    assert r.basis != "handoff"

    # Non-chart_guard characters still enforce DEFAULT_PROMISE_WORDS ("guarantee", "100%").
    other = env.db.add("companions", tenant_id="t1", name="ShopHelper", industry="general", status="live",
                       default_mood="calm", language="en", memory_level=1, knowledge_collection_id=None,
                       sample_lines=[], goals=[], rules=[], chart_guard=False)
    env.state["replies"] = [
        "[mood: calm] [used: none] Good item. I guarantee 100% delivery tomorrow.",
        "[mood: calm] [used: none] Good item. We usually deliver tomorrow.",
    ]
    r2 = reply(other["id"], "Will it arrive?")
    assert len(env.state["llm"]) == 4
    assert "no promise words: say it as a chance (guarantee)" in env.state["llm"][3]["messages"][-1]["content"]
    assert "We usually deliver tomorrow." in r2.text
