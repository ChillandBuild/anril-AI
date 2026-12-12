"""AstroTamil 12 Dec, item 1: a question about another rasi is counted from that rasi, and dasa names in a general
answer (order, years) are left alone.

The person (test_chart_check.CHART): Magaram lagnam, Simmam rasi, running ராகு தசை. Today Sani is in Meenam
(8 from Simmam, 9 from Kadagam), Guru in Simmam.
"""
import json

import pytest

from app.companion import engine
from app.companion.chart_check import (_counted_from, add_running_bhukti, find_wrong, general_dasa_question, parse_app_data,
                                       undated_periods)
from tests.test_chart_check import CHART

ASKED = "கடக ராசிக்கு சனி எங்கே?"
ORDER = "விம்சோத்தரி தசை வரிசை என்ன? எத்தனை வருஷம்?"
YEARS = "கேது தசை 7 வருஷம், ராகு தசை 18 வருஷம். குரு தசை 16 வருஷம். சனி தசை 19 வருஷம்."


@pytest.fixture(scope="module")
def chart():
    return parse_app_data(json.dumps(CHART))


@pytest.mark.parametrize("reply", [
    "கடக ராசிக்கு சனி இப்போ 9ம் இடத்துல இருக்கார்.",
    "கன்னிக்கு 7ம் இடத்துல சனி இருக்கறதால அது கண்டச் சனி.",
    "கடக ராசிக்கு சனி 9ம் இடத்துல இருக்கார். குரு 2ம் இடத்துல இருக்கார்.",                 # carried
    "கடக ராசிக்கு சனி 9ம் இடத்துல இருக்கார்.\n\nதனுசு ராசிக்கு 4ம் இடத்துல சனி இருக்கார்.",     # the next rasi takes over
    "கடக ராசிக்கு சனி 9ம் இடத்துல இருக்கார். உங்க ராசிக்கு சனி 8ம் இடத்துல இருக்கார்.",          # back to the person
    "கடக ராசிக்கு சனி 9ம் இடத்துல, சிம்ம ராசிக்கு சனி 8ம் இடத்துல இருக்கார்.",                  # two in one sentence
    "For Kadagam rasi, Sani is in the 9th house now.",
    "Kadaga rasi ku Sani ippo 9th house la irukkar.",
    "Sani Kadaga raasikku 9th house la irukkar.",
    "கடக ராசிக்கு 7ம் அதிபதி சனி.",                                                # 7 from Kadagam = Magaram
    "சிம்ம ராசிக்கு சனி 8ம் இடத்துல இருக்கார்.",                                        # their own rasi, named
])
def test_true_claims_about_the_rasi_named_pass(chart, reply):
    assert find_wrong(chart, reply) == []


@pytest.mark.parametrize("reply,expect", [
    ("கடக ராசிக்கு சனி இப்போ 8ம் இடத்துல இருக்கார்.", "house 9 from கடகம்"),     # 8 is right only from Simmam
    ("For Kadagam rasi, Sani is in the 8th house now.", "house 9 from கடகம்"),
    ("கடக ராசிக்கு சனி 9ம் இடத்துல இருக்கார். குரு 1ம் இடத்துல இருக்கார்.", "house 2 from கடகம்"),
    ("கடக ராசிக்கு சனி 9ம் இடத்துல இருக்கார். உங்க ராசிக்கு சனி 9ம் இடத்துல இருக்கார்.", "சனி in house 9"),
    ("கடக ராசிக்கு 7ம் அதிபதி குரு.", "the lord of house 7 is சனி"),
    ("2027-ம் வருடம் கடக ராசிக்கு சனி பகவான் கும்ப ராசியில், 8-ம் இடத்துல சஞ்சரிக்கார்.", "சனி in கும்பம்"),
])
def test_false_claims_about_the_rasi_named_are_caught(chart, reply, expect):
    assert any(expect in w for w in find_wrong(chart, reply)), find_wrong(chart, reply)


@pytest.mark.parametrize("text,counted", [
    ("கடக ராசிக்கு சனி 9ம் இடம்", ["கடகம்"]), ("சிம்ம ராசிக்கு 8ம் இடம்", [None]), ("மகர லக்னத்துக்கு 3ம் இடம்", [None]),
    ("மகர ராசிக்கு 3ம் இடம்", ["மகரம்"]), ("கடக ராசிக்காரங்களுக்கு 9ம் இடம்", ["கடகம்"]), ("கடக ராசி", ["கடகம்"]),
    ("சனி மேஷ ராசிக்கு மாறுவார்", []), ("சனி மேஷத்துக்கு போறார்", []), ("கடக ராசிக்கு அதிபதி சந்திரன்", []),
    ("சனி மீன ராசியில இருக்கார்", []), ("உங்க ராசி சிம்மம்", [None]), ("சனி 9ம் இடத்துல", []),
])
def test_counted_from(chart, text, counted):
    assert _counted_from(chart, text) == counted


@pytest.mark.parametrize("passing", [
    "உங்க 7ம் இடமான கடக ராசிக்கு நல்ல பலம் இருக்கு.",     # a house of the person's chart, named by its rasi
    "கடகத்துக்கு குரு பார்வை இருக்கு.", "Guru aspects Kadaga rasi ku.",   # an aspect
    "கடகத்துக்கு நல்ல பலம் இருக்கு.",                       # no house is counted
    "கன்னி ராசி பொண்ணு அமைய வாய்ப்பு இருக்கு.",             # someone else's rasi, in passing
])
def test_a_rasi_named_in_passing_does_not_move_the_count(chart, passing):
    """The person's birth Sani is in their 6th house (Mithunam from Magaram lagnam): still right afterwards."""
    assert find_wrong(chart, f"{passing} சனி 6ம் இடத்துல இருக்கார்.") == []


def test_a_move_the_app_lists_passes_only_with_its_date():
    """Once the app sends 2027's moves, "Jun 2027 Mesham, 10th from Kadagam" is right; a move it never sent is not."""
    data = json.loads(json.dumps(CHART))
    reply = "2027 ஜூன்ல இருந்து கடக ராசிக்கு சனி மேஷம் 10ம் இடத்துல இருப்பார்."
    assert find_wrong(parse_app_data(data), reply)
    data["gocharam"]["month_readings"]["readings"].append(
        {"planet": "Saturn", "moves_this_year": ["Meenam -> Mesham, Jun 2027"]})
    assert find_wrong(parse_app_data(data), reply) == []
    assert find_wrong(parse_app_data(data), "கடக ராசிக்கு சனி இப்போ 10ம் இடத்துல இருக்கார்.")


def _with_2027(rasi: str):
    """The moves AstroTamil's app sends (live app_data, 11 Dec 2026), for a person of this rasi."""
    data = json.loads(json.dumps(CHART))
    data["overview"]["rasi"] = rasi
    data["gocharam"]["month_readings"]["readings"] = [
        {"planet": "Jupiter", "moves_this_year": ["Kadagam -> Simmam, Nov 2026", "Simmam -> Kadagam, Jan 2027",
                                                  "Kadagam -> Simmam, Jun 2027", "Simmam -> Kanni, Nov 2027"]},
        {"planet": "Saturn", "moves_this_year": ["Meenam -> Mesham, Jun 2027", "Mesham -> Meenam, Oct 2027"]}]
    return parse_app_data(data)


@pytest.mark.parametrize("rasi", ["Simmam", "Kadagam"])      # another rasi, and the person's own
@pytest.mark.parametrize("question", ["Kadagam Sani 2027?", "2027-ல கடக ராசிக்கு சனி எங்கே?"])
def test_the_clients_example_kadagam_sani_2027(rasi, question):
    c = _with_2027(rasi)
    for right in ("கடக ராசிக்கு சனி ஜூன் 2027 வரை 9ம் இடத்துலயும், பிறகு 10ம் இடத்துலயும் இருப்பார்.",
                  "கடக ராசிக்கு 2027 ஜூன்ல இருந்து சனி மேஷம் 10ம் இடத்துல இருப்பார்.",
                  "கடக ராசிக்கு சனி 10ம் இடத்துல இருப்பார்.",              # the year is only in the question
                  "2027-ல கடக ராசிக்கு குரு 3ம் இடத்துல இருப்பார்."):
        assert find_wrong(c, right, question=question) == [], right
    for wrong in ("2027-ல கடக ராசிக்கு சனி 8ம் இடத்துல இருப்பார்.",        # live, 12 Dec
                  "கடக ராசிக்கு சனி இப்போ 10ம் இடத்துல இருக்கார்.",        # now: still Meenam, 9
                  "2027-ல கடக ராசிக்கு சனி கும்ப ராசியில் இருப்பார்."):
        assert find_wrong(c, wrong, question=question), wrong


def test_a_word_that_only_starts_like_a_month_is_no_date():
    c = _with_2027("Simmam")
    assert find_wrong(c, "Kadaga rasi ku Sani 10th house la irukkar, marriage decide pannunga.")


def test_the_rasi_asked_counts_when_the_reply_names_none(chart):
    assert find_wrong(chart, "சனி இப்போ 9ம் இடத்துல இருக்கார்.", question=ASKED) == []
    assert find_wrong(chart, "சனி இப்போ 8ம் இடத்துல இருக்கார்.", question=ASKED)
    assert find_wrong(chart, "சனி இப்போ 9ம் இடத்துல இருக்கார்.", question="kadaga raasi ku sani enga?") == []


def test_a_bare_sign_in_the_question_allows_either_count(chart):
    """ "Kadagam Sani 2027?" does not say ராசி, so the sign may be the rasi asked about or a place."""
    for n, wrong in ((9, False), (8, False), (5, True)):
        assert bool(find_wrong(chart, f"சனி இப்போ {n}ம் இடத்துல இருக்கார்.", question="Kadagam Sani 2027?")) is wrong


@pytest.mark.parametrize("question", ["எனக்கு சனி எங்கே?", "en kadaga rasi ku sani enga?", "Sani enga irukkar?", None])
def test_a_question_about_the_person_still_counts_from_their_chart(chart, question):
    assert find_wrong(chart, "சனி இப்போ 9ம் இடத்துல இருக்கார்.", question=question)


def test_the_birth_chart_after_another_rasi_is_the_persons(chart):
    assert find_wrong(chart, "கடக ராசிக்கு சனி 9ம் இடத்துல இருக்கார். ஜாதகத்துல குரு 8ம் இடத்துல இருக்கார்.") == []


# ---------------------------------------------------------------- general dasa answers

@pytest.mark.parametrize("question,general", [
    (ORDER, True), ("dasa order enna?", True), ("Rahu dasa evlo varusham?", True),
    ("How many years is Guru dasa?", True), ("ராகு தசைன்னா என்ன?", True),
    ("9 கிரகங்களுக்கும் ஆட்சி வீடுகள் எவை? விம்சோத்தரி தசை வரிசை என்ன?", True),
    ("என் தசை வரிசை என்ன?", False), ("இப்போ நடக்குற தசை எத்தனை வருஷம்?", False),
    ("குரு தசை எப்போ வரும்?", False), ("Rahu dasa nalla irukuma?", False), ("கல்யாணம் எப்போ?", False), (None, False),
])
def test_general_dasa_question(question, general):
    assert general_dasa_question(question) is general


def test_general_answer_keeps_every_dasa_name(chart):
    assert find_wrong(chart, YEARS, question=ORDER) == []
    assert undated_periods(chart, YEARS, question=ORDER) == []
    assert add_running_bhukti(chart, YEARS, question=ORDER) == YEARS


@pytest.mark.parametrize("reply", ["குரு தசை காலத்துல உங்களுக்கு நல்ல வேலை கிடைக்கும்.",   # about the person
                                   "குரு தசை 2030-ல ஆரம்பிக்கும்."])                # has a date: 2044 is the real one
def test_general_question_does_not_excuse_a_personal_or_dated_claim(chart, reply):
    assert find_wrong(chart, reply, question=ORDER)


def test_other_questions_keep_todays_dasa_checks(chart):
    assert find_wrong(chart, YEARS, question="எனக்கு எப்போ வேலை கிடைக்கும்?")
    assert "ராகு புத்தி" in add_running_bhukti(chart, "இப்போ ராகு தசை நடக்குது.", question="எனக்கு வேலை?")


# ---------------------------------------------------------------- the engine hands the question to every step

def test_engine_steps_use_the_question(chart):
    app = json.dumps(CHART)
    comp = {"chart_guard": True}
    assert engine._finish_wording(YEARS, app, ORDER) == YEARS
    assert engine._date_periods(YEARS, {}, comp, app, ORDER) == (YEARS, {})
    raw = "சனி இப்போ 9ம் இடத்துல இருக்கார். குரு 5ம் இடத்துல இருக்கார்."
    assert engine._drop_wrong(chart, raw, question=ASKED).strip() == "சனி இப்போ 9ம் இடத்துல இருக்கார்."


@pytest.mark.parametrize("question,general", [     # "tell me" is not "about me"
    ("Tell me the dasa order", True), ("Can you explain to me the dasa order?", True),
    ("I want to know the Vimshottari dasa order", True), ("Please give me the dasa order", True),
    ("enakku dasa varisai sollunga", True), ("எனக்கு தசை வரிசை சொல்லுங்க", True),
    ("எனக்கு விம்சோத்தரி தசை வரிசை தெரியணும்", True),
    ("Tell me my dasa order", False), ("enakku en dasa varisai sollunga", False),
    ("எனக்கு என் தசை வரிசை சொல்லுங்க", False), ("enakku dasa varisai enna?", False),
    ("Tell me when my dasa changes", False), ("I want to know how long is my Rahu dasa", False),
])
def test_asking_to_be_told_is_not_asking_about_oneself(chart, question, general):
    assert general_dasa_question(question) is general
    assert (find_wrong(chart, YEARS, question=question) == []) is general


@pytest.mark.parametrize("question", ["Tell me where Sani is for Kadaga rasi", "எனக்கு கடக ராசிக்கு சனி எங்கேன்னு சொல்லுங்க"])
def test_tell_me_about_another_rasi(chart, question):
    assert find_wrong(chart, "சனி இப்போ 9ம் இடத்துல இருக்கார்.", question=question) == []
    assert find_wrong(chart, "சனி இப்போ 8ம் இடத்துல இருக்கார்.", question=question)
