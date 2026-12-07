"""Tests for astrology [window: ...] shape validation (verdict labels, dasa-bhukti, no day-of-month)."""

from app.companion.packs.astrology import VERDICT_LABELS, window_problem
from tests.test_companion_chart_guard import APP_DATA, _guard
from tests.test_companion_engine import env, reply  # noqa: F401  (env is a fixture)


def test_low_chance_label_rejected():
    line = "வாய்ப்பு குறைவு, செவ்வாய் தசை - சுக்கிர புத்தி, மே 2027: இப்போ கஷ்டம்"
    assert window_problem(line, "VERDICT") == "the verdict label must be one of the 4"


def test_four_labels_pass():
    for label in VERDICT_LABELS:
        line = f"{label}, செவ்வாய் தசை - சுக்கிர புத்தி, மே 2027 - ஜூலை 2028"
        assert window_problem(line, "VERDICT") is None, label
    missing_dasa = f"{VERDICT_LABELS[0]}, மே 2027"
    assert window_problem(missing_dasa, "VERDICT") == "the line must name the தசை - புத்தி"


def test_time_window_forms_pass():
    assert window_problem("செவ்வாய் தசை - சுக்கிர புத்தி, மே 2027 - ஜூலை 2028: வீடு வாங்கலாம்", "TIME WINDOW") is None
    assert window_problem("ராகு தசை - சனி புத்தி, 2028", "TIME WINDOW") is None
    assert window_problem("2028", "TIME WINDOW") == "the line must name the தசை - புத்தி"
    assert window_problem("செவ்வாய் தசை மட்டும், 2028", "TIME WINDOW") == "the line must name the தசை - புத்தி"


def test_day_rejected():
    bad_lines = [
        f"{VERDICT_LABELS[1]}, செவ்வாய் தசை - சுக்கிர புத்தி, 15 மே 2027",
        "செவ்வாய் தசை - சுக்கிர புத்தி, May 15, 2027",
        "செவ்வாய் தசை - சுக்கிர புத்தி, 5th Jan 2028",
        "செவ்வாய் தசை - சுக்கிர புத்தி, ஜனவரி 14, 2027",
    ]
    for line in bad_lines:
        assert window_problem(line, "TIME WINDOW") == "month and year only, never a day", line
    assert window_problem("செவ்வாய் தசை - சுக்கிர புத்தி, மே 2027 - ஜூலை 2028", "TIME WINDOW") is None


def test_engine_redo_on_bad_label_then_drop(env):  # noqa: F811
    _guard(env)
    bad = "[mood: calm] [used: none] உங்கள் முயற்சிக்கு நேரம் தேவை.\n[window: வாய்ப்பு குறைவு, செவ்வாய் தசை - சுக்கிர புத்தி, மே 2027]"
    env.state["replies"] = [bad, bad]
    r = reply(env.jothidar["id"], "Business panlama?", app_data=APP_DATA)
    assert len(env.state["llm"]) == 2
    assert "verdict label" in env.state["llm"][1]["messages"][-1]["content"]
    assert "வாய்ப்பு குறைவு" not in r.text
    assert "உங்கள் முயற்சிக்கு நேரம் தேவை." in r.text
    assert r.basis != "handoff"
