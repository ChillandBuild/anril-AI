"""Every reply with a reply_format shows exactly 2 chips (Prem, 30 Nov 2026; chip_pair.py).

One test per row of the old "0 or 2" table (each used to end with 0 chips except the first two), then the
ladder's own rules. The fake embedding is a bag of words: texts sharing words are alike, others are not.
"""
import asyncio

import pytest

from app.companion import chip_pair, chip_repeats, engine, memory_embed, store
from app.companion.kb.types import KbResult
from app.companion.reply_format import ReplyFormat
from tests.test_companion_engine import FMT, SHAPED, _strict, env  # noqa: F401

TAMIL_JOB = "வேலை எப்போ கிடைக்கும்?"
REAL_SCHEDULE_SEED = chip_pair._schedule_seed


@pytest.fixture(autouse=True)
def _no_starter_sets(monkeypatch):
    """A starter set is a model call: tests that want one call chip_pair._seed themselves."""
    asked_for = []
    monkeypatch.setattr(chip_pair, "_schedule_seed", lambda tenant_id, companion, language: asked_for.append(language))
    chip_pair._seeding.clear()
    chip_repeats._CACHE.clear()   # vectors are cached per process: one test's must not leak into the next
    chip_repeats._PENDING.clear()
    return asked_for


def ask(env, message, **kw):  # noqa: F811
    """One reply, then the background chip save, in one event loop."""
    async def go():
        r = await engine.reply(env.jothidar["id"], "t1", "48213", message, **kw)
        await asyncio.gather(*list(chip_pair._tasks))
        return r
    return asyncio.run(go())


def model(tag: str, chips: str, body: str = "Guru 7th house la irukku.") -> str:
    return f"[mood: calm] [used: 1] [tag: {tag}] [button: none]\n{body}\n[chips: {chips}]"


# ---- one per row of the old table: every one ends with exactly 2 ------------------------------------------

def test_row_normal_answer(env):  # noqa: F811
    env.state["replies"] = [SHAPED]
    assert ask(env, "Guru 7th house?", reply_format=FMT).chips == ["Eppo kalyanam?", "Velai eppadi?"]


def test_row_button_reply(env):  # noqa: F811
    env.state["replies"] = ["[mood: calm] [used: none] [tag: porutham] [button: porutham]\nRendu jathagam venum.\n"
                            "[chips: Velai eppadi? | Veedu eppo vaangalam?]"]
    r = ask(env, "Porutham paarunga", reply_format=FMT)
    assert (r.tag, r.chips) == ("porutham", ["Velai eppadi?", "Veedu eppo vaangalam?"])


@pytest.mark.parametrize("tag", ["greeting", "ask_back", "need_details", "off_topic"])
def test_row_not_counted_replies_keep_the_models_chips(env, tag):  # noqa: F811
    env.state["replies"] = [model(tag, "Velai eppo? | Kalyanam eppo nadakkum?")]
    r = ask(env, "Vanakkam", reply_format=FMT)
    assert (r.tag, r.chips) == (tag, ["Velai eppo?", "Kalyanam eppo nadakkum?"])


def test_row_greeting_with_no_ideas_gets_the_floor_in_the_characters_language(env):  # noqa: F811
    env.state["kb_result"] = KbResult(needs_docs=False)
    env.state["replies"] = ["[mood: warm] [used: talk] Vanakkam! [chips: none]"]
    r = ask(env, "hi", reply_format=FMT)
    assert r.tag == "greeting" and len(r.chips) == 2 and set(r.chips) <= set(chip_pair.FLOOR["ta-en"])


def test_row_strict_handoff_keeps_the_models_chips(env):  # noqa: F811
    _strict(env, env.jothidar)
    env.state["replies"] = ["[mood: calm] [used: none] [tag: counted] En karuthu idhu.\n"
                            "[chips: Dasa eppadi irukku? | Veedu eppo vaangalam?]"]
    r = ask(env, "Innum sollunga", reply_format=FMT)
    assert (r.tag, r.chips) == ("astrologer", ["Dasa eppadi irukku?", "Veedu eppo vaangalam?"])


def test_row_failed_call_on_the_very_first_message_gets_2_chips_in_his_script(env, _no_starter_sets):  # noqa: F811
    """Karthik's first message, and the AI call fails: no ideas, no past chips, no starter set yet."""
    env.state["replies"] = [RuntimeError("gemini 503")]
    r = ask(env, TAMIL_JOB, reply_format=FMT)
    assert r.tag == "failed" and r.message_id is None and env.db.rows("companion_messages") == []
    assert len(r.chips) == 2 and set(r.chips) <= set(chip_pair.FLOOR["ta"])
    assert _no_starter_sets == ["ta"]            # the Tamil starter set is asked for, for next time


def test_row_failed_call_uses_the_starter_set_when_there_is_one(env):  # noqa: F811
    for text in ("வீடு வாங்கலாமா?", "கல்யாணம் எப்போ நடக்கும்?", "Kalyanam eppo?"):
        env.db.add("companion_chips", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=None,
                   text=text, language="ta" if "?" in text and not text.startswith("K") else "ta-en", source="seed")
    env.state["replies"] = [RuntimeError("gemini 503")]
    r = ask(env, TAMIL_JOB, reply_format=FMT)
    assert sorted(r.chips) == sorted(["வீடு வாங்கலாமா?", "கல்யாணம் எப்போ நடக்கும்?"])


def test_row_failed_call_later_never_brings_back_a_shown_chip(env):  # noqa: F811
    """AstroTamil 8 Dec: a chip already shown never comes back (it used to: step 2 reused the untapped one)."""
    env.state["replies"] = [model("counted", "Veedu eppo vaangalam? | Dasa eppadi?"), RuntimeError("gemini 503")]
    assert ask(env, "Kalyanam eppo?", reply_format=FMT).chips == ["Veedu eppo vaangalam?", "Dasa eppadi?"]
    r = ask(env, "Dasa eppadi?", reply_format=FMT)      # he tapped chip 2; the call fails
    assert r.tag == "failed" and len(r.chips) == 2
    assert not {"Veedu eppo vaangalam?", "Dasa eppadi?"} & set(r.chips)
    assert set(r.chips) <= set(chip_pair.FLOOR["ta-en"])


def test_row_distressed_customer_still_gets_2(env):  # noqa: F811
    env.state["replies"] = ["[mood: concerned] [used: none] [tag: counted]\nKavalai vendaam.\n[chips: none]"]
    r = ask(env, "Romba bayama irukku", reply_format=FMT)
    assert len(r.chips) == 2
    prompt = env.state["llm"][0]["messages"][0]["content"]
    assert "[chips: none] when" not in prompt and "make them gentle" in prompt


def test_row_no_questions_left_still_gets_2(env):  # noqa: F811
    env.state["replies"] = [SHAPED]
    r = ask(env, "Guru 7th house?", reply_format=ReplyFormat(questions_left=0))
    assert r.chips == ["Eppo kalyanam?", "Velai eppadi?"]


def test_row_model_wrote_one_idea(env):  # noqa: F811
    env.state["replies"] = [model("counted", "Velai eppo maarum")]
    r = ask(env, "Guru 7th house?", reply_format=FMT)
    assert r.chips[0] == "Velai eppo maarum" and len(r.chips) == 2


def test_row_dedup_leaves_fewer_than_two(env):  # noqa: F811
    env.state["replies"] = [model("counted", "eppo vaangalam sontha veedu | sontha veedu eppo vaangalam")]
    r = ask(env, "Sontha veedu eppo vaangalam", reply_format=FMT)
    assert len(r.chips) == 2 and not any("veedu" in c for c in r.chips)


# ---- a chip already shown never comes back (AstroTamil 8 Dec 2026) ---------------------------------------

MARRY = "கல்யாணம் எப்போ நடக்கும்?"


def _shown(env, *texts, language="ta"):  # noqa: F811
    person = asyncio.run(store.find_or_create_end_user("t1", "48213"))
    for text in texts:
        env.db.add("companion_chips", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=person["id"],
                   text=text, language=language, source="shown")


def _seeds(env, *texts, language="ta"):  # noqa: F811
    for text in texts:
        env.db.add("companion_chips", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=None,
                   text=text, language=language, source="seed")


def test_shown_chip_never_offered_again(env):  # noqa: F811
    _shown(env, MARRY)
    env.state["replies"] = [model("counted", f"{MARRY} | வீடு வாங்கலாமா? | உடல் நலம் எப்படி? | வெளிநாடு போக முடியுமா?")]
    r = ask(env, TAMIL_JOB, reply_format=FMT)
    assert len(r.chips) == 2 and MARRY not in r.chips
    assert set(r.chips) <= {"வீடு வாங்கலாமா?", "உடல் நலம் எப்படி?", "வெளிநாடு போக முடியுமா?"}


def test_shown_check_ignores_case_and_edge_spaces(env):  # noqa: F811
    _shown(env, "Kalyanam Eppo Nadakkum?", language="ta-en")
    env.state["replies"] = [model("counted", "  kalyanam eppo nadakkum?  | Dasa eppo maarum | Veedu vaangalama")]
    r = ask(env, "Velai eppo kidaikkum", reply_format=FMT)
    assert len(r.chips) == 2 and not any("nadakkum" in c.lower() for c in r.chips)


def test_past_chips_no_longer_fill_the_pair(env):  # noqa: F811
    _shown(env, "உடல் நலம் எப்படி?", "வெளிநாடு போக முடியுமா?", "பணம் எப்போ வரும்?")
    _seeds(env, "வீடு வாங்கலாமா?", MARRY)
    env.state["replies"] = ["[mood: warm] [used: talk] Vanakkam! [chips: none]"]
    r = ask(env, TAMIL_JOB, reply_format=FMT)
    assert sorted(r.chips) == sorted(["வீடு வாங்கலாமா?", MARRY])


def test_starter_lines_already_shown_are_dropped_too(env):  # noqa: F811
    _shown(env, MARRY)
    _seeds(env, "வீடு வாங்கலாமா?", MARRY, "பணம் எப்போ வரும்?")
    env.state["replies"] = [RuntimeError("gemini 503")]
    r = ask(env, TAMIL_JOB, reply_format=FMT)
    assert sorted(r.chips) == sorted(["வீடு வாங்கலாமா?", "பணம் எப்போ வரும்?"])


def test_no_chip_when_every_candidate_was_seen(env):  # noqa: F811
    """AstroTamil 8 Dec answer 1: with a starter set, no FLOOR line; everything used up -> no chip, never a repeat."""
    _shown(env, MARRY, "வீடு வாங்கலாமா?", "உடல் நலம் எப்படி?")
    _seeds(env, "வீடு வாங்கலாமா?", MARRY)
    env.state["replies"] = [model("counted", f"{MARRY} | உடல் நலம் எப்படி?")]
    r = ask(env, TAMIL_JOB, reply_format=FMT)
    assert r.chips == []


def test_one_chip_when_one_starter_is_left(env):  # noqa: F811
    _shown(env, MARRY, "உடல் நலம் எப்படி?")
    _seeds(env, "வீடு வாங்கலாமா?", MARRY)
    env.state["replies"] = [model("counted", f"{MARRY} | உடல் நலம் எப்படி?")]
    assert ask(env, TAMIL_JOB, reply_format=FMT).chips == ["வீடு வாங்கலாமா?"]


def test_starters_skip_a_topic_asked_in_this_chat_and_a_chip_shown(env, monkeypatch):  # noqa: F811
    """Their 30 fill the pair: "கல்யாணம் எப்போ?" (marriage: asked) and "வீடு வாங்கும் நேரமா?" (shown) are skipped."""
    monkeypatch.setattr(engine, "_asked_since", lambda: "2000-01-01T00:00:00+00:00")   # the fake DB stamps Jan 2026
    _shown(env, "வீடு வாங்கும் நேரமா?")
    _seeds(env, "கல்யாணம் எப்போ?", "வீடு வாங்கும் நேரமா?", "வெளிநாடு யோகம் இருக்கா?", "கடன் சீக்கிரம் அடையுமா?")
    env.state["replies"] = [model("counted", "தசை எப்படி இருக்கு? | குரு பெயர்ச்சி பலன் என்ன?"), model("counted", "none")]
    assert len(ask(env, "எனக்கு கல்யாணம் எப்போ நடக்கும்?", reply_format=FMT).chips) == 2   # the AI's own ideas
    r = ask(env, "சரி வேலை பத்தி சொல்லுங்க", reply_format=FMT)
    assert sorted(r.chips) == sorted(["வெளிநாடு யோகம் இருக்கா?", "கடன் சீக்கிரம் அடையுமா?"])


def test_a_floor_line_is_never_shown_twice(env):  # noqa: F811
    """A character with no starter set yet fills from FLOOR, but each FLOOR line once per person: then none."""
    env.state["kb_result"] = KbResult(needs_docs=False)
    env.state["replies"] = ["[mood: warm] [used: talk] Vanakkam! [chips: none]"] * 3
    first, second, third = (ask(env, m, reply_format=FMT).chips for m in ("hi", "hello", "hey"))
    assert len(first) == 2 and len(second) == 2 and not set(first) & set(second)
    assert set(first + second) == set(chip_pair.FLOOR["ta-en"]) and third == []


# ---- the ladder's rules ------------------------------------------------------------------------------------

def test_chip_2_is_the_most_different_subject_not_the_second_idea(env):  # noqa: F811
    env.state["replies"] = [model("counted", "Dasa eppo maarum | Dasa bhukti eppo maarum | Kalyanam eppo nadakkum")]
    r = ask(env, "Velai eppo kidaikkum", reply_format=FMT)
    assert r.chips == ["Dasa eppo maarum", "Kalyanam eppo nadakkum"]


def test_chip_2_also_keeps_away_from_older_questions(env, monkeypatch):  # noqa: F811
    """Both later ideas are another topic than the question; the one near an older question loses."""
    monkeypatch.setattr(engine, "_asked_since", lambda: "2025-12-31T00:00:00")
    env.state["replies"] = [model("counted", "Kalyanam eppo"),
                            model("counted", "Kalyanam eppo nadakkum | Udambu parthu sollunga | Veedu vaangalama")]
    ask(env, "Udambu health epdi irkum", reply_format=FMT)
    r = ask(env, "Velinaadu settle aaga mudiyuma", reply_format=FMT)
    assert r.chips == ["Kalyanam eppo nadakkum", "Veedu vaangalama"]


def test_with_embeddings_down_the_first_two_fresh_ideas_show(env, monkeypatch):  # noqa: F811
    async def down(texts, kind, tenant_id, model=None, retries=True):
        return [None] * len(texts)
    monkeypatch.setattr(memory_embed, "embed", down)
    env.state["replies"] = [model("counted", "Dasa eppo maarum | Dasa bhukti eppo varum | Kalyanam eppo")]
    assert ask(env, "Velai eppo kidaikkum", reply_format=FMT).chips == ["Dasa eppo maarum",
                                                                         "Dasa bhukti eppo varum"]


def test_the_apps_reply_language_wins_over_the_messages_script(env):  # noqa: F811
    env.state["replies"] = [RuntimeError("gemini 503")]
    r = ask(env, TAMIL_JOB, reply_format=FMT, reply_language="en")
    assert set(r.chips) <= set(chip_pair.FLOOR["en"])


def test_shown_chips_are_kept_for_the_person_floor_lines_too(env):  # noqa: F811
    env.state["replies"] = ["[mood: warm] [used: talk] Vanakkam! [chips: none]", SHAPED]
    floor = ask(env, "hi", reply_format=FMT).chips
    assert set(floor) <= set(chip_pair.FLOOR["ta-en"])
    ask(env, "Guru 7th house?", reply_format=FMT)
    rows = env.db.rows("companion_chips")
    assert [(r["text"], r["source"], r["language"]) for r in rows] == [
        *((f, "shown", "ta-en") for f in floor), ("Eppo kalyanam?", "shown", "ta-en"), ("Velai eppadi?", "shown", "ta-en")]
    assert rows[0]["end_user_id"] == env.db.rows("companion_end_users")[0]["id"]


def test_another_customers_chips_are_never_used(env):  # noqa: F811
    other = asyncio.run(store.find_or_create_end_user("t1", "99999"))
    env.db.add("companion_chips", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=other["id"],
               text="Priya-oda kalyanam eppo?", language="ta-en", source="shown")
    env.state["replies"] = [RuntimeError("gemini 503")]
    assert "Priya-oda kalyanam eppo?" not in ask(env, "Velai eppo kidaikkum", reply_format=FMT).chips


def test_forget_me_deletes_the_shown_chips(env):  # noqa: F811
    env.state["replies"] = [SHAPED]
    ask(env, "Guru 7th house?", reply_format=FMT)
    person = env.db.rows("companion_end_users")[0]
    asyncio.run(store.forget_end_user("t1", person["id"]))
    assert env.db.rows("companion_chips") == []


def test_without_reply_format_there_are_still_no_chips(env):  # noqa: F811
    assert ask(env, "En velai eppo kidaikkum?").chips is None


# ---- pure parts ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("message, language", [
    (TAMIL_JOB, "ta"), ("velai eppo kidaikkum", "ta-en"), ("When will I marry?", "en"), ("hi", "ta-en")])
def test_chip_language_follows_the_message(message, language):
    assert chip_pair.chip_language({"language": "ta-en"}, message) == language


def test_up_to_two_trims_and_pads_only_when_the_ladder_failed():
    assert chip_pair.up_to_two(["A?", "B?", "C?"], "en", []) == ["A?", "B?"]
    assert chip_pair.up_to_two(["A?", "A?"], "en", []) == ["A?"]
    assert chip_pair.up_to_two([], "en", []) == []                        # everything used up: none, never a repeat
    assert chip_pair.up_to_two(None, "en", ["What can you help me with?"]) == ["What else can I ask?",
                                                                             "How does this work?"]   # ladder failed
    assert chip_pair.up_to_two(None, "xx", []) == chip_pair.FLOOR["en"][:2]


def test_parse_seed_keeps_clean_questions_in_the_right_script():
    raw = "1. Kalyanam eppo?\n- Velai kidaikuma?\nkalyanam eppo?\n\nவேலை எப்போ?\n" + "x" * 90
    assert chip_pair.parse_seed(raw, "ta-en") == ["Kalyanam eppo?", "Velai kidaikuma?"]
    assert chip_pair.parse_seed(raw, "ta") == ["வேலை எப்போ?"]


def test_a_starter_set_is_written_from_the_characters_settings(env):  # noqa: F811
    env.state["replies"] = ["\n".join(f"Kelvi {n} eppo?" for n in range(12))]
    companion = env.db.rows("companions")[0]
    asyncio.run(chip_pair._seed("t1", companion, "ta-en"))
    rows = env.db.rows("companion_chips")
    assert len(rows) == 12 and {(r["source"], r["language"], r["end_user_id"]) for r in rows} == {
        ("seed", "ta-en", None)}
    assert env.state["llm"][-1]["purpose"] == "companion_chip_seed"
    assert "Jothidar AI" in env.state["llm"][-1]["messages"][0]["content"]


def test_a_starter_set_is_asked_for_once_an_hour(monkeypatch):
    started = []
    monkeypatch.setattr(chip_pair, "_schedule_seed", REAL_SCHEDULE_SEED)
    monkeypatch.setattr(chip_pair, "_background", lambda coro: (started.append(1), coro.close()))
    chip_pair._seeding.clear()
    for _ in range(3):
        chip_pair._schedule_seed("t1", {"id": "c1"}, "ta")
    chip_pair._schedule_seed("t1", {"id": "c1"}, "hi")     # no starter sets in other languages
    assert started == [1]


def test_prune_deletes_old_shown_chips_only(env):  # noqa: F811
    for source, at in (("shown", "2020-01-01T00:00:00"), ("seed", "2020-01-01T00:00:00"),
                       ("shown", "2999-01-01T00:00:00")):
        env.db.add("companion_chips", tenant_id="t1", companion_id="c1", end_user_id=None if source == "seed" else "u",
                   text="a", language="en", source=source, created_at=at)
    asyncio.run(chip_pair.prune())
    assert sorted((r["source"], r["created_at"][:4]) for r in env.db.rows("companion_chips")) == [
        ("seed", "2020"), ("shown", "2999")]


# ---- chips fit the person (AstroTamil 9 Dec, point 1) -------------------------------------------------------

def _married(env):
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    asyncio.run(engine.reply(env.jothidar["id"], "t1", "48213", "Vanakkam"))   # the person row
    row = env.db.rows("companion_end_users")[0]
    row["chat_facts"] = {"marital_status": {"value": "married", "quote": "en husband", "at": "x", "how": "stated"}}


def test_two_drops_an_ai_chip_tagged_or_worded_for_unmarried_when_married(env):  # noqa: F811
    _married(env)
    env.state["replies"] = [model("counted", "கல்யாணம் எப்போ நடக்கும்? {married} | குழந்தை பாக்கியம் எப்போ? {married} | "
                                             "Promotion கிடைக்குமா? {all} | பரிகாரம் என்ன? {all}")]
    r = ask(env, "உடல் நலம் எப்படி இருக்கும்?", reply_format=FMT)
    assert "குழந்தை பாக்கியம் எப்போ?" in r.chips
    assert not {"கல்யாணம் எப்போ நடக்கும்?", "Promotion கிடைக்குமா?", "பரிகாரம் என்ன?"} & set(r.chips)


def test_two_fills_from_seeds_that_fit_and_skips_ones_that_dont(env):  # noqa: F811
    _married(env)
    env.db.add("companion_chips", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=None,
               text="கல்யாணம் எப்போ?", language="ta", source="seed", audience="unmarried")
    env.db.add("companion_chips", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=None,
               text="கணவன் மனைவி ஒற்றுமை எப்படி?", language="ta", source="seed", audience="married")
    env.db.add("companion_chips", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=None,
               text="பணம் சேருமா?", language="ta", source="seed", audience="all")
    env.state["replies"] = [model("counted", "none")]
    r = ask(env, "உடல் நலம் எப்படி இருக்கும்?", reply_format=FMT)
    assert set(r.chips) == {"கணவன் மனைவி ஒற்றுமை எப்படி?", "பணம் சேருமா?"}


def test_two_leaves_a_non_astrology_characters_chips_alone(env):  # noqa: F811
    env.state["replies"] = [model("counted", "கல்யாணம் எப்போ நடக்கும்? {unmarried} | பரிகாரம் என்ன?")]
    r = ask(env, "உடல் நலம் எப்படி இருக்கும்?", reply_format=FMT)
    assert r.chips == ["கல்யாணம் எப்போ நடக்கும்?", "பரிகாரம் என்ன?"]


def test_chips_tag_parsed_and_missing_tag_is_all():
    from app.companion.reply_format import ReplyFormat as RF, chip_tags, read_format
    raw = "Body.\n[chips: கல்யாணம் எப்போ? {unmarried} | பணம் சேருமா? | Promotion? {Working} | X? {nonsense}]"
    assert read_format(raw, RF()).chips == ["கல்யாணம் எப்போ?", "பணம் சேருமா?", "Promotion?", "X?"]
    assert chip_tags(raw) == {"கல்யாணம் எப்போ?": "unmarried", "பணம் சேருமா?": "all", "Promotion?": "working",
                              "X?": "nonsense"}   # which tags count is the pack's call (chip_audience.fits)
