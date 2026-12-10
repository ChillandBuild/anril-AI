"""Violence or abuse at home: code's one safety line, no reading, no AI call (AstroTamil 10 Dec, point 1).
Platform code with no astrology words, next to the crisis helpline."""
import json

import pytest

from app.companion import crisis
from app.companion.reply_format import ReplyFormat
from tests.test_companion_engine import env, reply  # noqa: F401  (env is a fixture)


@pytest.mark.parametrize("message", [
    "En husband adikiraar",                 # the client's examples
    "வீட்டுல அடிக்கிறாங்க",
    "En kanavar ennai daily adikkiraaru, enna pannradhu?",
    "என் கணவர் என்னை அடிக்கிறார்",
    "My husband beats me every night",
    "Is this domestic violence?",
    "Maamiyar adikuraanga",
    "En wife ennai adikiraa",
])
def test_abuse_at_home(message):
    assert crisis.is_abuse(message), message


@pytest.mark.parametrize("message", [
    "En paiyan cricket la six adikiraan",   # hits a six
    "Adikadi sandai varudhu, kalyanam nilaikuma?",
    "அடிக்கடி தலைவலி வருது",
    "En husband business epdi irukkum?",
    "Ennai adichaanga chinna vayasula",     # past, as a child: not "at home now"
    "Velai eppo kidaikkum?",
    "",
    None,
])
def test_not_abuse(message):
    assert not crisis.is_abuse(message), message


def test_abuse_lines_by_who_and_where():
    """AstroTamil 10 Dec reply: 181 only for a woman or when we don't know; 112 for everyone in India; outside India
    the local emergency number and no Indian numbers."""
    for lang in ("ta", "ta-en", "en"):
        woman, unknown = crisis.abuse_line(lang, woman=True, india=True), crisis.abuse_line(lang, woman=None, india=True)
        man, abroad = crisis.abuse_line(lang, woman=False, india=True), crisis.abuse_line(lang, woman=True, india=False)
        assert "181" in woman and "112" in woman and woman == unknown
        assert "181" not in man and "112" in man
        assert "181" not in abroad and "112" not in abroad
    assert "உங்க நாட்டு அவசர உதவி எண்ணுக்கு அழையுங்க" in crisis.abuse_line("ta", woman=None, india=False)
    assert crisis.abuse_line("xx", woman=None, india=True) == crisis.abuse_line("en", woman=None, india=True)


@pytest.mark.parametrize("message, gender, woman", [
    ("En husband adikiraar", None, True),        # the message wins
    ("En wife ennai adikiraa", "Female", False),  # a Female profile can be someone else's chart
    ("வீட்டுல அடிக்கிறாங்க", "Female", True),
    ("வீட்டுல அடிக்கிறாங்க", "Male", False),
    ("வீட்டுல அடிக்கிறாங்க", None, None),
])
def test_who_is_asking(message, gender, woman):
    assert crisis.asker_is_woman(message, gender) is woman


@pytest.mark.parametrize("message, gender, zone, numbers, absent", [
    ("En husband adikiraar", None, "Asia/Kolkata", ("181", "112"), ()),          # the board's 5 examples
    ("En wife ennai adikiraa", None, "Asia/Calcutta", ("112",), ("181",)),
    ("வீட்டுல அடிக்கிறாங்க", "Female", "Asia/Kolkata", ("181", "112"), ()),
    ("வீட்டுல அடிக்கிறாங்க", None, None, ("181", "112"), ()),                    # no zone: the business's (IST)
    ("En husband adikiraar", None, "Asia/Dubai", ("உங்க நாட்டு அவசர உதவி எண்ணுக்கு",), ("181", "112")),
])
def test_engine_abuse_sends_the_line_only(env, message, gender, zone, numbers, absent):  # noqa: F811
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["language"] = "ta"
    env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213", timezone=zone)
    app_data = json.dumps({"gender": gender}) if gender else None
    r = reply(env.jothidar["id"], message, app_data=app_data, reply_format=ReplyFormat())
    assert env.state["llm"] == [], "no AI call: code's line only"
    assert r.bubbles == [r.text] and r.text.startswith("இதை கேக்கவே கஷ்டமா இருக்கு")
    assert all(n in r.text for n in numbers) and not any(n in r.text for n in absent), r.text
    assert r.tag == "ask_back"   # no reading given: the app must not count it as a question
    saved = env.db.rows("companion_messages")[-1]
    assert saved["content"] == r.text and saved["code_note"].startswith("abuse at home")


def test_engine_distress_wins_over_abuse(env):  # noqa: F811
    env.state["replies"] = ["[mood: calm] [used: none] Naan inga irukken."]
    r = reply(env.jothidar["id"], "En husband adikiraar, naan saaganum")
    assert "14416" in r.text
