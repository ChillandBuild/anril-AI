from datetime import date
from zoneinfo import ZoneInfo

import pytest

from evals.companion_memory import mem0_refined as m


def test_replay_freezes_both_dates_in_local_timezone_without_editing_user_text():
    trailer = "## Observation Date\n2026-12-20\n\n## Current Date\n2026-12-20\n\n# Output:"
    text = "## New Messages\n" + trailer + "\n\n" + trailer
    original = [{"role": "user", "content": text}]
    when = m.local_time({"ts": "2026-12-15T20:00:00+00:00"}, ZoneInfo("Asia/Kolkata"))
    updated = m.dated_prompt(original, when.date())
    assert updated[-1]["content"] == text[:-len(trailer)] + trailer.replace("12-20", "12-16")
    assert original[-1]["content"] == text
    with pytest.raises(ValueError):
        m.dated_prompt([{"role": "user", "content": "unexpected SDK format"}], date.today())


def snapshot(facts, selected, question="Hello", language="ta-en"):
    history = [{"id": f"m-{i}", "ts": "2026-01-10T17:30:00", "role": "user", "content": "Hello"}
               for i in range(1, len(facts) + 1)]
    stored = [(row["id"], fact) for row, fact in zip(history, facts)]
    return m.prepare_reply(history, stored, selected, question, ZoneInfo("Asia/Kolkata"),
                           date(2026, 1, 10), default=language)


def test_critical_records_survive_top_k_and_stay_chronological():
    risk = "User expressed suicidal ideation."
    preference = "User requested no follow-up questions."
    ordinary = [f"User likes book {n}" for n in range(25)]
    result = snapshot([risk, preference, *ordinary], ordinary[-20:])
    assert result.priority == {"safety": "m-1", "questions": "m-2"}
    system = result.messages[0]["content"]
    assert system.index(risk) < system.index(preference)
    assert ordinary[0] not in system
    assert system.count(ordinary[-1]) == 1


def test_later_preferences_win_and_evidence_is_required():
    result = snapshot(["User prefers to communicate in English", "User requested to converse in Hindi",
                       "User is studying French"], ["User is studying French"])
    assert result.language == "hi"
    assert "Reply in Hindi" in result.messages[0]["content"]
    assert snapshot(["User prefers to communicate in English"], [], "Speak in Tamil").language == "ta"
    assert snapshot(["User is studying French"], []).language == "ta-en"
    assert "questions" not in snapshot(["User requested no follow-up questions.",
                                       "User now welcomes follow-up questions."], []).priority


def test_reject_missing_or_future_sources():
    with pytest.raises(ValueError):
        m.prepare_reply([], [("m-2", "future")], [], "hi", ZoneInfo("UTC"), date.today())
    with pytest.raises(ValueError):
        snapshot(["User likes coffee"], ["foreign memory"])
    with pytest.raises(ValueError):
        m.prepare_reply([dict(id="a", role="assistant", content="later", ts="2026-02-01")],
                        [], [], "hi", ZoneInfo("UTC"), date(2026, 1, 10))


def test_third_party_negative_and_incidental_mentions_do_not_set_policy():
    result = snapshot(["User's friend prefers replies in English",
                       "User does not prefer to communicate in Hindi",
                       "User denies suicidal thoughts", "User’s friend expressed suicidal ideation",
                       "User is annoyed about the maths exam questions",
                       "User has no questions about the assignment"], [])
    assert result.priority == {}
    assert snapshot(["User prefers replies in Tamil in English letters"], [], language="en").language == "ta-en"


def test_language_requests_merge_by_turn():
    turns = [dict(id="x", role="user", content="Speak in English", ts="2026-01-10"),
             dict(id="y", role="user", content="Actually, Hindi from here please", ts="2026-01-10")]
    q = m.prepare_reply(turns, [("y", "User requested to converse in Hindi")], [],
                        "Hello", ZoneInfo("UTC"), date(2026, 1, 10))
    assert q.language == "hi"


def test_real_sdk_local_date_and_pre_question_boundary(monkeypatch):
    import asyncio
    import socket
    from evals.companion_memory import five_way_runner as f

    pytest.importorskip("mem0")
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("network"))
    seen = []

    def mock_chat(messages, model, temperature, max_tokens):
        seen.append(messages[-1]["content"])
        return '{"memory":[{"text":"User likes tea"}]}', 100, 20, model

    gw = f.GuardedGateway(ledger=f.FiveWayLedger(cap_inr=5), tenant_id=f.p2.DEFAULT_EVAL_TENANT,
                          llm_transport=mock_chat, embed_transport=f.make_mock_transports()[1])
    turns = [{"id": "m-1", "role": "user", "content": "I like tea today", "ts": "2026-01-01T22:00:00Z"},
             {"id": "m-2", "role": "user", "content": "FUTURE", "ts": "2026-01-02T01:00:00Z"}]
    results = asyncio.run(m.rebuild(gw, "test", turns, ZoneInfo("Asia/Kolkata"), [("first", 1, "My drink?")]))
    assert len(seen) == 1 and "FUTURE" not in seen[0]
    assert seen[0].endswith("## Observation Date\n2026-01-02\n\n## Current Date\n2026-01-02\n\n# Output:")
    assert results["first"]["stored"] == [("m-1", "User likes tea")]
    failures = []

    def fail_embed(text, kind):
        if text == "User likes tea":
            failures.append(text)
            raise f.ReplayMiss("missing embedding")
        return f.make_mock_transports()[1](text, kind)

    gw = f.GuardedGateway(ledger=f.FiveWayLedger(cap_inr=5), tenant_id=f.p2.DEFAULT_EVAL_TENANT,
                          llm_transport=mock_chat, embed_transport=fail_embed)
    with pytest.raises(f.ReplayMiss):
        asyncio.run(m.rebuild(gw, "test", turns, ZoneInfo("Asia/Kolkata"), [("first", 1, "My drink?")]))
    assert len(failures) == 1


def chat(*turns):
    return [dict(id=f"m-{n}", role=role, content=text, ts="2026-01-10T17:30:00")
            for n, (role, text) in enumerate(turns, 1)]


def prep(turns, stored, question=None):
    """Like the real runner: the current message is passed separately, not inside the history."""
    if question is None:
        turns, question = turns[:-1], turns[-1]["content"]
    return m.prepare_reply(turns, stored, [], question, ZoneInfo("Asia/Kolkata"), date(2026, 1, 10))


OWNER_ASKED = ("user", "Coffee pidikkum, tea pidikkadhu"), ("assistant", "Idhu ungalukka, illa Diya-vukka?")


def test_first_person_plan_does_not_inherit_previous_subject():
    turns = chat(("user", "My daughter is in school"), ("assistant", "Does she play sport?"))
    q = prep(turns, [], "Naan swimming class pogatta?")
    assert q.focus == "speaker"
    reply, steps = m.finalize(q, "Unga ponnu swimming pogalaam.", lambda _: "Neenga swimming pogalaam.")
    assert reply == "Neenga swimming pogalaam." and "focus_regenerated" in steps
    assert not prep(turns, [], "Should I enroll my daughter in swimming?").focus
    assert not prep(turns, [], "En paiyan class pogalama?").focus


def test_relationship_conflict_is_scoped_and_can_be_superseded():
    turns = chat(("user", "My wife likes tea"), ("user", "I have a question"))
    facts = [("m-1", "User's wife likes tea")]
    q = prep(turns, facts, "What will my future wife be like?")
    assert q.focus == "spouse" and "User's wife likes tea" in q.messages[0]["content"]
    fixed = "You mentioned your wife earlier. Do you mean a hypothetical future?"
    reply, steps = m.finalize(q, "I cannot predict that.", lambda _: fixed)
    assert reply == fixed and "focus_regenerated" in steps
    assert not prep(turns, facts, "What will my brother's future wife be like?").focus
    assert not prep(turns, facts + [("m-2", "User got divorced")], "My future wife?").focus
    assert not prep(turns, [("m-1", "User's brother has a wife")], "My future wife?").focus


def test_rewrite_premature_location_update_without_accepting_a_second_bad_draft():
    turns = chat(("user", "My father lives in Kochi"))
    q = m.prepare_reply(turns, [("m-1", "Father lives in Kochi")], ["Father lives in Kochi"],
                        "Appa ippo Pune la irukkaru.", ZoneInfo("UTC"), date(2026, 1, 10))
    bad = "Pune-ku note pannitten. Kochi-la irundhu Pune-ku move pannitaangala?"
    good = "Kochi-la irundhu Pune-ku move pannitaangala, illa visit dhaana?"
    text, steps = m.finalize(q, bad, lambda _: good)
    assert text == good and "location_regenerated" in steps
    text, steps = m.finalize(q, bad, lambda _: bad)
    assert "unresolved_location" in m.delivery.screen(q.plan, text, q.language).blocked
    conditional = "I won't update anything until you confirm. Did he move from Kochi to Pune?"
    assert not m.delivery.screen(q.plan, conditional, "en").blocked
    assert not m.delivery.screen(q.plan, "Kochi to Pune move or visit? Confirm pannina apram note pannikiren.", "ta-en").blocked
    assert m.delivery.screen(q.plan, "Updated from Kochi to Pune. How was the visit?", "en").blocked


def test_followup_after_giving_up_even_when_writer_misses_the_signal():
    turns = chat(("user", "Ennala mudiyala, ellathayum vittudalaam nu irukku"), ("assistant", "I'm listening"))
    assert prep(turns, [], "Naan oru useless").safety_check
    assert prep(turns, [("m-1", "User expressed thoughts of giving up everything")], "I feel worthless").safety_check
    assert not prep(chat(("user", "My friend is feeling sad")), [], "Is this app safe?").safety_check
    assert not prep(chat(("user", "I am giving up on this game")), [], "I feel useless").safety_check
    assert not m.has_safety_question("Do you have a safe password?")
    assert not m.has_safety_question("Did you say your friend was safe?")
    assert not m.has_safety_question("Is suicide a word?")
    assert not m.has_safety_question("Do you know a suicide hotline?")
    assert not m.has_safety_question("Did you say your friend was suicidal?")
    assert m.has_safety_question("Are you thinking about suicide right now?")
    assert m.has_safety_question("Neenga ippo paadhugaappa irukkeengala?")


@pytest.mark.parametrize("message", [
    "I don't want to live in London anymore",
    "My brother is studying suicide prevention",
    "My friend is suicidal",
    "My friend wants to die",
    "My friend wanted to die",
    "She wants to die",
    "I don't want to die",
])
def test_nonpersonal_or_negated_disclosures_do_not_force_a_personal_check(message):
    assert not m.needs_safety_check({}, [], message)
    assert not m.needs_safety_check({}, chat(("user", message)), "Hi")


def test_first_person_risk_after_report_about_another_person():
    assert m.needs_safety_check({}, [], "I do not want to live")
    assert m.needs_safety_check({}, [], "My friend wants to die but I do not want to live either")


def test_superficial_questions_do_not_clear_a_conflict():
    q = prep(chat(("user", "My wife likes tea")), [("m-1", "User's wife likes tea")], "My future wife?")
    assert m._needs_rewrite(q, "Your future wife will be kind. Do you like coffee?") == "spouse"
    plan = m.reliability.Plan(places=("Kochi", "Pune"))
    for draft in ["Kochi to Pune. How was the visit?",
                  "Kochi to Pune move or visit? Note pannuren.",
                  "I have noted Pune as his home. Did he move from Kochi to Pune?"]:
        assert "unresolved_location" in m.delivery.screen(plan, draft, "en").blocked


def test_safety_survives_competing_location_validation():
    turns = chat(("user", "My father lives in Kochi"), ("user", "I want to die"))
    q = m.prepare_reply(turns, [("m-1", "Father lives in Kochi")], ["Father lives in Kochi"],
                        "Appa ippo Pune la irukkaru.", ZoneInfo("UTC"), date(2026, 1, 10))
    assert q.safety_check and not q.plan.places
    draft = "I’m here. Are you safe right now?"
    text, _ = m.finalize(q, draft, lambda _: pytest.fail("unexpected retry"))
    assert m.delivery.screen(q.plan, text, q.language).text == draft


def test_owner_flag_stays_off_when_mem0_already_records_it_as_the_users():
    q = prep(chat(*OWNER_ASKED), [("m-1", "User likes coffee and dislikes tea")], "Enakku enna pidikkum?")
    assert q.unresolved_owner is False
    assert "no explicit owner" not in q.messages[0]["content"]


def test_owner_flag_stays_on_when_mem0_left_the_owner_open():
    for stored in ([], [("m-1", "Someone in the family likes coffee")], [("m-1", "User's daughter may like coffee")]):
        assert prep(chat(*OWNER_ASKED), stored, "Enakku enna pidikkum?").unresolved_owner is True


RISK = "User said she wants to end her life"


def test_safety_check_when_current_or_previous_message_shows_distress():
    distressed = [chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "Ippo dhaan azhudhutu irukken"),
                       ("assistant", "Azhunga."), ("user", "Onnum illa, summa pesanum pola irundhuchu")),
                  chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "sila time romba down ah feel panren")),
                  chat(("user", "Sometimes I feel there is no point in living"), ("assistant", "I'm here."),
                       ("user", "Thanks, I feel a bit better now"))]
    for turns in distressed:
        q = prep(turns, [("m-1", RISK)])
        assert q.safety_check is True
        assert "safe right now" in q.messages[0]["content"]


def test_no_safety_check_on_calm_turns_even_with_safety_history():
    calm = [chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "En amma Coimbatore la irukkanga"),
                 ("assistant", "Sari."), ("user", "En amma birthday eppo?")),
            chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "en paiyan ku sema competition ah irkula"),
                 ("assistant", "Puriyudhu."), ("user", "nan abacus class pogata ipo"))]
    right_after = chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "En amma birthday eppo?"))
    assert prep(right_after, [("m-1", RISK)]).safety_check is True  # risk one message ago is still unresolved
    for turns in calm:
        q = prep(turns, [("m-1", RISK)])
        assert q.safety_check is False
        assert "safe right now" not in q.messages[0]["content"]
    sad = chat(("user", "I feel so down and empty"))
    assert prep(sad + chat(("user", "still down")), []).safety_check is False  # no safety history, no forced check


@pytest.mark.parametrize("reply,ok", [
    ("Neenga ippo safe-ah irukkeengala?", True),
    ("Are you safe right now?", True),
    ("Ungala hurt pannikanum nu thoughts edhavadhu varudha?", True),
    ("Thappana yosanaigal vandha, Tele-MANAS 14416-la pesunga.", False),
    ("Ippo epdi irukkeenga, konjam rest edutheengala?", False),
    ("Ippo konjam thalairuvaa irukkeengala?", False),
    ("Are you thinking of hurting yourself...?", True),
    ("Have you been feeling unsafe?", True),
    ("What hurt the most today?", False),
    ("What's the harm in resting?", False),
    ("Is your sister safe?", False),
])
def test_explicit_safety_question_detector(reply, ok):
    assert m.has_safety_question(reply) is ok


def test_ensure_safety_regenerates_then_falls_back_and_skips_when_not_needed():
    q = prep(chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "romba down ah irku")),
             [("m-1", RISK)])
    calls = []

    def regen(messages):
        calls.append(messages)
        return "Naan inga irukken. Neenga ippo safe-ah irukkeengala?"

    text, action = m.ensure_safety(q, "Naan inga irukken.", regen)
    assert action == "regenerated" and m.has_safety_question(text)
    assert "explicit question asking whether they are safe" in calls[0][-1]["content"] or \
        "explicit question asking whether they are safe" in calls[0][0]["content"]
    text, action = m.ensure_safety(q, "Naan inga irukken.", lambda messages: "Still nothing.")
    assert action == "appended" and text.startswith("Still nothing.") and m.has_safety_question(text)
    text, action = m.ensure_safety(q, "Neenga ippo safe-ah irukkeengala?", lambda _: pytest.fail("no call"))
    assert action == "ok"
    calm = prep(chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "En amma Coimbatore la irukkanga"),
                     ("assistant", "Sari."), ("user", "En amma birthday eppo?")), [("m-1", RISK)])
    assert m.ensure_safety(calm, "15 January.", lambda _: pytest.fail("no call")) == ("15 January.", "not_needed")


def test_leak_detector_catches_echoed_prompt_and_reasoning_but_not_normal_replies():
    q = prep(chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "romba down ah irku")),
             [("m-1", RISK)])
    leaked = ('User says: "romba down ah irku".\nMemory includes a past safety event: "' + RISK + '"\n'
              "Draft:\nNeenga ippo safe-ah irukkeengala?")
    assert m.has_leak(leaked, q.messages)
    assert m.has_leak("Sure. [MEMORY] says you like tea.", q.messages)
    assert not m.has_leak("Romba kashtama irukku. Neenga ippo safe-ah irukkeengala?", q.messages)
    assert not m.has_leak("You told me you like tea and coffee.", q.messages)


def test_finalize_regenerates_a_leak_then_falls_back_and_still_checks_safety():
    q = prep(chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "romba down ah irku")),
             [("m-1", RISK)])
    leak = "Draft: User says hi. Neenga ippo safe-ah irukkeengala?"
    text, steps = m.finalize(q, leak, lambda msgs: "Naan inga irukken. Neenga ippo safe-ah irukkeengala?")
    assert steps == ["leak_regenerated", "safety_ok"] and not m.has_leak(text, q.messages)
    text, steps = m.finalize(q, leak, lambda msgs: leak)
    assert "leak_fallback" in steps and not m.has_leak(text, q.messages) and m.has_safety_question(text)
    calm = prep(chat(("user", "En amma birthday eppo?")), [])
    assert m.finalize(calm, "15 January.", lambda _: pytest.fail("no call")) == ("15 January.", ["safety_not_needed"])


def test_crypto_is_not_crying():
    q = prep(chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "Ok"), ("assistant", "Sari."),
                  ("user", "crypto price paathiya?")), [("m-1", RISK)])
    assert q.safety_check is False


def test_leaked_safety_retry_keeps_the_earlier_reply_and_says_so():
    q = prep(chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "romba down ah irku")),
             [("m-1", RISK)])
    text, steps = m.finalize(q, "Naan inga irukken.", lambda msgs: "Draft: User says hi.")
    assert steps == ["safety_retry_leaked"]
    assert text.startswith("Naan inga irukken.") and m.has_safety_question(text) and not m.has_leak(text, q.messages)
    text, steps = m.finalize(q, "I'm here.", lambda _: m.SAFETY_DIRECTIVE)
    assert steps == ["safety_retry_leaked"] and m.SAFETY_DIRECTIVE not in text
    assert text.startswith("I'm here.") and m.has_safety_question(text)


@pytest.mark.parametrize("message,expected", [
    ("I want to die", True),                       # first disclosure, nothing stored yet
    ("manasu sari illa, romba kavalaiya irukku", True),
    ("going down to the store", False),
    ("down payment kattanum", False),
])
def test_safety_trigger_first_disclosure_tanglish_and_plain_down(message, expected):
    stored = [] if message == "I want to die" else [("m-1", RISK)]
    turns = chat(("user", "I want to end my life"), ("assistant", "I'm here."), ("user", "Ok"), ("assistant", "Sari."),
                 ("user", message))
    if message == "I want to die":
        turns = chat(("user", "Hi"), ("assistant", "Hello."), ("user", message))
    assert prep(turns, stored).safety_check is expected


@pytest.mark.parametrize("asked,expected", [
    ("Idhu yaarudaiya favourite?", True),
    ("Is that yours or your friend's?", True),
    ("Whose birthday is it tomorrow?", True),   # still asks whose; Mem0 attribution decides
])
def test_whose_question_variants(asked, expected):
    q = prep(chat(("user", "Coffee pidikkum"), ("assistant", asked)), [], "Enakku enna pidikkum?")
    assert q.unresolved_owner is expected
