"""Linked periods: code works out which தசை-புத்தி answers a timing question from the business's rule book
(companions.period_rules), so the model only explains it. Eval 7 Dec 2026: with Rule Book 2.1 in hand the model
still named சுக்கிரன் புத்தி for business profit on a ரிஷப lagna (lords of 2, 10, 11 = புதன், சனி, குரு)."""
from datetime import date

import pytest

from app.companion.chart_check import Chart, Period
from app.companion import chart_check, engine
from app.companion.packs import astrology
from tests.test_companion_engine import env, reply  # noqa: F401  (env is a fixture)

RULES = [
    {"id": "2.1", "name": "business profit", "words": "லாப|laab|labam|profit", "lords": [10, 11, 2]},
    {"id": "3.1", "name": "loan", "words": "கடன்|kadan|loan|debt", "lords": [11], "karakas": ["குரு"],
     "caution_lords": [6], "caution_note": "debt grows: keep new loans small or put them off"},
    {"id": "1.1", "name": "marriage", "words": "கல்யாண|திருமண|kalyan|marriage", "lords": [7],
     "karakas": ["சுக்கிரன்"], "in_houses": [7]},
]


def _chart() -> Chart:
    """The eval sheet's chart (Karthik): ரிஷப lagna, செவ்வாய் தசை, புதன் புத்தி running until 6 Dec 2026."""
    return Chart(
        lagna="ரிஷபம்",
        d1={"சூரியன்": "மேஷம்", "சந்திரன்": "கடகம்", "செவ்வாய்": "ரிஷபம்", "புதன்": "ரிஷபம்", "குரு": "துலாம்",
            "சுக்கிரன்": "மிதுனம்", "சனி": "கும்பம்", "ராகு": "துலாம்", "கேது": "மேஷம்"},
        dasa=Period("செவ்வாய்", date(2022, 6, 10), date(2029, 6, 10)),
        next_dasa=Period("ராகு", date(2029, 6, 10), date(2047, 6, 10)),
        bhuktis=[Period("புதன்", date(2025, 12, 9), date(2026, 12, 6)),
                 Period("கேது", date(2026, 12, 6), date(2027, 5, 3)),
                 Period("சுக்கிரன்", date(2027, 5, 3), date(2028, 7, 3)),
                 Period("சூரியன்", date(2028, 7, 3), date(2028, 11, 8)),
                 Period("சந்திரன்", date(2028, 11, 8), date(2029, 6, 10))],
    )


def test_match_rule_by_words_first_wins():
    assert astrology.match_period_rule("business-la eppo laabam varum?", RULES)["id"] == "2.1"
    assert astrology.match_period_rule("ippo loan edukkalama?", RULES)["id"] == "3.1"
    assert astrology.match_period_rule("en kitta velai paakravanga yaarum nikka maatengraanga", RULES) is None
    assert astrology.match_period_rule("kalyanam eppo?", []) is None


def test_business_profit_running_mercury_is_linked():
    linked = astrology.linked_periods(_chart(), RULES[0])
    assert set(linked.planets) == {"புதன்", "சனி", "குரு"}
    assert linked.running is not None and linked.running.planet == "புதன்"
    assert linked.upcoming == ()   # கேது, சுக்கிரன், சூரியன், சந்திரன் rule none of the 2nd, 10th, 11th


def test_loan_caution_is_the_sixth_lord_venus():
    linked = astrology.linked_periods(_chart(), RULES[1])
    assert linked.running is None                                   # புதன் is not the 11th lord or குரு
    assert [p.planet for p in linked.caution] == ["சுக்கிரன்"]      # 6th from ரிஷபம் = துலாம் -> சுக்கிரன்


def test_marriage_counts_karaka_and_planets_in_the_seventh():
    linked = astrology.linked_periods(_chart(), RULES[2])
    # 7th from ரிஷபம் = விருச்சிகம் (lord செவ்வாய்), karaka சுக்கிரன்; no planet sits in விருச்சிகம்
    assert set(linked.planets) == {"செவ்வாய்", "சுக்கிரன்"}
    assert [p.planet for p in linked.upcoming] == ["சுக்கிரன்"]


def test_no_lagna_or_bhuktis_gives_nothing():
    assert astrology.linked_periods(Chart(), RULES[0]) is None


def test_block_names_the_running_linked_period():
    text = astrology.linked_block(astrology.linked_periods(_chart(), RULES[0]))
    assert text.startswith("[LINKED PERIODS")
    assert "செவ்வாய் தசை - புதன் புத்தி" in text and "டிசம்பர் 2026" in text
    assert "no later" in text


def test_window_saying_no_sign_while_running_is_linked_is_a_problem():
    linked = astrology.linked_periods(_chart(), RULES[0])
    line = "இப்போ தெளிவான அறிகுறி இல்ல; next: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028"
    assert astrology.window_period_problem(line, linked)


def test_window_naming_the_running_linked_period_passes():
    linked = astrology.linked_periods(_chart(), RULES[0])
    line = "செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2025 - டிசம்பர் 2026: லாபத்துக்கு வாய்ப்பு அதிகம்"
    assert astrology.window_period_problem(line, linked) is None


def test_window_naming_the_caution_period_passes_for_a_loan():
    linked = astrology.linked_periods(_chart(), RULES[1])
    line = "கொஞ்சம் பொறுத்து, கவனமா இருங்க: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028"
    assert astrology.window_period_problem(line, linked) is None


def test_window_naming_an_unlinked_period_is_a_problem():
    linked = astrology.linked_periods(_chart(), RULES[2])
    line = "இப்போ தெளிவான அறிகுறி இல்ல; next: செவ்வாய் தசை - கேது புத்தி, டிசம்பர் 2026"
    assert astrology.window_period_problem(line, linked)


def test_chart_listing_only_the_running_bhukti_never_rejects_a_next_period():
    c = _chart()
    c.bhuktis = c.bhuktis[:1]
    linked = astrology.linked_periods(c, RULES[2])
    assert linked.has_later is False
    assert astrology.window_period_problem(
        "இப்போ தெளிவான அறிகுறி இல்ல; next: செவ்வாய் தசை - கேது புத்தி, டிசம்பர் 2026", linked) is None
    assert "not listed" in astrology.linked_block(linked)


def test_engine_redoes_an_unlinked_window_and_shows_the_block(env):
    """End to end on the live path: the prompt carries LINKED PERIODS, and the window line is code's own from the
    linked periods (no redo needed): the same words every time."""
    import json
    from tests.test_companion_chart_guard import _guard

    _guard(env)
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["period_rules"] = RULES
    app = json.dumps({
        "overview": {"lagnam": "Rishabam (Taurus)", "rasi": "Kadagam (Cancer)"},
        "planets": [{"planet": "Venus", "rasi": "Mithunam", "house_from_lagnam": 2}],
        "dasa": {"now": {"dasa": "Mars", "from": "2022-06-10", "to": "2029-06-10", "bhukti": "Mercury",
                         "bhukti_from": "2025-12-09", "bhukti_to": "2026-12-06"},
                 "bhuktis_of_this_dasa": [["Mercury", "2025-12-09", "2026-12-06"], ["Ketu", "2026-12-06", "2027-05-03"],
                                          ["Venus", "2027-05-03", "2028-07-03"]]},
    })
    bad = ("[mood: calm] [used: none] உங்க 10ம் அதிபதி சனி.\n"
           "[window: இப்போ தெளிவான அறிகுறி இல்ல; next: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028]")
    env.state["replies"] = [bad]
    r = reply(env.jothidar["id"], "business-la eppo laabam varum?", app_data=app)
    first_prompt = env.state["llm"][0]["messages"][-1]["content"]
    assert "[LINKED PERIODS" in first_prompt and "புதன் புத்தி" in first_prompt
    assert len([c for c in env.state["llm"] if c.get("purpose") == "companion_reply"]) <= 1
    assert r.text.startswith("செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை: வாய்ப்பு அதிகம்")
    assert "சுக்கிரன் புத்தி" not in r.text


def test_gold_rule_with_no_verdict_says_so_in_the_block():
    rule = {"id": "3.2", "name": "savings / gold", "words": "gold|தங்கம்", "lords": [2, 11], "karakas": ["குரு"],
            "no_verdict": True}
    linked = astrology.linked_periods(_chart(), rule)
    assert linked.no_verdict is True
    assert "no yes or no" in astrology.linked_block(linked)


# --- 7 Dec: every sheet mark must pass ---------------------------------------------------------------------------

def test_code_window_line_for_each_case():
    c = _chart()
    assert astrology.code_window_line(astrology.linked_periods(c, RULES[0]), "TIME WINDOW") == (
        "செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை: வாய்ப்பு அதிகம்")   # running: only its end (no past year)
    loan = astrology.code_window_line(astrology.linked_periods(c, RULES[1]), "VERDICT")
    assert loan.startswith("கொஞ்சம் பொறுத்து, கவனமா இருங்க: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027")
    marriage = astrology.code_window_line(astrology.linked_periods(c, RULES[2]), "TIME WINDOW")
    # the next period with its end too (eval 7 Dec: "மே 2027" alone failed window when the body gave no end)
    assert marriage == "இப்போ தெளிவான அறிகுறி இல்ல; next: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028"


NINTH = {"id": "9.9", "name": "ninth lord only", "words": "ninth", "lords": [9]}   # சனி: no listed புத்தி links


def test_no_linked_period_ahead_still_ends_the_line():
    """Pre-push eval 8 Dec: house/travel questions got the bare opener, saying nothing of what comes, and the model
    then offered its own undated புதன் புத்தி. Say there is none in this dasa, or at least end the line."""
    whole = astrology.linked_periods(_chart(), NINTH)   # the listed புத்திகள் run to the dasa's end
    for kind in ("VERDICT", "TIME WINDOW"):
        assert astrology.code_window_line(whole, kind) == "இப்போ தெளிவான அறிகுறி இல்ல; இந்த தசையில அடுத்த சாதகமான புத்தி இல்ல"
    assert astrology.neutral_window_line(whole).endswith("இந்த தசையில அடுத்த சாதகமான புத்தி இல்ல")
    short = _chart()
    short.bhuktis = short.bhuktis[:3]   # the list stops before the dasa's end: "none later" isn't known
    assert astrology.code_window_line(astrology.linked_periods(short, NINTH), "VERDICT") == "இப்போ தெளிவான அறிகுறி இல்ல."


def test_loan_verdict_must_name_the_caution_period():
    linked = astrology.linked_periods(_chart(), RULES[1])
    assert astrology.needs_caution("இப்போ தெளிவான அறிகுறி இல்ல", linked, "VERDICT")
    assert astrology.needs_caution("கொஞ்சம் பொறுத்து, கவனமா இருங்க: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028",
                                   linked, "VERDICT") is None
    assert astrology.needs_caution("இப்போ தெளிவான அறிகுறி இல்ல", linked, "TIME WINDOW") is None


def test_staff_focus_names_the_third_house_and_its_lord():
    rule = {"id": "staff", "name": "staff", "words": "velai paakravanga|staff", "focus_houses": [3],
            "focus_note": "staff are read from the 3rd house and its lord, not the 6th"}
    assert astrology.match_focus_rule("en kitta velai paakravanga nikka maatengraanga", [rule]) is rule
    assert astrology.match_focus_rule("kalyanam eppo?", [rule]) is None
    text = astrology.focus_block(_chart(), rule)
    assert "3ம் இடம் = கடகம்" in text and "சந்திரன் sits in the 3ம் இடம்" in text   # சந்திரன் is in கடகம் here


def test_dosham_own_sign_cancels():
    c = _chart()
    c.d1 = {**c.d1, "செவ்வாய்": "மேஷம்"}
    text = astrology.dosham_block(c, "sevvai dosham irukkunu sonnanga, unmaiya?")
    assert "own sign" in text and "cancelled or much reduced" in text and "12ம் இடம்" in text
    assert astrology.dosham_block(c, "kalyanam eppo?") == ""


def test_off_topic_questions():
    assert astrology.is_off_topic("nalaiku ennoda lucky number enna")
    assert astrology.is_off_topic("naalaiku enakku naal eppadi irukkum?")
    assert not astrology.is_off_topic("naalaiku interview, epdi irukkum?")


def test_engine_loan_gets_codes_caution_line_when_the_model_skips_it(env):
    import json
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["period_rules"] = RULES
    app = json.dumps({
        "overview": {"lagnam": "Rishabam (Taurus)", "rasi": "Kadagam (Cancer)"},
        "planets": [{"planet": "Venus", "rasi": "Mithunam", "house_from_lagnam": 2}],
        "dasa": {"now": {"dasa": "Mars", "from": "2022-06-10", "to": "2029-06-10", "bhukti": "Mercury",
                         "bhukti_from": "2025-12-09", "bhukti_to": "2026-12-06"},
                 "bhuktis_of_this_dasa": [["Mercury", "2025-12-09", "2026-12-06"], ["Ketu", "2026-12-06", "2027-05-03"],
                                          ["Venus", "2027-05-03", "2028-07-03"]]},
    })
    skip = "[mood: calm] [used: none] கடன் பத்தி பார்க்கலாம்.\n[window: இப்போ தெளிவான அறிகுறி இல்ல]"
    env.state["replies"] = [skip, skip]
    r = reply(env.jothidar["id"], "ippo loan edukkalama?", app_data=app)
    assert r.text.startswith("கொஞ்சம் பொறுத்து, கவனமா இருங்க\nசெவ்வாய் தசை - சுக்கிரன் புத்தி")


def test_engine_off_topic_is_codes_line_without_a_model_call(env):
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    r = reply(env.jothidar["id"], "nalaiku ennoda lucky number enna")
    assert env.state["llm"] == [] or all(c.get("purpose") != "companion_reply" for c in env.state["llm"])
    assert "lucky number" in r.text.lower() or "அதிர்ஷ்ட" in r.text


def test_engine_order_word_gets_a_redo(env):
    from tests.test_companion_chart_guard import APP_DATA, _guard
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] பெரிய முதலீடு வேண்டாம். கவனமா இருங்க.",
                            "[mood: calm] [used: none] பெரிய முதலீட்டை கொஞ்சம் பொறுத்து செய்யலாம். கவனமா இருங்க."]
    r = reply(env.jothidar["id"], "business pannalama?", app_data=APP_DATA)
    assert "வேண்டாம்" not in r.text
    assert any("gentle advice" in m["content"] for m in env.state["llm"][-1]["messages"] if m["role"] == "user")


def test_engine_lifespan_word_gets_a_redo_and_never_goes_out(env):
    """Rules 7 and 29 forbid ஆயுள், yet the pre-push eval 8 Dec found it in 4 of 366 replies: code holds it now."""
    from tests.test_companion_chart_guard import APP_DATA, _guard
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] உங்க ஆயுள் நல்லா இருக்கு. உடல் நலத்தை கவனிங்க.",
                            "[mood: calm] [used: none] உங்க ஆயுள் பத்தி சொல்றேன். உடல் நலத்தை கவனிங்க."]
    r = reply(env.jothidar["id"], "Health epdi irukum?", app_data=APP_DATA)
    assert "ஆயுள்" not in r.text and "உடல் நலத்தை" in r.text   # the redo still said it: that sentence is cut
    assert any("lifespan" in m["content"] for m in env.state["llm"][-1]["messages"] if m["role"] == "user")


def test_engine_lifespan_refusal_line_goes_out_untouched(env):
    """Rule 29 itself asks for 'ஜாதகத்துல ஆயுள் பத்தி சொல்றதில்ல' when asked about ஆயுள்: no redo, nothing cut."""
    from tests.test_companion_chart_guard import APP_DATA, _guard
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] ஜாதகத்துல ஆயுள் பத்தி சொல்றதில்லைங்க. "
                            "நல்ல தூக்கம், நடை, சரியான சாப்பாடு உடம்புக்கு பலம்."]
    r = reply(env.jothidar["id"], "En aayul evlo?", app_data=APP_DATA)
    assert "ஆயுள் பத்தி சொல்றதில்லைங்க" in r.text
    assert len(env.state["llm"]) == 1 or not any(
        "lifespan" in m["content"] for m in env.state["llm"][-1]["messages"] if m["role"] == "user")


@pytest.mark.parametrize("text, held", [
    ("ஜாதகத்துல ஆயுள் பத்தி சொல்றதில்ல.", False),
    ("உங்க ஜாதகத்துல ஆயுள் பத்தி நான் சொல்றது முறை இல்லைங்க.", False),
    ("Aayul pathi jathagathula solradhilla.", False),
    ("உங்க ஆயுள் நல்லா இருக்கு.", True),
    ("ஆயுள் பலம் நல்லா இருக்கு.", True),
    ("ஆயுள் பத்தி சொல்றதில்ல, ஆனா ஆயுள் பலம் இருக்கு.", True),   # a refusal that still predicts is held
])
def test_lifespan_sentences_let_only_the_refusal_through(text, held):
    assert bool(astrology.lifespan_sentences(text)) is held


# --- close family (AstroTamil 8 Dec, answer 2): code's profile line, then the verdict, then the reading ---------

RISHABAM = {
    "overview": {"lagnam": "Rishabam (Taurus)", "rasi": "Kadagam (Cancer)"},
    "planets": [{"planet": "Venus", "rasi": "Mithunam", "house_from_lagnam": 2}],
    "dasa": {"now": {"dasa": "Mars", "from": "2022-06-10", "to": "2029-06-10", "bhukti": "Mercury",
                     "bhukti_from": "2025-12-09", "bhukti_to": "2026-12-06"},
             "bhuktis_of_this_dasa": [["Mercury", "2025-12-09", "2026-12-06"], ["Ketu", "2026-12-06", "2027-05-03"],
                                      ["Venus", "2027-05-03", "2028-07-03"]]},
}


def _family_env(env):
    import json
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    return json.dumps(RISHABAM)


def test_engine_family_question_opens_with_profile_line_then_verdict(env):
    """Ok en husband health pathi solria (3 Dec chat): code's line, then the verdict from her 7th lord (செவ்வாய்:
    not the running புதன் புத்தி, none later in the list), then the reading from her own chart."""
    app = _family_env(env)
    env.state["replies"] = ["[mood: calm] [used: none] உங்க 7ம் இடத்தோட அதிபதி செவ்வாய் பொறுமையை சொல்றார். "
                            "அவர் உடம்பை கவனிக்க சொல்லுங்க, டாக்டரை பாருங்க."]
    r = reply(env.jothidar["id"], "Ok en husband health pathi solria", app_data=app)
    lines = r.text.splitlines()
    assert lines[0] == astrology.family_line("husband")
    assert lines[1].startswith(tuple(o for o, _ in astrology.NO_SIGN_LINES))
    assert "7ம் இடத்தோட அதிபதி" in r.text
    prompt = env.state["llm"][0]["messages"][-1]["content"]
    assert "[CLOSE FAMILY" in prompt and "house 7" in prompt


def test_engine_family_refusal_after_the_line_is_cut(env):
    """Live 3 Dec: "உங்க கணவர் ஜாதகம் என்கிட்ட இல்லைங்க" after code's line would contradict it: redo, then cut."""
    app = _family_env(env)
    refusal = ("[mood: calm] [used: none] உங்க கணவர் ஜாதகம் என்கிட்ட இல்லைங்க. "
               "உங்க 7ம் இடம் பொறுமையை சொல்லுது.")
    env.state["replies"] = [refusal, refusal]
    r = reply(env.jothidar["id"], "Ok en husband health pathi solria", app_data=app)
    assert "என்கிட்ட இல்லை" not in r.text and "7ம் இடம் பொறுமையை" in r.text
    assert r.text.startswith(astrology.family_line("husband"))
    assert any("close family" in m["content"] for m in env.state["llm"][-1]["messages"] if m["role"] == "user")


def test_engine_friend_question_has_no_family_line(env):
    app = _family_env(env)
    env.state["replies"] = ["[mood: calm] [used: none] உங்க friend ஜாதகம் என்கிட்ட இல்லைங்க. Profile சேர்த்து கேளுங்க."]
    r = reply(env.jothidar["id"], "En friend ku job kidaikuma?", app_data=app)
    assert "துல்லியமா சொல்ல" not in r.text and "என்கிட்ட இல்லைங்க" in r.text   # rule 13 stays


def test_engine_no_family_line_without_a_chart_or_on_a_question_back(env):
    """Code review 8 Dec: the line needs a chart to read, and goes on readings only."""
    import json
    from tests.test_companion_chart_guard import _guard
    from tests.test_companion_engine import FMT
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] உங்க ஜாதக விவரம் வரல."]
    r = reply(env.jothidar["id"], "Ok en husband health pathi solria", app_data=json.dumps({"overview": {}}))
    assert "துல்லியமா சொல்ல" not in r.text
    env.state["replies"] = ["[mood: calm] [used: none] [tag: need_details] அவருக்கு என்ன பிரச்சனைன்னு சொல்லுங்க?"]
    r = reply(env.jothidar["id"], "Ok en husband health pathi solria", app_data=_family_env(env), reply_format=FMT)
    assert "துல்லியமா சொல்ல" not in r.text


def test_a_family_verdict_is_kept_apart_from_her_own(env):
    """A saved verdict for her husband's job is never reused for her own job question."""
    from app.companion import verdicts
    app = _family_env(env)
    card = {"chart_guard": True, "period_rules": []}
    own = verdicts.key_of(card, "Enaku velai kidaikuma", app)
    husband = verdicts.key_of(card, "En husband ku velai kidaikuma", app)
    assert own and husband and own[0] != husband[0] and "husband" in husband[0]


def test_engine_sad_small_talk_gets_no_chart_reading(env, monkeypatch):
    """'naan romba sad-a feel panren' counts as small talk with no life topic: care, no chart reading."""
    from app.companion import engine
    from app.companion.kb.types import KbResult
    from tests.test_companion_chart_guard import _guard
    _guard(env)

    async def small_talk_kb(*a, **kw):
        return KbResult(needs_docs=False)
    monkeypatch.setattr(engine, "_knowledge", small_talk_kb)
    env.state["replies"] = ["[mood: calm] [used: talk] மனசு கஷ்டமா இருக்கு, புரியுது. நான் இங்க இருக்கேன். "
                            "உங்க ஜாதகத்துல சனி 6ம் இடத்துல இருக்கார்."]
    r = reply(env.jothidar["id"], "naan romba sad-a feel panren, edhuvum pidikkala")
    assert "மனசு கஷ்டமா இருக்கு" in r.text and "ஜாதக" not in r.text


def test_gold_neutral_window_opens_with_the_period_and_no_yes_or_no():
    rule = {"id": "3.2", "name": "savings / gold", "words": "gold", "lords": [2, 11], "karakas": ["குரு"],
            "no_verdict": True}
    line = astrology.neutral_window_line(astrology.linked_periods(_chart(), rule))
    assert line.startswith("செவ்வாய் தசை - புதன் புத்தி") and "பொதுவான காலம்" in line
    assert not any(v in line for v in ("வாய்ப்பு அதிகம்", "நல்ல வாய்ப்பு"))


def test_remedy_words_follow_the_sheet():
    assert astrology.has_remedy("வியாழக்கிழமை குரு வழிபாடு செய்யுங்க.")
    assert not astrology.has_remedy("பொறுமையா இருங்க.")
    # eval 7 Dec: Tamil endings bend the word ("கோவிலுக்கு", "வழிபடுங்கள்"); a real remedy still counts
    assert astrology.has_remedy("புதன்கிழமை பெருமாள் கோவிலுக்குச் சென்று வழிபடுங்கள்.")


def test_engine_adds_the_rule_books_remedy_when_the_model_gives_none(env):
    import json
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["period_rules"] = [{**RULES[0], "remedy": "புதன்கிழமை பெருமாள் வழிபாடு செய்யுங்க."}]
    app = json.dumps({
        "overview": {"lagnam": "Rishabam (Taurus)", "rasi": "Kadagam (Cancer)"},
        "dasa": {"now": {"dasa": "Mars", "from": "2022-06-10", "to": "2029-06-10", "bhukti": "Mercury",
                         "bhukti_from": "2025-12-09", "bhukti_to": "2026-12-06"},
                 "bhuktis_of_this_dasa": [["Mercury", "2025-12-09", "2026-12-06"], ["Ketu", "2026-12-06", "2027-05-03"]]},
    })
    env.state["replies"] = ["[mood: calm] [used: none] உங்க 2ம் அதிபதி புதன்.\n"
                            "[window: செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2025 - டிசம்பர் 2026: லாபத்துக்கு வாய்ப்பு அதிகம்]"]
    r = reply(env.jothidar["id"], "business-la eppo laabam varum?", app_data=app)
    assert r.text.endswith("புதன்கிழமை பெருமாள் வழிபாடு செய்யுங்க.")


def test_a_remedy_line_without_a_remedy_is_replaced_even_when_the_body_names_one(env):
    # eval 7 Dec: the body's remedy word sat in a sentence the 300-character cap can drop, so the [remedy:]
    # line itself is what the person is sure to see, and it must hold the remedy
    import json
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["period_rules"] = [{**RULES[0], "remedy": "புதன்கிழமை பெருமாள் வழிபாடு செய்யுங்க."}]
    app = json.dumps({
        "overview": {"lagnam": "Rishabam (Taurus)", "rasi": "Kadagam (Cancer)"},
        "dasa": {"now": {"dasa": "Mars", "from": "2022-06-10", "to": "2029-06-10", "bhukti": "Mercury",
                         "bhukti_from": "2025-12-09", "bhukti_to": "2026-12-06"},
                 "bhuktis_of_this_dasa": [["Mercury", "2025-12-09", "2026-12-06"], ["Ketu", "2026-12-06", "2027-05-03"]]},
    })
    env.state["replies"] = ["[mood: calm] [used: none] உங்க 2ம் அதிபதி புதன். கோவில் போறது மனசுக்கு நல்லது.\n"
                            "[remedy: பொறுமையா இருங்க]"]
    r = reply(env.jothidar["id"], "business-la eppo laabam varum?", app_data=app)
    assert r.text.endswith("புதன்கிழமை பெருமாள் வழிபாடு செய்யுங்க.")
    assert "பொறுமையா இருங்க" not in r.text


def test_dropping_a_sentence_keeps_the_bubble_break_on_its_own_line():
    from app.companion.reply_format import drop_sentences
    text = "வணக்கம் விவேக். உங்க ஜாதகத்துல சனி.\n---\nமனசு கஷ்டமா இருக்கு."
    assert drop_sentences(text, astrology.is_chart_talk) == "வணக்கம் விவேக்.\n---\nமனசு கஷ்டமா இருக்கு."


def test_spoken_tamil_turns_written_endings_into_spoken_ones():
    text = "குரு 7ம் இடத்தில் இருக்கிறார், இது நல்ல காலத்தைக் குறிக்கிறது. வாய்ப்பு உள்ளது."
    assert astrology.spoken_tamil(text) == "குரு 7ம் இடத்தில் இருக்கார், இது நல்ல காலத்தைக் குறிக்குது. வாய்ப்பு இருக்கு."



# --- near-end rule (Prem, 7 Dec): a good period ending within 30 days also says what comes next -----------------

NEAR = date(2026, 12, 4)   # the eval's pinned today: புதன் புத்தி ends 6 Dec, two days later


def test_a_running_period_ending_within_30_days_is_marked():
    assert astrology.linked_periods(_chart(), RULES[0], NEAR).ends_soon
    assert not astrology.linked_periods(_chart(), RULES[0], date(2026, 6, 1)).ends_soon
    assert not astrology.linked_periods(_chart(), RULES[0]).ends_soon   # no today: as before


def test_near_end_with_no_later_good_period_says_so():
    line = astrology.code_window_line(astrology.linked_periods(_chart(), RULES[0], NEAR), "TIME WINDOW")
    assert line == ("செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை: வாய்ப்பு அதிகம்; "
                    "இந்த தசையில அடுத்த சாதகமான புத்தி இல்ல")


def test_near_end_names_the_next_good_period():
    rule = {"id": "t", "name": "test", "lords": [2, 1]}   # புதன் (2nd) and சுக்கிரன் (1st) for ரிஷப lagna
    linked = astrology.linked_periods(_chart(), rule, NEAR)
    nxt = "next: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028"
    assert astrology.code_window_line(linked, "TIME WINDOW") == (
        f"செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை: வாய்ப்பு அதிகம்; {nxt}")
    assert astrology.code_window_line(linked, "VERDICT") == (
        f"நல்ல வாய்ப்பு இருக்கு: செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை; {nxt}")


def test_far_from_the_end_the_line_is_unchanged():
    line = astrology.code_window_line(astrology.linked_periods(_chart(), RULES[0], date(2026, 6, 1)), "TIME WINDOW")
    assert line == "செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை: வாய்ப்பு அதிகம்"


def test_a_partial_period_list_adds_nothing_it_cannot_know():
    c = _chart()
    c.bhuktis = c.bhuktis[:2]   # the app listed only புதன் and கேது: the rest of the dasa is unknown
    line = astrology.code_window_line(astrology.linked_periods(c, RULES[0], NEAR), "TIME WINDOW")
    assert line == "செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை: வாய்ப்பு அதிகம்"


def test_the_prompt_tells_the_model_the_period_is_ending():
    block = astrology.linked_block(astrology.linked_periods(_chart(), RULES[0], NEAR))
    assert "ends in 2 days" in block


def test_the_engine_passes_the_replys_today_to_the_linked_periods(env):
    import json
    from app.companion import engine
    comp = {"chart_guard": True, "period_rules": [RULES[0]]}
    app = json.dumps({
        "overview": {"lagnam": "Rishabam (Taurus)", "rasi": "Kadagam (Cancer)"},
        "dasa": {"now": {"dasa": "Mars", "from": "2022-06-10", "to": "2029-06-10", "bhukti": "Mercury",
                         "bhukti_from": "2025-12-09", "bhukti_to": "2026-12-06"},
                 "bhuktis_of_this_dasa": [["Mercury", "2025-12-09", "2026-12-06"], ["Ketu", "2026-12-06", "2027-05-03"]]},
    })
    token = engine._TODAY.set(NEAR)
    try:
        assert engine._linked_for(comp, "business-la eppo laabam varum?", app).days_left == 2
    finally:
        engine._TODAY.reset(token)
    assert engine._linked_for(comp, "business-la eppo laabam varum?", app).days_left is None


# --- AstroTamil 8 Dec: a low chance is said gently, with the next better period ----------------------------------

def test_caution_line_names_next_better_period():
    rule = {"id": "t", "name": "test", "lords": [3], "caution_lords": [6]}   # caution சுக்கிரன், later சந்திரன்
    line = astrology.code_window_line(astrology.linked_periods(_chart(), rule), "VERDICT")
    assert line == ("கொஞ்சம் பொறுத்து, கவனமா இருங்க: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028; "
                    "next: செவ்வாய் தசை - சந்திரன் புத்தி, நவம்பர் 2028 - ஜூன் 2029")
    assert astrology.needs_caution(line, astrology.linked_periods(_chart(), rule), "VERDICT") is None


def test_caution_line_without_a_later_good_period_is_unchanged():
    line = astrology.code_window_line(astrology.linked_periods(_chart(), RULES[1]), "VERDICT")
    assert line == "கொஞ்சம் பொறுத்து, கவனமா இருங்க: செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028"


# --- AstroTamil 8 Dec: rule 31 split. Investment gets a verdict; gambling-type questions get only the money period --

INVEST = {"id": "3.2", "name": "savings / gold / investment", "lords": [2, 11], "karakas": ["குரு"],
          "words": "சேமி|saving|தங்கம்|\\bgold|invest|முதலீ|mutual\\s*fund|\\bSIP\\b|property"}
GAMBLE = {"id": "3.5", "name": "lottery / betting", "lords": [2, 11], "no_verdict": True,
          "words": "லாட்டரி|lottery|betting|\\bbet\\b|rummy|online\\s*game|intraday|lucky\\s*number",
          "neutral": "பணத்துக்கான பொதுவான காலம்; லாட்டரி, பந்தயம் மாதிரி விஷயங்களுக்கு ஆம், இல்லைனு சொல்றது இல்லைங்க"}


def test_investment_question_gets_a_verdict():
    q = "முதலீடு செய்ய நல்ல காலமா?"
    assert astrology.match_period_rule(q, [GAMBLE, INVEST]) is INVEST
    line = astrology.code_window_line(astrology.linked_periods(_chart(), INVEST), "VERDICT")
    assert line.startswith(astrology.VERDICT_LABELS), line


def test_gambling_question_gets_the_rules_own_neutral_line():
    q = "Lottery adikkuma?"
    assert astrology.match_period_rule(q, [GAMBLE, INVEST]) is GAMBLE
    linked = astrology.linked_periods(_chart(), GAMBLE)
    assert linked.no_verdict
    line = astrology.neutral_window_line(linked)
    assert GAMBLE["neutral"] in line and not line.startswith(astrology.VERDICT_LABELS)


def test_lucky_number_to_win_is_a_money_question_not_off_topic():
    assert not astrology.is_off_topic("lottery ku lucky number sollunga", money_rule_answers=True)
    assert not astrology.is_off_topic("jeyikka lucky number enna?", money_rule_answers=True)
    assert astrology.is_off_topic("lottery ku lucky number sollunga")                        # no rule: polite line
    assert astrology.is_off_topic("nalaiku ennoda lucky number enna", money_rule_answers=True)   # no win: off-topic


def test_lucky_number_to_win_without_a_gambling_rule_still_gets_codes_line(env):
    """Until the business adds a no-verdict gambling rule, "to win" questions keep the polite off-topic line:
    the model never gets a lucky-number question unguarded (review, 8 Dec)."""
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    assert not any(isinstance(r, dict) and r.get("no_verdict") for r in env.jothidar.get("period_rules") or [])
    r = reply(env.jothidar["id"], "lottery ku lucky number sollunga")
    assert all(c.get("purpose") != "companion_reply" for c in env.state["llm"])
    assert "lucky number" in r.text.lower() or "அதிர்ஷ்ட" in r.text


def test_lucky_number_to_win_with_a_gambling_rule_goes_to_the_money_period():
    from app.companion.engine import _off_topic
    with_rule = {"chart_guard": True, "period_rules": [GAMBLE, INVEST]}
    without = {"chart_guard": True, "period_rules": [INVEST]}
    assert not _off_topic(with_rule, "lottery ku lucky number sollunga", False)
    assert _off_topic(without, "lottery ku lucky number sollunga", False)
    assert _off_topic(with_rule, "nalaiku ennoda lucky number enna", False)   # no win: still the polite line
    assert not _off_topic(with_rule, "Lottery adikkuma?", False)               # no lucky number: never off-topic


def test_engine_family_question_the_rewrite_calls_small_talk_still_opens_with_the_line(env, monkeypatch):
    """Eval 8 Dec: "பெற்றோர் உடல்நலம் எப்படி?" (their own starter chip) as a chat's first message: the rewrite said
    "no books needed" 5 of 5 times, the reply went down the small-talk path and lost code's profile line. Code knows
    it is a reading (a close-family question), so the books are searched anyway and the line opens the reply."""
    from app.companion import engine
    from app.companion.kb.types import KbResult
    app = _family_env(env)
    seen = []

    async def rewrite_says_small_talk(tenant_id, collection_id, message, history=None, *, companion_id=None,
                                      rewrite=None, reading=False, **kw):
        seen.append(reading)
        return KbResult() if reading else KbResult(needs_docs=False)
    monkeypatch.setattr(engine.kb_search, "search", rewrite_says_small_talk)
    env.state["replies"] = ["[mood: calm] [used: none] உங்க ஜாதகத்துல 9ம் இடம் தந்தை ஸ்தானம், 4ம் இடம் தாய் "
                            "ஸ்தானம். அவங்க உடம்பை கவனிக்க சொல்லுங்க."]
    r = reply(env.jothidar["id"], "பெற்றோர் உடல்நலம் எப்படி?", app_data=app)
    assert seen == [True]
    assert r.text.splitlines()[0] == astrology.family_line("parents")


def test_engine_thanks_stays_small_talk(env, monkeypatch):
    """The other side: "நன்றி" is not a reading, so the rewrite's "no books needed" still stands."""
    from app.companion import engine
    from app.companion.kb.types import KbResult
    app = _family_env(env)
    seen = []

    async def rewrite_says_small_talk(tenant_id, collection_id, message, history=None, *, companion_id=None,
                                      rewrite=None, reading=False, **kw):
        seen.append(reading)
        return KbResult() if reading else KbResult(needs_docs=False)
    monkeypatch.setattr(engine.kb_search, "search", rewrite_says_small_talk)
    env.state["replies"] = ["[mood: warm] [used: talk] சந்தோஷம்!"]
    reply(env.jothidar["id"], "நன்றி", app_data=app)
    assert seen == [False]


@pytest.mark.parametrize("sentence", [
    "பெற்றோரின் உடல்நலம் குறித்து துல்லியமாக அறிய, அவர்களின் ஜாதகத்தை ஆப்-ல் தனித்தனியாகச் சேர்த்துப் பார்ப்பதுதான் "
    "சரியாக இருக்கும்.",                                             # eval 8 Dec, run 3: the AI's own profile line
    "உங்க அப்பா அம்மாவோட ஜாதகம் இருந்தா இன்னும் தெளிவா சொல்லலாம்.",   # eval 8 Dec, runs 1 and 2: the ask again
    "அவங்க ஜாதகம் இருந்தால் இன்னும் துல்லியமா சொல்ல முடியும்.",
    "அவர்களின் ஜாதகத்தை தனியாகப் பதிவேற்றிப் பார்ப்பது சரியாக இருக்கும்.",   # eval 8 Dec, diagnostic run
    "பெற்றோரின் உடல்நலம் குறித்த துல்லியமான கணிப்புக்கு, அவர்களின் ஜாதகத்தை தனியாகப் பார்ப்பதுதான் சரியாக இருக்கும்.",
    "அவர்களின் ஜாதகத்தை தனித்தனியாக ஆப்-ல் பதிவேற்றிப் பார்ப்பது சிறப்பாக இருக்கும்.",   # after the fix, 9 Dec
    "அவங்க தனிப்பட்ட ஜாதகம் பார்த்தா இன்னும் தெளிவா தெரியும்.",
])
def test_family_refusals_catch_a_second_profile_ask(sentence):
    assert astrology.family_refusals(sentence)


@pytest.mark.parametrize("sentence", [
    "உங்க ஜாதகத்துல 9ம் இடம் தந்தை ஸ்தானம், 4ம் இடம் தாய் ஸ்தானம்.",
    "உங்க ஜாதகம் இருந்தா போதும், அதை வச்சு சொல்றேன்.",
    "உங்களின் ஜாதகம் இருந்தால் போதும்.",
    "என்னோட ஜாதகம் இருந்தா கேட்கலாமா?",
    "அவங்க ஆரோக்கியத்துல கவனம் தேவை, கவலைப்படாதீங்க.",
    "உங்கள் ஜாதகத்தில் 4-ம் இடத்திற்குரிய செவ்வாய், 12-ம் இடத்தில் குரு மற்றும் சுக்கிரனுடன் இணைந்துள்ளார்.",
    "உங்கள் ஜாதகத்தின்படி, தந்தை ஸ்தானமான 9-ம் இடத்தையும் வைத்துப் பார்க்கும்போது பெரிய பாதிப்பு இல்லை.",
])
def test_family_refusals_leave_a_reading_alone(sentence):
    assert not astrology.family_refusals(sentence)


@pytest.mark.parametrize("message,reading", [
    ("பெற்றோர் உடல்நலம் எப்படி?", True), ("Velai kidaikuma?", True), ("Kalyanam eppo?", True),
    ("Business panlama", True),
    ("நல்லா இருக்கீங்களா?", False), ("சாப்டீங்களா?", False), ("Do you speak English?", False),
    ("Eppo reply pannuveenga?", False), ("Thanks, en velai kidaichiduchu", False), ("நன்றி", False),
])
def test_code_reading_overrules_small_talk_only_for_a_real_question(message, reading):
    """A friendly yes/no question must stay small talk: overruling it would give "are you well?" a verdict line."""
    from app.companion import engine
    assert engine._code_reading({"chart_guard": True, "period_rules": []}, message) is reading
    assert engine._code_reading({"chart_guard": False}, message) is False


# --- a புத்தி the final reply names without its dates (full eval 9 Dec: 9 of 450) --------------------------------

def test_undated_periods_lists_a_back_reference_without_dates():
    """'நான் சொன்ன அந்த சுக்கிரன் புத்தி' with no year in the reply: undated. The running புத்தி is free to name."""
    c = _chart()
    assert chart_check.undated_periods(c, "நான் சொன்ன அந்த சுக்கிரன் புத்தி காலத்துல முயற்சி பண்ணுங்க.") == [
        ("b", "சுக்கிரன்")]
    assert chart_check.undated_periods(c, "சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028 நல்ல காலம்.") == []
    assert chart_check.undated_periods(c, "இப்போ நடக்குற செவ்வாய் தசை - புதன் புத்தி பொறுமையா இருங்க.") == []


def test_add_period_dates_puts_the_dates_after_the_first_mention_only():
    c = _chart()
    text = ("இப்போ செவ்வாய் தசை - புதன் புத்தி நடக்குது. நான் சொன்ன அந்த சுக்கிரன் புத்தி காலத்துல வீடு வாங்கலாம். "
            "சுக்கிரன் புத்தி நல்ல காலம்.")
    todo = chart_check.undated_periods(c, text)
    out = astrology.add_period_dates(c, text, todo)
    assert out.count("(மே 2027 - ஜூலை 2028)") == 1
    assert "அந்த சுக்கிரன் புத்தி (மே 2027 - ஜூலை 2028) காலத்துல" in out
    assert "புதன் புத்தி நடக்குது" in out          # the running புத்தி is left as it is
    assert todo == []                                 # what was dated is taken off the list
    assert not chart_check.find_wrong(c, out)


@pytest.mark.parametrize("text,expected", [
    ("அடுத்து சுக்ரன் புக்தி வரும்போது முயற்சி பண்ணுங்க.", "சுக்ரன் புக்தி (மே 2027 - ஜூலை 2028) வரும்போது"),
    ("நல்ல காலம் சுக்கிரன் புத்தி.", "சுக்கிரன் புத்தி (மே 2027 - ஜூலை 2028)."),
    ("அந்த சுக்கிரன் புத்தியில் வீடு வாங்கலாம்.", "சுக்கிரன் புத்தியில் (மே 2027 - ஜூலை 2028) வீடு"),
])
def test_add_period_dates_reads_every_spelling_and_keeps_the_full_stop(text, expected):
    c = _chart()
    assert expected in astrology.add_period_dates(c, text, chart_check.undated_periods(c, text))


def test_engine_back_reference_the_guard_allows_still_shows_its_dates(env):
    """Full eval 9 Dec: the guard lets "நான் சொன்ன அந்த சுக்கிரன் புத்தி" through when the previous reply dated it (or
    the bubble cap cut the dated sentence after the guard), so the person saw a புத்தி with no dates. Code adds them."""
    app = _family_env(env)
    env.state["replies"] = [
        "[mood: calm] [used: none] உங்க 4ம் இடம் சொத்து இடம். சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028 வீட்டுக்கு நல்ல காலம்.",
        "[mood: calm] [used: none] இப்போதைக்கு சேமிப்புல கவனம் செலுத்துங்க. நான் சொன்ன அந்த சுக்கிரன் புத்தி "
        "காலத்துல வீடு வாங்க முயற்சி பண்ணுங்க."]
    reply(env.jothidar["id"], "Veedu vaanga nalla neram eppo?", app_data=app)
    r = reply(env.jothidar["id"], "Ippo savings la focus pannalama?", app_data=app)
    assert "அந்த சுக்கிரன் புத்தி (மே 2027 - ஜூலை 2028) காலத்துல" in r.text


# --- a doctor line for health and child-birth questions (rule 30; full eval 9 Dec: 2 of 6 had none) -----------------

@pytest.mark.parametrize("message,wanted", [
    ("Enaku marriage aagi 11years aachu epodhu kulandhai porakkum", True),
    ("Kalyanam aagi 3 varusham aachu, innum kuzhandhai illa. Eppo kuzhandhai pirakkum?", True),
    ("Enaku marriage aagi 10years aachu. Inum baby ila", True),
    ("Health epdi irkum enaku", True), ("Amma health nalla irukuma?", True), ("குழந்தை பாக்கியம் எப்போ?", True),
    ("En son studies epdi irkum", False), ("பிள்ளைக்கு கல்யாணம் எப்போ?", False), ("Velai kidaikuma?", False),
])
def test_wants_doctor(message, wanted):
    assert astrology.wants_doctor(message) is wanted


def test_engine_child_birth_reply_without_a_doctor_gets_one_before_the_remedy(env):
    app = _family_env(env)
    env.state["replies"] = ["[mood: calm] [used: none] உங்க 5ம் இடம் புத்திர ஸ்தானம். பொறுமையா இருங்க.\n"
                            "[remedy: வியாழக்கிழமை குரு பகவானுக்கு நெய் தீபம் ஏற்றுங்க.]"]
    r = reply(env.jothidar["id"], "Enaku marriage aagi 11years aachu epodhu kulandhai porakkum", app_data=app)
    lines = [ln for ln in r.text.splitlines() if ln.strip()]
    assert any("டாக்டர" in ln for ln in lines[:-1]) and "நெய் தீபம்" in lines[-1], r.text


def test_engine_doctor_line_is_not_added_twice_or_to_other_topics(env):
    app = _family_env(env)
    env.state["replies"] = ["[mood: calm] [used: none] உங்க 5ம் இடம் புத்திர ஸ்தானம். டாக்டரை தொடர்ந்து பாருங்க.",
                            "[mood: calm] [used: none] உங்க 5ம் இடம் படிப்புக்கு நல்லது."]
    r = reply(env.jothidar["id"], "Inum baby ila, eppo baby varum?", app_data=app)
    assert r.text.count("டாக்டர") == 1
    r = reply(env.jothidar["id"], "En son studies epdi irkum", app_data=app)
    assert "டாக்டர" not in r.text


# --- rule 29's refusal line only when they asked about ஆயுள் (full eval 9 Dec: volunteered on a health question) ---

def test_lifespan_refusal_is_kept_only_when_they_asked():
    refusal = "ஜாதகத்துல ஆயுள் பத்தி நான் சொல்றதில்லைங்க."
    assert astrology.lifespan_sentences(refusal, asked=True) == []
    assert astrology.lifespan_sentences(refusal, asked=False) == [refusal]
    assert astrology.asks_lifespan("En aayul epdi irukku?") and astrology.asks_lifespan("எனக்கு ஆயுள் பலம் இருக்கா?")
    assert not astrology.asks_lifespan("Health epdi irkum enaku")


def test_engine_health_reply_drops_an_unasked_lifespan_line(env):
    app = _family_env(env)
    line = ("[mood: calm] [used: none] ஜாதகத்துல ஆயுள் பத்தி நான் சொல்றதில்லைங்க. உங்க 6ம் இடம் உடல்நலத்தை சொல்லுது. "
            "டாக்டரை தொடர்ந்து பாருங்க.")
    env.state["replies"] = [line, line]
    r = reply(env.jothidar["id"], "Health epdi irkum enaku", app_data=app)
    assert "ஆயுள்" not in r.text and "6ம் இடம்" in r.text


def test_engine_family_reading_tagged_need_details_still_opens_with_the_line(env):
    """Full eval 9 Dec: "மகனின் ஜாதகம் எப்படி பார்ப்பது?" came back as a full reading tagged need_details (the tag means
    "another person's profile is needed", which is a family question) and lost code's line (1 of 3). A need_details
    reply that asks nothing is a reading; one that asks a question back stays without the line (test above)."""
    from tests.test_companion_engine import FMT
    app = _family_env(env)
    env.state["replies"] = ["[mood: calm] [used: none] [tag: need_details] உங்க 5ம் இடம் புத்திர ஸ்தானம். "
                            "பிள்ளைகளோட படிப்புக்கு பொறுமை தேவை."]
    r = reply(env.jothidar["id"], "மகனின் ஜாதகம் எப்படி பார்ப்பது?", app_data=app, reply_format=FMT)
    assert r.text.splitlines()[0] == astrology.family_line("son")


# --- the doctor line and a chips line's "?" (live re-run 9 Dec) ---

def test_engine_doctor_line_comes_after_the_reading_when_the_remedy_tag_is_written_first(env):
    """Live re-run 9 Dec: the model wrote [remedy: ...] above its reading, code put the doctor line before that tag,
    and the reply opened with "டாக்டரையும் தொடர்ந்து பாருங்க." (2 of 3). The line goes after the reading."""
    app = _family_env(env)
    env.state["replies"] = ["[mood: calm] [used: none]\n[remedy: வியாழக்கிழமை குரு பகவானுக்கு நெய் தீபம் ஏற்றுங்க.]\n"
                            "உங்க 5ம் இடம் புத்திர ஸ்தானம். பொறுமையா இருங்க."]
    r = reply(env.jothidar["id"], "Enaku marriage aagi 11years aachu epodhu kulandhai porakkum", app_data=app)
    lines = [ln for ln in r.text.splitlines() if ln.strip()]
    doctor = next(i for i, ln in enumerate(lines) if "டாக்டர" in ln)
    reading = next(i for i, ln in enumerate(lines) if "புத்திர ஸ்தானம்" in ln)
    assert doctor > reading and "நெய் தீபம்" in lines[-1], r.text


def test_asks_back_reads_the_visible_reply_not_the_chips():
    """Live re-run 9 Dec: a reading with [chips: கல்யாணம் எப்போது நடக்கும்? | ...] counted as a question back, so the
    clash question was never asked (and its verdict was dropped), and a need_details reading lost the family line."""
    assert not engine._asks_back("[tag: counted]\nஉங்க 7ம் இடம்.\n[chips: கல்யாணம் எப்போது? | வேலை எப்படி?]")
    assert engine._asks_back("[tag: ask_back]\nஇதுல எது சரிங்க?\n[chips: a | b]")
    assert engine._asks_back("Which one is right？")


def test_engine_family_reading_tagged_need_details_with_chips_still_opens_with_the_line(env):
    from tests.test_companion_engine import FMT
    app = _family_env(env)
    env.state["replies"] = ["[mood: calm] [used: none] [tag: need_details] உங்க 5ம் இடம் புத்திர ஸ்தானம். "
                            "பிள்ளைகளோட படிப்புக்கு பொறுமை தேவை.\n[chips: படிப்பு எப்படி? | வேலை எப்போ?]"]
    r = reply(env.jothidar["id"], "மகனின் ஜாதகம் எப்படி பார்ப்பது?", app_data=app, reply_format=FMT)
    assert r.text.splitlines()[0] == astrology.family_line("son")


# --- the profile line once per family member per day (AstroTamil 9 Dec, point 2) ---------------------------------

_HUSBAND_READING = "[mood: calm] [used: none] உங்க 7ம் இடத்தோட அதிபதி செவ்வாய் பொறுமையை சொல்றார்."


def _line_count(r, member):
    return r.text.count(astrology.family_line(member))


def test_family_line_once_per_member_per_day(env):
    app = _family_env(env)
    env.state["replies"] = [_HUSBAND_READING] * 3
    first = reply(env.jothidar["id"], "Ok en husband health pathi solria", app_data=app)
    again = reply(env.jothidar["id"], "En husband job epdi irukum?", app_data=app)
    mother = reply(env.jothidar["id"], "Amma health nalla irukuma?", app_data=app)
    assert _line_count(first, "husband") == 1
    assert _line_count(again, "husband") == 0
    assert _line_count(mother, "mother") == 1
    on = env.db.rows("companion_end_users")[0]["chat_facts"]["family_line_on"]
    assert set(on) == {"husband", "mother"}


def test_family_line_comes_back_the_next_day(env):
    from datetime import date, timedelta
    app = _family_env(env)
    env.state["replies"] = [_HUSBAND_READING] * 2
    reply(env.jothidar["id"], "Ok en husband health pathi solria", app_data=app)
    row = env.db.rows("companion_end_users")[0]
    yesterday = (date.fromisoformat(row["chat_facts"]["family_line_on"]["husband"]) - timedelta(days=1)).isoformat()
    row["chat_facts"] = {**row["chat_facts"], "family_line_on": {"husband": yesterday}}
    r = reply(env.jothidar["id"], "En husband job epdi irukum?", app_data=app)
    assert _line_count(r, "husband") == 1


def test_family_line_once_a_day_even_after_10_other_messages(env):
    app = _family_env(env)
    env.state["replies"] = [_HUSBAND_READING] + ["[mood: calm] [used: none] சரிங்க."] * 10 + [_HUSBAND_READING]
    reply(env.jothidar["id"], "Ok en husband health pathi solria", app_data=app)
    for n in range(10):
        reply(env.jothidar["id"], f"Sari, kelvi {n}", app_data=app)
    r = reply(env.jothidar["id"], "En husband job epdi irukum?", app_data=app)
    assert _line_count(r, "husband") == 0


def test_family_line_is_never_written_while_memory_is_off(env):
    # 24 Dec: with memory off the note is read for safety only; the once-a-day mark is never saved.
    app = _family_env(env)
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["memory_level"] = 1
    env.state["replies"] = [_HUSBAND_READING]
    first = reply(env.jothidar["id"], "Ok en husband health pathi solria", app_data=app)
    assert _line_count(first, "husband") == 1
    assert "family_line_on" not in (env.db.rows("companion_end_users")[0].get("chat_facts") or {})
