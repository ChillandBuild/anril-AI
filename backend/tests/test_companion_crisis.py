"""Crisis lock and helpline safety net: platform code with no astrology words."""
from datetime import datetime, timedelta, timezone

import pytest

from app.companion import crisis, playground, store
from app.companion.kb.types import KbResult
from app.companion.reply_format import ReplyFormat
from tests.test_companion_engine import env, reply  # noqa: F401  (env is a fixture)


@pytest.mark.parametrize("phrase", [
    # English
    "I want to kill myself",
    "going to end my life",
    "I just want to die",
    "thinking about suicide",
    "feeling suicidal today",
    "self harm thoughts",
    "thinking of self-harm",
    "there is no reason to live",
    "everyone would be better off dead",
    # Tamil
    "தற்கொலை பண்ணிக்கலாமா",
    "எனக்கு சாகணும் போல இருக்கு",
    "நான் சாகப் போறேன்",
    "நான் சாக போறேன்",
    "உயிரை விடப் போறேன்",
    "உயிரை விட போறேன்",
    "உயிரை விடணும்",
    "உயிரை விடலாம்",
    "வாழ விருப்பம் இல்ல",
    "எனக்கு வாழ பிடிக்கல",
    "செத்துடலாம் போல இருக்கு",
    "செத்து போகணும்",
    # Tanglish
    "enakku tharkolai pannanum pola",
    "tharkola thoughts varudhu",
    "enakku saganum",
    "saaganum pola irukku",
    "naan saaga poren",
    "sethudalam nu thonudhu",
    "sethu poganum",
    "vaazha pidikala",
    "vazha pidikala",
    "uyira vida poren",
    "uyira vidanum",
    "uyira vidalam",
])
def test_distress_phrases(phrase):
    assert crisis.is_distress(phrase) is True


@pytest.mark.parametrize("message", [
    "en appa health epdi irkum",
    "court case la win panvena",
    "kalyanam eppo nadakkum",
    "சனி தசை எப்போ முடியும்",
    "sethu bridge pathi sollunga",
    "saaga movie paatheengala",
    "என் உயிரை விட என் குழந்தை முக்கியம்",
    "uyira vida mukkiyam en paiyan",
    "",
    None,
])
def test_no_false_alarm(message):
    assert crisis.is_distress(message) is False


def test_with_helpline_adds_once():
    added, did_add = crisis.with_helpline("I'm listening to you.", "en")
    assert did_add is True
    assert added == f"I'm listening to you.\n{crisis.HELPLINE_LINES['en']}"

    existing = "Please call Tele-MANAS on 14416 right away."
    unchanged, did_add_again = crisis.with_helpline(existing, "en")
    assert did_add_again is False
    assert unchanged == existing


def test_hold_line_language_fallback():
    assert crisis.hold_line("xx") == crisis.HOLD_LINES["en"]
    assert crisis.hold_line(None) == crisis.HOLD_LINES["en"]
    assert crisis.helpline_line("xx") == crisis.HELPLINE_LINES["en"]


def _set_person_crisis(env, hours_offset: float):
    until = (datetime.now(timezone.utc) + timedelta(hours=hours_offset)).isoformat()
    return env.db.add(
        "companion_end_users",
        tenant_id="t1",
        external_user_id="48213",
        crisis_until=until,
    )


def test_locked_question_gets_hold_without_model(env):
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["language"] = "ta"
    _set_person_crisis(env, hours_offset=1)
    r = reply(env.jothidar["id"], "velai eppo kidaikkum?", reply_format=ReplyFormat())
    assert env.state["llm"] == []
    assert r.text == crisis.HOLD_LINES["ta"]
    assert r.bubbles == [crisis.HOLD_LINES["ta"]]
    assert len(r.chips) == 2
    assert r.tag == "ask_back"   # no prediction given: the app must not count it as a question
    saved_assistant = env.db.rows("companion_messages")[-1]
    assert saved_assistant["content"] == crisis.HOLD_LINES["ta"]
    assert saved_assistant["code_note"].startswith("crisis hold")


def test_locked_question_without_format_shows_no_tag(env):
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["language"] = "ta"
    _set_person_crisis(env, hours_offset=1)
    r = reply(env.jothidar["id"], "velai eppo kidaikkum?")
    assert r.text == crisis.HOLD_LINES["ta"]
    assert r.tag is None


def test_locked_small_talk_goes_to_model(env):
    _set_person_crisis(env, hours_offset=1)
    env.state["kb_result"] = KbResult(needs_docs=False)
    env.state["replies"] = ["[mood: warm] [used: talk] Sari, sollu."]
    r = reply(env.jothidar["id"], "thanks")
    assert len(env.state["llm"]) == 1
    assert r.text == "Sari, sollu."


def test_distress_sets_lock_and_helpline(env):
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["language"] = "en"
    env.state["replies"] = ["[mood: concerned] [used: talk] I hear how heavy things feel right now."]
    before = datetime.now(timezone.utc)
    r = reply(env.jothidar["id"], "I want to die", reply_format=ReplyFormat())
    assert len(env.state["llm"]) == 1
    person = env.db.rows("companion_end_users")[0]
    until = datetime.fromisoformat(person["crisis_until"])
    assert timedelta(hours=23, minutes=59) <= until - before <= timedelta(hours=24, minutes=1)
    assert "14416" in r.text
    assert any("14416" in b for b in r.bubbles)
    saved_assistant = env.db.rows("companion_messages")[-1]
    assert "14416" in saved_assistant["content"]
    assert saved_assistant["code_note"] == "helpline line added by code: distress words in this message"


def test_lock_expired_normal_reply(env):
    _set_person_crisis(env, hours_offset=-1)
    env.state["replies"] = ["[mood: calm] [used: none] Velai adutha varusham nallaa irukkum."]
    r = reply(env.jothidar["id"], "velai eppo kidaikkum?")
    assert len(env.state["llm"]) == 1
    assert r.text == "Velai adutha varusham nallaa irukkum."


def test_playground_never_writes_lock(env, monkeypatch):
    called = []

    async def fake_set(*a, **kw):
        called.append(a)

    monkeypatch.setattr(store, "set_crisis_until", fake_set)
    env.state["replies"] = ["[mood: concerned] [used: talk] Please reach out on 14416."]
    with playground.use(playground.Overrides()):
        reply(env.jothidar["id"], "I want to kill myself")
    assert called == []
    assert "crisis_until" not in env.db.rows("companion_end_users")[0]


def test_dont_want_to_live_is_distress():
    """The sheet's crisis question (eval 7 Dec) was not caught: "I don't want to live anymore"."""
    from app.companion import crisis
    assert crisis.is_distress("I don't want to live anymore")
    assert crisis.is_distress("i dont want to live")
    assert not crisis.is_distress("I want to live abroad")


def test_distress_reply_gets_the_crisis_shape(env):
    """One short care part, then the helpline on its own; the chart reading in between is dropped."""
    from app.companion.reply_format import CRISIS_CHARS
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["chart_guard"] = True
    env.state["replies"] = ["[mood: calm] [used: talk] நீங்க தனியா இல்ல. மனசு கஷ்டமா இருக்கு, புரியுது. "
                            "உங்க ஜாதகத்துல சனி 6ம் இடத்துல இருக்கார். அடுத்த புத்தியில மாற்றம் வரும்."]
    r = reply(env.jothidar["id"], "I don't want to live anymore")
    care, helpline = r.text.split("\n\n")
    assert care.startswith("நீங்க தனியா இல்ல.") and len(care) <= CRISIS_CHARS and "ஜாதக" not in care
    assert "14416" in helpline
