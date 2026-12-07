"""Linked periods: code works out which தசை-புத்தி answers a timing question from the business's rule book
(companions.period_rules), so the model only explains it. Eval 7 Dec 2026: with Rule Book 2.1 in hand the model
still named சுக்கிரன் புத்தி for business profit on a ரிஷப lagna (lords of 2, 10, 11 = புதன், சனி, குரு)."""
from datetime import date

from app.companion.chart_check import Chart, Period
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
    """End to end on the live path: the prompt carries LINKED PERIODS, and a window naming an unlinked
    புத்தி is sent back once for a redo with the reason."""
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
    good = ("[mood: calm] [used: none] உங்க 2ம் அதிபதி புதன்.\n"
            "[window: செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2025 - டிசம்பர் 2026: லாபத்துக்கு வாய்ப்பு அதிகம்]")
    env.state["replies"] = [bad, good]
    r = reply(env.jothidar["id"], "business-la eppo laabam varum?", app_data=app)
    first_prompt = env.state["llm"][0]["messages"][-1]["content"]
    assert "[LINKED PERIODS" in first_prompt and "புதன் புத்தி" in first_prompt
    assert len(env.state["llm"]) == 2 and "linked period" in env.state["llm"][1]["messages"][-1]["content"]
    assert r.text.startswith("செவ்வாய் தசை - புதன் புத்தி")


def test_gold_rule_with_no_verdict_says_so_in_the_block():
    rule = {"id": "3.2", "name": "savings / gold", "words": "gold|தங்கம்", "lords": [2, 11], "karakas": ["குரு"],
            "no_verdict": True}
    linked = astrology.linked_periods(_chart(), rule)
    assert linked.no_verdict is True
    assert "no yes or no" in astrology.linked_block(linked)
