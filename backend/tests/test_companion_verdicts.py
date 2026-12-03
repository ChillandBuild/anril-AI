"""A repeat question gets the same verdict and dates (AstroTamil's answer rules, 3 Dec 2026; migration 366).

Users said the verdict changed when they asked again. The first [window: ...] line per person, topic, kind of
question and running dasa-bhukti is saved; a repeat shows it to the model and code puts it back word for word."""
import asyncio
import json

from app.companion import store, verdicts
from app.companion.reply_format import window_of, with_window
from tests.test_companion_chart_guard import APP_DATA, _guard
from tests.test_companion_engine import env, reply  # noqa: F401  (env is a fixture)

# true for the test chart (Rahu dasa - Rahu bhukti to Mar 2029), so the chart guard lets both through
FIRST = "இப்போ தெளிவான அறிகுறி இல்ல; next: ராகு தசை - குரு புத்தி, மார்ச் 2029"
OTHER = "வாய்ப்பு அதிகம்: ராகு தசை - ராகு புத்தி, ஜூன் 2026 - மார்ச் 2029"
CARD = {"name": "Jothidar", "rules": [], "chart_guard": True}


def _answer(window: str, body: str = "Guru is in Simmam, your 8th house. Patience.") -> str:
    return f"[mood: calm] [used: none] {body}\n[window: {window}]"


# --- the key: topic, kind, period ----------------------------------------------------------------------

def test_the_key_is_topic_kind_and_running_dasa_bhukti():
    assert verdicts.period_of(APP_DATA) == "ராகு-ராகு"
    assert verdicts.key_of(CARD, "Enaku marriage epo nadakum", APP_DATA) == ("marriage", "when", "ராகு-ராகு")
    assert verdicts.key_of(CARD, "Kalyanam nadakkuma?", APP_DATA) == ("marriage", "verdict", "ராகு-ராகு")
    assert verdicts.key_of(CARD, "En husband velai eppo kidaikum", APP_DATA) == ("job+marriage", "when", "ராகு-ராகு")


def test_no_key_without_a_topic_a_window_a_chart_or_the_chart_guard():
    assert verdicts.key_of(CARD, "Dasa eppo maarum?", APP_DATA) is None           # no life topic
    assert verdicts.key_of(CARD, "Thanks", APP_DATA) is None                      # no window wanted
    assert verdicts.key_of(CARD, "Kalyanam eppo?", None) is None                  # no chart sent
    assert verdicts.key_of(CARD, "Kalyanam eppo?", "just some text") is None      # not a chart
    assert verdicts.key_of({**CARD, "chart_guard": False}, "Kalyanam eppo?", APP_DATA) is None


def test_the_saved_line_replaces_the_models_window():
    raw = _answer(OTHER)
    assert window_of(raw) == OTHER and window_of("[window: none] x") is None and window_of("x") is None
    kept = with_window(raw, FIRST)
    assert window_of(kept) == FIRST and OTHER not in kept and "Patience." in kept
    assert window_of(with_window("[mood: calm] No window here.", FIRST)) == FIRST     # added when missing
    slot = verdicts.Slot("t", "c", "p", "marriage", "when", "ராகு-ராகு", earlier=None)
    assert verdicts.keep(raw, slot) == raw and verdicts.keep(raw, None) == raw    # first time: unchanged


# --- in a real reply ----------------------------------------------------------------------------------

def test_a_repeat_on_another_day_gets_the_first_verdict_word_for_word(env):  # noqa: F811
    _guard(env)
    env.state["replies"] = [_answer(FIRST), _answer(OTHER, "Your chart period has not changed. Try a matrimony site.")]
    first = reply(env.jothidar["id"], "Enaku marriage epo nadakum", app_data=APP_DATA)
    assert first.text.startswith(FIRST)
    saved = env.db.rows("companion_verdicts")
    assert [(r["topic"], r["kind"], r["period"], r["line"]) for r in saved] == [("marriage", "when", "ராகு-ராகு", FIRST)]

    again = reply(env.jothidar["id"], "Kalyanam eppo nadakkum?", app_data=APP_DATA)   # reworded
    assert again.text.startswith(FIRST) and OTHER not in again.text
    assert "Try a matrimony site." in again.text
    system = env.state["llm"][-1]["messages"][0]["content"]
    assert "[EARLIER ANSWER]" in system and FIRST in system
    assert len(env.db.rows("companion_verdicts")) == 1                                 # the first line stays


def test_a_new_bhukti_allows_a_new_verdict(env):  # noqa: F811
    _guard(env)
    moved = json.loads(APP_DATA)
    now = moved["dasa"]["now"]
    now["bhukti"] = "Jupiter"
    env.state["replies"] = [_answer(FIRST), _answer("நல்ல வாய்ப்பு இருக்கு: 2027")]
    reply(env.jothidar["id"], "Enaku marriage epo nadakum", app_data=APP_DATA)
    later = reply(env.jothidar["id"], "Enaku marriage epo nadakum", app_data=json.dumps(moved))
    assert later.text.startswith("நல்ல வாய்ப்பு இருக்கு: 2027")
    assert "[EARLIER ANSWER]" not in env.state["llm"][-1]["messages"][0]["content"]
    assert len(env.db.rows("companion_verdicts")) == 2


def test_a_different_topic_is_not_a_repeat(env):  # noqa: F811
    _guard(env)
    env.state["replies"] = [_answer(FIRST), _answer(OTHER)]
    reply(env.jothidar["id"], "Enaku marriage epo nadakum", app_data=APP_DATA)
    job = reply(env.jothidar["id"], "Enaku job epo kidaikum", app_data=APP_DATA)
    assert job.text.startswith(OTHER)


def test_an_owner_delete_cutoff_also_hides_older_verdicts(env):  # noqa: F811
    # migration 263: nothing the character said before chat_read_after is read again, saved verdicts included
    _guard(env)
    env.state["replies"] = [_answer(FIRST), _answer(OTHER)]
    reply(env.jothidar["id"], "Enaku marriage epo nadakum", app_data=APP_DATA)
    person = env.db.rows("companion_end_users")[0]
    person["chat_read_after"] = "2999-01-01T00:00:00+00:00"
    again = reply(env.jothidar["id"], "Kalyanam eppo nadakkum?", app_data=APP_DATA)
    assert again.text.startswith(OTHER)
    assert "[EARLIER ANSWER]" not in env.state["llm"][-1]["messages"][0]["content"]


def test_the_format_asks_for_a_shorter_first_bubble_when_a_window_leads_it():
    # the window line (~80 characters) is put at the top of bubble 1: a fuller bubble there would pass 260 and spill
    from app.companion.reply_format import ReplyFormat, format_block
    assert "first bubble" in format_block(ReplyFormat(), window="VERDICT")
    assert "first bubble" not in format_block(ReplyFormat())


def test_forgetting_the_person_deletes_their_verdicts(env):  # noqa: F811
    # every delete path (owner, public forget, Playground start over) goes through store.forget_end_user
    _guard(env)
    env.state["replies"] = [_answer(FIRST)]
    reply(env.jothidar["id"], "Enaku marriage epo nadakum", app_data=APP_DATA)
    person = env.db.rows("companion_verdicts")[0]["end_user_id"]
    asyncio.run(store.forget_end_user(env.jothidar["tenant_id"], person))
    assert env.db.rows("companion_verdicts") == []
