"""name_once: the person's name opens at most the first reply of their day (AstroTamil item 5, 30 Nov 2026).

Live 30 Nov: "மஞ்சுரி, ..." opened 5 of Manjari's first 8 answers; the app sends her name as "Manjari"."""
from datetime import date
from zoneinfo import ZoneInfo

import pytest

from app.companion.name_once import answered_today, drop_name, same_name, skeleton

IST = ZoneInfo("Asia/Kolkata")


@pytest.mark.parametrize("written, name", [
    ("மஞ்சுரி", "Manjari"), ("Manjari", "Manjari"), ("manjari", "MANJARI"), ("விவேக் டி", "Vivek T"),
    ("கார்த்திக்", "Karthik"), ("பிரேம்", "Prem"),
])
def test_a_name_in_tamil_letters_matches_its_english_spelling(written, name):
    assert same_name(written, name), (skeleton(written), skeleton(name))


@pytest.mark.parametrize("written, name", [("சரிங்க", "Manjari"), ("Ok", "Ok"), ("வணக்கம்", "Vivek T"),
                                           ("Karthik", "Manjari")])
def test_other_words_do_not_match(written, name):
    assert not same_name(written, name)


@pytest.mark.parametrize("reply, expected", [
    ("மஞ்சுரி, உயர் கல்விக்கு 9-ம் இடத்தைப் பார்க்கணும்.", "உயர் கல்விக்கு 9-ம் இடத்தைப் பார்க்கணும்."),
    ("வணக்கம் மஞ்சுரி, உங்க ஜாதகத்துல...", "உங்க ஜாதகத்துல..."),
    ("Manjari, unga 4th house la Sani.", "Unga 4th house la Sani."),
    # after the window line, the reason's opening name goes too
    ("வாய்ப்பு அதிகம்: ராகு தசை - புதன் புத்தி\nமஞ்சுரி, உங்க 10-ம் இடம்.", "வாய்ப்பு அதிகம்: ராகு தசை - புதன் புத்தி\nஉங்க 10-ம் இடம்."),
])
def test_an_opening_name_is_dropped(reply, expected):
    assert drop_name(reply, ["Manjari"]) == expected


@pytest.mark.parametrize("reply", [
    "சரிங்க, வேற ஏதாவது சந்தேகம் இருந்தா கேளுங்க.",          # an opening word that is not her name
    "உங்க மகனோட படிப்பு பத்தி, அவரோட ஜாதகம் தான் முக்கியம்.",
    "Ungal jaathagathil Manjari, Guru 8il irukkar.",           # not at a line start
])
def test_other_openings_stay(reply):
    assert drop_name(reply, ["Manjari"]) == reply


def test_no_names_or_only_a_name_leaves_the_reply_as_it_is():
    assert drop_name("மஞ்சுரி, உங்க 4-ம் இடம்.", []) == "மஞ்சுரி, உங்க 4-ம் இடம்."
    assert drop_name("மஞ்சுரி!", ["Manjari"]) == "மஞ்சுரி!"


def test_answered_today_uses_the_persons_local_day():
    # 30 Nov 20:00 UTC is 1 Dec 01:30 in India: not "today" for a 30 Nov IST person, but is on 1 Dec
    late = [{"role": "assistant", "created_at": "2026-11-30T20:00:00+00:00"}]
    assert not answered_today(late, IST, date(2026, 11, 30)) and answered_today(late, IST, date(2026, 12, 1))
    assert answered_today([{"role": "assistant", "created_at": "2026-11-30T09:43:16Z"}], IST, date(2026, 11, 30))
    assert not answered_today([{"role": "user", "created_at": "2026-11-30T09:43:16Z"}], IST, date(2026, 11, 30))
    assert not answered_today([], IST, date(2026, 11, 30))


# --- in the engine -----------------------------------------------------------------------------------------

import itertools  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

from tests.test_companion_engine import env, reply  # noqa: E402,F401  (env is a fixture)


@pytest.fixture
def real_clock(env, monkeypatch):  # noqa: F811
    """The fake DB stamps 2026-01-01T00:00:<counter>; "today" needs real times, still in order."""
    start, tick = datetime.now(timezone.utc), itertools.count(1)
    monkeypatch.setattr(env.db, "_stamp", lambda: (start + timedelta(milliseconds=next(tick))).isoformat())


def test_the_name_opens_the_days_first_reply_only(env, real_clock):  # noqa: F811
    env.state["replies"] = ["[mood: calm] [used: none] மஞ்சுரி, உங்க 9-ம் இடம் பாக்கிய ஸ்தானம்.",
                            "[mood: calm] [used: none] மஞ்சுரி, 4-ம் இடம் சுக ஸ்தானம்.",
                            "[mood: calm] [used: none] Manjari, unga 10th house."]
    first = reply(env.jothidar["id"], "Nan ME padikalama again", profile_name="Manjari")
    second = reply(env.jothidar["id"], "Sari next new house vangalama", profile_name="Manjari")
    third = reply(env.jothidar["id"], "Business panlama", profile_name="Manjari")
    assert first.text.startswith("மஞ்சுரி, ")
    assert second.text == "4-ம் இடம் சுக ஸ்தானம்." and third.text == "Unga 10th house."
    assert env.db.rows("companion_messages")[-1]["content"] == "Unga 10th house."


def test_another_person_keeps_their_own_first_opening(env, real_clock):  # noqa: F811
    env.state["replies"] = ["[mood: calm] [used: none] மஞ்சுரி, உங்க 9-ம் இடம்."] * 2
    reply(env.jothidar["id"], "ME padikalama", profile_name="Manjari")
    other = reply(env.jothidar["id"], "ME padikalama", user="99999", profile_name="Manjari")
    assert other.text.startswith("மஞ்சுரி, ")   # a different person's first reply today


@pytest.mark.parametrize("reply, expected", [
    ("வணக்கம் மஞ்சுரி. உடல்நலம் பத்தி கேட்கிறீங்க.", "உடல்நலம் பத்தி கேட்கிறீங்க."),   # replay 30 Nov: a full stop
    ("வணக்கம் மஞ்சுளா, உங்க ஜாதகத்துல...", "உங்க ஜாதகத்துல..."),                   # the model bent her name
    ("வணக்கம் மஞ்சு, உங்கள் படிப்பு.", "உங்கள் படிப்பு."),
])
def test_bent_or_shortened_names_and_a_full_stop_are_dropped_too(reply, expected):
    assert drop_name(reply, ["Manjari"]) == expected


@pytest.mark.parametrize("opening", ["சரிங்க.", "சரி, ", "Guru 7th.", "இப்போ தெளிவான அறிகுறி இல்ல."])
def test_common_openings_are_not_her_name(opening):
    assert drop_name(opening + " மேலும்.", ["Manjari"]) == opening + " மேலும்."


# --- review findings (30 Nov) ---------------------------------------------------------------------------------

@pytest.mark.parametrize("opening, name", [("சரி", "Saravanan"), ("சரி", "Sri"), ("ராசி", "Raj"), ("Guru", "Gururaj"),
                                           ("Sani", "Sanjay"), ("குரு", "Guru Prasad")])
def test_common_words_are_never_taken_for_a_short_or_prefix_name(opening, name):
    assert drop_name(f"{opening}, உங்க 4-ம் இடம்.", [name]) == f"{opening}, உங்க 4-ம் இடம்."


def test_two_lines_opening_with_the_name_leave_no_marker_and_keep_the_line_break():
    assert drop_name("Hi Manjari,\nManjari, unga 4th house.", ["Manjari"]) == "\nUnga 4th house."
    assert drop_name("Manjari,\n\nunga 4th house.", ["Manjari"]) == "\n\nunga 4th house."
    assert "\x00" not in drop_name("Manjari, a.\nManjari, b.\nManjari, c.", ["Manjari"])


def test_a_name_after_the_format_tags_is_dropped_and_the_tags_stay():
    assert drop_name("[tag: counted] [button: none] Manjari, unga 4th house.", ["Manjari"]) == (
        "[tag: counted] [button: none] Unga 4th house.")


# --- the greeting opens only the day's first reply too (rule 8; pre-push eval 8 Dec: "வணக்கம்." in 10 of 12 later
# replies of a 5-question chat, the model copying its own first reply) ----------------------------------------

@pytest.mark.parametrize("reply, expected", [
    ("வணக்கம். தொழில் தொடங்குவது பற்றி கேட்டுருக்கீங்க.", "தொழில் தொடங்குவது பற்றி கேட்டுருக்கீங்க."),
    ("வணக்கம், வேற ஏதாவது தெரிஞ்சுக்கணுமா?", "வேற ஏதாவது தெரிஞ்சுக்கணுமா?"),
    ("வணக்கம்ங்க! சொல்லுங்க.", "சொல்லுங்க."),
    ("[window: நல்ல வாய்ப்பு இருக்கு: சனி புத்தி]\nவணக்கம். சோலோ ட்ரிப் பத்தி.", "[window: நல்ல வாய்ப்பு இருக்கு: சனி புத்தி]\nசோலோ ட்ரிப் பத்தி."),
    ("Hello! your 10th house is strong.", "Your 10th house is strong."),
])
def test_an_opening_greeting_is_dropped(reply, expected):
    from app.companion.name_once import drop_greeting
    assert drop_greeting(reply) == expected


@pytest.mark.parametrize("reply", ["வணக்கம்!", "உங்க 4-ம் இடம். வணக்கம் சொல்லுங்க.", "Hilarious chart."])
def test_a_greeting_alone_or_mid_sentence_stays(reply):
    from app.companion.name_once import drop_greeting
    assert drop_greeting(reply) == reply


def test_the_greeting_opens_the_days_first_reply_only_unless_they_greet(env, real_clock):  # noqa: F811
    env.state["replies"] = ["[mood: calm] [used: none] வணக்கம். உங்க 9-ம் இடம் பாக்கிய ஸ்தானம்.",
                            "[mood: calm] [used: none] வணக்கம். 4-ம் இடம் சுக ஸ்தானம்.",
                            "[mood: calm] [used: none] வணக்கம்! சொல்லுங்க, என்ன தெரிஞ்சுக்கணும்?"]
    first = reply(env.jothidar["id"], "Nan ME padikalama again")
    second = reply(env.jothidar["id"], "Sari next new house vangalama")
    third = reply(env.jothidar["id"], "Vanakkam")   # they greet: greeting back is fine
    assert first.text.startswith("வணக்கம்.") and second.text == "4-ம் இடம் சுக ஸ்தானம்."
    assert third.text.startswith("வணக்கம்!")
