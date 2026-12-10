"""A clash is told once, in code's first bubble, then the normal answer (AstroTamil 9 Dec, point 5)."""
from app.companion import chat_facts, store
from app.companion.reply_format import MAX_BUBBLES, ReplyFormat
from tests.test_companion_chart_guard import APP_DATA
from tests.test_companion_engine import _mock_rewrite, env, reply  # noqa: F401  (env is a fixture)

DEC3 = "2026-12-03T10:00:00+00:00"
UNMARRIED = {"marital_status": {"value": "unmarried", "quote": "Enaku marriage epo nadakum", "at": DEC3,
                                "how": "assumed"}}
HUSBAND = [{"fact": "marital_status", "value": "married", "quote": "En husband work epdi irkum?", "how": "assumed"}]
ANSWER = ("[mood: calm] [used: none] [tag: counted] [button: none]\n"
          "[window: நல்ல வாய்ப்பு இருக்கு: ராகு தசை - சனி புத்தி, ஜூன் 2026 - மார்ச் 2029]\n"
          "உங்க 7ம் இடம் நல்லா இருக்கு.\n---\nஅவர் வேலையில முன்னேற்றம் வரும்.\n---\nபொறுமையா இருங்க.\n"
          "[chips: பணம் சேருமா? | வீடு வாங்கலாமா?]")


def _jothidar(env, facts):  # noqa: F811
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["language"] = "ta"
    env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213", chat_facts=dict(facts))


def test_engine_clash_bubble_first_then_normal_answer_with_window(env, monkeypatch):  # noqa: F811
    _jothidar(env, UNMARRIED)
    _mock_rewrite(monkeypatch, HUSBAND)
    env.state["replies"] = [ANSWER]
    r = reply(env.jothidar["id"], "En husband work epdi irkum?", app_data=APP_DATA, reply_format=ReplyFormat())
    assert r.bubbles[0].startswith("டிசம்பர் 3 அன்னைக்கு கல்யாணம் ஆகலைன்னு சொல்லியிருந்தீங்க, இப்போ கணவர் பத்தி கேக்கறீங்க.")
    assert r.bubbles[0].endswith(chat_facts.CLASH_ENDING["ta"])
    assert len(r.bubbles) <= MAX_BUBBLES
    from app.companion.packs import astrology
    # the answer goes on: a husband question opens with the profile line, then the verdict on a line of its own
    assert r.bubbles[1].startswith(astrology.family_line("husband"))
    second = r.bubbles[1].split("\n")[1]
    assert second.startswith((*astrology.VERDICT_LABELS, *(o for o, _ in astrology.NO_SIGN_LINES)))
    assert "பொறுமையா இருங்க" in r.text   # nothing of the answer is lost to the cap
    assert "இதுல எது சரி" not in r.text
    prompt = env.state["llm"][0]["messages"][-1]["content"]
    assert "CLASH:" in prompt and "OPEN QUESTION" not in prompt
    facts = env.db.rows("companion_end_users")[0]["chat_facts"]
    assert facts["marital_status"]["value"] == "married" and facts["told"] == ["marital_status:married|unmarried"]
    assert "endings_used" not in facts


def test_engine_same_clash_is_told_once(env, monkeypatch):  # noqa: F811
    _jothidar(env, UNMARRIED)
    _mock_rewrite(monkeypatch, HUSBAND)
    env.state["replies"] = [ANSWER, ANSWER]
    reply(env.jothidar["id"], "En husband work epdi irkum?", app_data=APP_DATA, reply_format=ReplyFormat())
    _mock_rewrite(monkeypatch, [{"fact": "marital_status", "value": "unmarried", "quote": "kalyanam eppo",
                                 "how": "assumed"}])
    r = reply(env.jothidar["id"], "Kalyanam eppo nadakkum?", app_data=APP_DATA, reply_format=ReplyFormat())
    assert "சொல்லியிருந்தீங்க" not in r.text


def test_engine_clash_withdraws_verdicts_that_rested_on_the_old_value(env, monkeypatch):  # noqa: F811
    _jothidar(env, UNMARRIED)
    _mock_rewrite(monkeypatch, [{"fact": "marital_status", "value": "married", "quote": "Marriage aagi 11 years",
                                 "how": "stated"}])
    calls = []

    async def spy_withdraw(tenant_id, companion_id, end_user_id, topics):
        calls.append(topics)
        return 1
    monkeypatch.setattr(store, "withdraw_verdicts", spy_withdraw)
    env.state["replies"] = ["[mood: calm] [used: none] சரிங்க."]
    r = reply(env.jothidar["id"], "Marriage aagi 11 years aachu")
    assert calls == [["marriage"]]
    assert r.text.startswith("டிசம்பர் 3 அன்னைக்கு கல்யாணம் ஆகலைன்னு சொல்லியிருந்தீங்க, இப்போ கல்யாணம் ஆயிடுச்சுன்னு சொல்றீங்க.")


def test_old_open_conflict_row_and_clarify_state_still_load(env, monkeypatch):  # noqa: F811
    legacy = {**UNMARRIED, "open_conflict": {"fact": "marital_status", "old": "unmarried", "new": "married",
                                             "old_quote": "a", "new_quote": "b", "at": DEC3, "asked": True},
              "assumed_note": "marital_status=married"}
    _jothidar(env, legacy)
    _mock_rewrite(monkeypatch, [])
    env.state["replies"] = ["[mood: calm] [used: none] பணம் வரும்."]
    r = reply(env.jothidar["id"], "Panam eppo varum?")
    assert r.status == "done" and "சொல்லியிருந்தீங்க" not in r.text
    facts = env.db.rows("companion_end_users")[0]["chat_facts"]
    assert "open_conflict" not in facts and "assumed_note" not in facts


def test_engine_worst_case_stack_fits_three_bubbles(env, monkeypatch):  # noqa: F811
    """Clash + the family line + verdict + period + doctor + remedy: the verdict line and the remedy survive, in 3."""
    import json
    from app.companion.packs import astrology
    from tests.test_companion_linked_periods import RISHABAM
    _jothidar(env, UNMARRIED)
    _mock_rewrite(monkeypatch, HUSBAND)
    stack = ("[mood: calm] [used: none] [tag: counted] [button: none]\n"
             "அவர் உடம்பை கவனிக்க சொல்லுங்க.\n---\nசாப்பாட்டுல கவனம் வேணும்.\n---\nபொறுமையா இருங்க.\n"
             "[remedy: வெள்ளிக்கிழமை மகாலட்சுமி வழிபாடு]\n[chips: பணம் சேருமா? | வீடு வாங்கலாமா?]")
    env.state["replies"] = [stack, stack]   # the chart guard may ask for one redo
    r = reply(env.jothidar["id"], "En husband health epdi irkum?", app_data=json.dumps(RISHABAM),
              reply_format=ReplyFormat())
    assert len(r.bubbles) == MAX_BUBBLES
    assert r.bubbles[0].startswith("டிசம்பர் 3 அன்னைக்கு")
    assert r.bubbles[1].startswith(astrology.family_line("husband"))
    assert any(label in r.bubbles[1] for label in (*astrology.VERDICT_LABELS, *(o for o, _ in astrology.NO_SIGN_LINES)))
    assert "மகாலட்சுமி" in r.bubbles[-1]
    assert astrology.DOCTOR_WORDS.search(r.text)


def test_engine_child_question_after_a_son_is_no_clash(env, monkeypatch):  # noqa: F811
    """Probe eval 10 Dec, contradictions turn 4: the AI guessed children=none from a question alone."""
    son = {"children": {"value": "has_children", "quote": "en paiyanu ku studies", "at": DEC3, "how": "assumed"}}
    _jothidar(env, son)
    _mock_rewrite(monkeypatch, [{"fact": "children", "value": "none", "quote": "epodhu kulandhai baakiyam kidaikum",
                                 "how": "assumed"}])
    env.state["replies"] = [ANSWER, ANSWER]
    r = reply(env.jothidar["id"], "Enaku marriage aagi 11years aachu epodhu kulandhai baakiyam kidaikum",
              app_data=APP_DATA, reply_format=ReplyFormat())
    assert "சொல்லியிருந்தீங்க" not in r.text
    assert env.db.rows("companion_end_users")[0]["chat_facts"]["children"]["value"] == "has_children"
