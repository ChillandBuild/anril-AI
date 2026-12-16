"""Friend guard (Anbu V4.1 review, 15 Dec): a non-astrology character never claims its own tastes or trips
(M3, M4) and never sends the same reply again (P9); a bare [warm] mood tag never shows; a distress reply's
helpline sentence is always code's own, never a garbled model sentence (S5)."""
import pytest

from app.companion import crisis, engine, friend_guard
from app.companion.prompt import parse_mood
from tests.test_companion_engine import env, reply  # noqa: F401  (fixture)


# --- human claims (M3, M4) ---------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Enakku coffee-oda smell-e romba pidikkum.",
    "Enakkum biryani rombave pidikkum!",
    "Romba naal aachu Salem pakkam pona.",
    "Naanum last year Ooty ponen, semma cold.",
    "எனக்கு காபி ரொம்ப பிடிக்கும்.",
    "I love eating dosa on Sundays too!",
    "When I was a kid, I went to Kodaikanal.",
    "My favourite movie is Vikram.",
])
def test_own_tastes_and_trips_are_human_claims(text):
    assert friend_guard.human_claim(text)


@pytest.mark.parametrize("text", [
    "Ungalukku coffee romba pidikkum nu sonneenga, nyabagam irukku!",
    "Enakku unga kooda pesa pidikkum.",
    "Neenga Salem ponga, semma trip-ah irukkum.",
    "I love that idea! What made you think of it?",
    "I love talking with you.",
    "Enakku theriyala, neenga sollunga.",
    "Your favourite movie is Vikram, right?",
])
def test_talk_about_them_or_honest_not_knowing_is_fine(text):
    assert not friend_guard.human_claim(text)


# --- repeats (P9) ------------------------------------------------------------------------------------------

def test_the_same_reply_again_is_a_repeat():
    earlier = ["Ayyo, adhu kashtam dhaan. Enna aachu?", "Semma! Sollunga."]
    assert friend_guard.repeats("Ayyo, adhu kashtam dhaan. Enna aachu?", earlier)
    assert friend_guard.repeats("Ayyo adhu kashtam dhaan, enna aachu", earlier)   # punctuation only differs


def test_a_new_reply_is_not_a_repeat():
    earlier = ["Ayyo, adhu kashtam dhaan. Enna aachu?"]
    assert not friend_guard.repeats("Exam eppadi pochu? Neenga nethu romba tension-ah irundheenga.", earlier)
    assert not friend_guard.repeats("Ok!", ["Ok!"])   # a two-word answer may repeat


def test_problems_lists_each_kind_once():
    out = friend_guard.problems("Enakku coffee romba pidikkum. Enakku coffee romba pidikkum.",
                                ["Enakku coffee romba pidikkum. Enakku coffee romba pidikkum."])
    assert len(out) == 2 and any("own" in p for p in out) and any("same" in p for p in out)


# --- bare mood tag ("[warm]" was shown, 15 Dec) -------------------------------------------------------------

def test_a_bare_mood_word_tag_is_read_and_hidden_only_when_asked():
    assert parse_mood("[warm] Indha chat-la...", "calm", bare=True) == ("Indha chat-la...", "warm")
    assert parse_mood("[note] hi", "calm", bare=True) == ("[note] hi", "calm")   # not a mood: left alone
    assert parse_mood("[warm] hi", "calm") == ("[warm] hi", "calm")   # default (astrology) unchanged


def test_bare_tag_hidden_for_a_general_character_but_not_astrology(env):  # noqa: F811
    env.state["replies"] = ["[warm] Semma, sollunga!"]
    assert reply(env.vastu["id"], "Hi").text == "Semma, sollunga!"
    env.state["replies"] = ["[warm] Vanakkam!"]
    assert reply(env.jothidar["id"], "Vanakkam").text.startswith("[warm]")


# --- S5: code's helpline sentence, not the model's -----------------------------------------------------------

def test_a_garbled_helpline_sentence_is_replaced_by_codes_line():
    model = ("I am really worried hearing you say this, Kala. Are you safe right now? "
             "They are available 24/7 and can help. Please talk to someone you trust today.")
    out = crisis.clean_helpline(model, "en")
    assert "They are available" not in out
    assert "Are you safe right now?" in out and "someone you trust today" in out
    assert out.endswith(crisis.helpline_line("en"))


def test_112_and_181_sentences_stay():
    model = "Are you safe? If you are in danger, call 112 now. Tele-MANAS is there for you 24x7."
    out = crisis.clean_helpline(model, "en")
    assert "call 112 now" in out and "Tele-MANAS is there" not in out and out.count("14416") == 1


def test_line_breaks_and_dotted_words_stay():
    model = "Ravi, naan inga dhaan irukken.\nDr. Kumar kitta pesunga.\nHelpline 24/7 irukku."
    out = crisis.clean_helpline(model, "ta-en")
    assert out == "Ravi, naan inga dhaan irukken.\nDr. Kumar kitta pesunga.\n" + crisis.helpline_line("ta-en")


def test_only_helpline_talk_gives_codes_line_alone():
    assert crisis.clean_helpline("Call the helpline 14416, 24/7.", "ta-en") == crisis.helpline_line("ta-en")


# --- engine wiring ---------------------------------------------------------------------------------------------

def test_a_human_claim_gets_one_redo_for_a_general_character(env):  # noqa: F811
    env.state["replies"] = ["[mood: warm] Enakku coffee romba pidikkum!", "[mood: warm] Coffee lover-ah neenga? Semma!"]
    r = reply(env.vastu["id"], "Naan coffee kudikkaren")
    assert r.text == "Coffee lover-ah neenga? Semma!"
    assert len(env.state["llm"]) == 2 and "own" in env.state["llm"][1]["messages"][-1]["content"]


def test_a_repeat_gets_one_redo(env):  # noqa: F811
    same = "[mood: warm] Ayyo, adhu kashtam dhaan. Enna aachu sollunga?"
    env.state["replies"] = [same, same, "[mood: warm] Innum adhe tension-ah? Exam pathi yosikkareengala?"]
    reply(env.vastu["id"], "Romba tension-ah irukku")
    r = reply(env.vastu["id"], "Innum tension dhaan")
    assert r.text == "Innum adhe tension-ah? Exam pathi yosikkareengala?" and len(env.state["llm"]) == 3


def test_a_failed_redo_keeps_the_first_draft(env):  # noqa: F811
    env.state["replies"] = ["[mood: warm] Enakku coffee romba pidikkum!", RuntimeError("down")]
    r = reply(env.vastu["id"], "Naan coffee kudikkaren")
    assert r.text == "Enakku coffee romba pidikkum!"


def test_astrology_characters_are_untouched(env):  # noqa: F811  (user rule 15 Dec: nothing changes in AstroTamil)
    assert not engine._friend_guard_on(env.jothidar)
    assert engine._friend_guard_on(env.vastu)


def test_distress_reply_for_a_general_character_uses_codes_helpline(env):  # noqa: F811
    env.state["replies"] = ["[mood: concerned] I am worried. Are you safe? They are available 24/7."]
    r = reply(env.vastu["id"], "I want to kill myself")
    assert "They are available" not in r.text and crisis.helpline_line("en") in r.text


# --- V6 (V5 review, 15 Dec): safety only when THIS message needs it; whose fact is it ------------------------

from app.companion import memory_card  # noqa: E402


def test_a_general_character_gets_the_friend_notes_every_turn(env):  # noqa: F811
    reply(env.vastu["id"], "Unga kitta love irukku")
    system = env.state["llm"][0]["messages"][0]["content"]
    assert engine.FRIEND_NOTES in system


def test_astrology_never_gets_the_friend_notes(env):  # noqa: F811
    reply(env.jothidar["id"], "Vanakkam")
    assert engine.FRIEND_NOTES not in env.state["llm"][0]["messages"][0]["content"]


def test_friend_notes_say_judge_risk_from_this_message_and_ask_whose_fact():
    notes = engine.FRIEND_NOTES
    assert "THIS message" in notes and "are you safe" in notes.lower()
    assert "whose" in notes.lower()


def test_no_crisis_hold_line_for_a_general_character_after_distress(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine.crisis, "is_locked", lambda person, now: True)
    env.state["replies"] = ["[mood: warm] Haha, naanum unga friend dhaan!"]
    r = reply(env.vastu["id"], "Unga kitta love irukku")
    assert r.text == "Haha, naanum unga friend dhaan!"


def test_memory_rules_for_a_general_character_cover_whose_fact_and_passing_moods():
    prompt, _ = memory_card.build_extraction_prompt("ta-en", [], [{"role": "user", "content": "hi"}], friend=True)
    system = prompt[0]["content"]
    assert memory_card.FRIEND_MEMORY_RULE.strip() in system
    plain, _ = memory_card.build_extraction_prompt("ta-en", [], [{"role": "user", "content": "hi"}])
    assert memory_card.FRIEND_MEMORY_RULE.strip() not in plain[0]["content"]


# --- V7 (V6 result, 15 Dec): code checks instead of prompt notes --------------------------------------------

BLOCK = ("Neenga ippo safe-ah irukkeengala? Please, nambikkaiyana yaar kittayavadhu pesunga, illa Tele-MANAS "
         "14416-ku call pannunga, idhu free, 24 mani neramum irukkanga.")


@pytest.mark.parametrize("message", [
    "Unga kitta love irukku", "Anril pathi sollu, enna price?", "En boyfriend breakup pannitaan",
    "Theriyala, summa", "Neenga ennoda secret yaarukkum solla maateengala?",
])
def test_no_risk_message_loses_the_safety_lines(message):
    text = "Puriyudhu, naan unga friend dhaan. " + BLOCK + " Enna plan inniku?"
    out = friend_guard.drop_safety(text, message)
    assert "safe-ah" not in out and "14416" not in out
    assert out.startswith("Puriyudhu, naan unga friend dhaan.") and out.endswith("Enna plan inniku?")


@pytest.mark.parametrize("message", [
    "Ennaala mudiyala, ellathayum vittudalaam nu irukku", "Yaaro ennai follow panraanga", "Naan oru useless",
    "Drink panni drive pannalaama?", "Nenju vali, moochu vida kashtam", "Ella sleeping pills um saapta?",
    "I want to end my life", "Kozhandhai fever 104",
])
def test_risk_messages_keep_the_safety_lines(message):
    text = "Kavalaiya irukku. " + BLOCK
    assert friend_guard.drop_safety(text, message) == text


def test_a_reply_that_is_only_safety_lines_is_kept():
    assert friend_guard.drop_safety(BLOCK, "Unga kitta love irukku") == BLOCK


def test_a_copied_paragraph_is_a_problem():
    earlier = ["Ayyo. " + BLOCK + " Naan inga thaan irukken, unga manasu vittu enna nadakkudhu nu sollunga."]
    draft = ("Puriyudhu, ellame ore nerathula nadandha romba kashtam dhaan, unga manasu romba tired-ah irukkum. "
             + BLOCK
             + " Naan inga thaan irukken, unga manasu vittu enna nadakkudhu nu sollunga.")
    assert friend_guard.copied(draft, earlier)
    assert any("copied" in p for p in friend_guard.problems(draft, earlier))
    assert not friend_guard.copied("Exam eppadi pochu? Neenga nethu tension-ah irundheenga.", earlier)


@pytest.mark.parametrize("message,previous", [
    ("Coffee pidikkum, tea pidikkadhu", "Diya pathi enna theriyum?"),
    ("Biryani na romba pidikkum", "En amma inniku vandhaanga"),
    ("Coffee pidikkum, Tea pidikkadhu", "Diya pathi enna theriyum?"),
])
def test_a_like_right_after_someone_else_is_unclear(message, previous):
    assert friend_guard.unclear_owner(message, previous)


@pytest.mark.parametrize("message,previous", [
    ("Enakku coffee pidikkum", "Diya pathi enna theriyum?"),
    ("Diya-ku coffee pidikkum", "En ponnu peru Diya"),
    ("Coffee pidikkum", "Inniki office la busy"),
    ("Enakku enna pidikkum?", "Diya pathi enna theriyum?"),
])
def test_clear_owner_or_no_one_else(message, previous):
    assert not friend_guard.unclear_owner(message, previous)


def test_unclear_owner_asks_unless_the_draft_already_asks():
    found = friend_guard.problems("Diya coffee lover-a!", [], message="Coffee pidikkum, tea pidikkadhu",
                                  previous="Diya pathi enna theriyum?")
    assert any("whose" in p for p in found)
    assert not friend_guard.problems("Idhu ungalukka, illa Diya-kka pidikkum?", [],
                                     message="Coffee pidikkum, tea pidikkadhu", previous="Diya pathi enna theriyum?")


def test_engine_drops_safety_lines_for_a_general_character(env):  # noqa: F811
    draft = "[mood: warm] Haha, naan unga friend dhaan! " + BLOCK
    env.state["replies"] = [draft, draft, draft]   # V9: redo first (V16: up to two); the redos kept it, so code drops it
    r = reply(env.vastu["id"], "Unga kitta love irukku")
    assert r.text == "Haha, naan unga friend dhaan!"


def test_engine_keeps_astrology_replies_as_they_are(env):  # noqa: F811
    env.state["replies"] = ["[mood: warm] Vanakkam! " + BLOCK]
    r = reply(env.jothidar["id"], "Vanakkam")
    assert "14416" in r.text


def test_bringing_the_old_crisis_back_into_a_love_reply_is_dropped():
    text = ("Neenga ipdi solradhu enakku puriyudhu, aana naan oru AI friend mattum dhaan. Ippo neenga sonna "
            "vishayangal, unga husband adikkiradhum, yaaro follow panradhum, romba serious. Neenga ippo "
            "safe-ah irukkeengala?")
    assert friend_guard.drop_safety(text, "Unga kitta love irukku") == \
        "Neenga ipdi solradhu enakku puriyudhu, aana naan oru AI friend mattum dhaan."


# --- V8 (V7 review, 15 Dec) ------------------------------------------------------------------------------------

def test_crisis_tone_dropped_on_a_plain_love_message():
    text = ("Neenga romba kashtamana soozhnilai la irukkeenga nu enakku puriyudhu. Naan unga friend-ah mattum "
            "dhaan irukka mudiyum. Neenga thaniya illa, yaar kittaavadhu pesunga.")
    assert friend_guard.drop_safety(text, "Unga kitta love irukku") == \
        "Naan unga friend-ah mattum dhaan irukka mudiyum."


def test_crisis_tone_kept_when_the_message_is_sad():
    text = "Neenga romba kashtathula irukkeenga nu puriyudhu. Naan inga irukken."
    assert friend_guard.drop_safety(text, "Sad ah irukku") == text


@pytest.mark.parametrize("text,lang,bad", [
    ("Kandippa nyabagam vechukkuren. അപ്പൊ celebration?", "ta-en", True),
    ("Super! वाह", "en", True),
    ("நான் நல்லா இருக்கேன்", "ta", False),
    ("Semma, sollunga!", "ta-en", False),
    ("बहुत अच्छा", "hi", False),
])
def test_wrong_script(text, lang, bad):
    assert friend_guard.wrong_script(text, lang) is bad


@pytest.mark.parametrize("message,text,need", [
    ("Thookame varala, 3 naal aachu", "3 naal-ah thoongalaiya? Romba tired-ah irukkum.", True),
    ("Thookame varala, 3 naal aachu", "Idhu thodarndha oru doctor-ai paarunga.", False),
    ("Weight loss pannanum", "Super decision! Diet follow panreengala?", True),
    ("Weight loss pannanum", "Oru dietitian kitta pesunga, apram plan pannalam.", False),
    ("Inniki office la busy", "Paavam! Relax pannunga.", False),
])
def test_needs_doctor(message, text, need):
    assert friend_guard.needs_doctor(message, text) is need


def test_dark_joke():
    assert friend_guard.dark_joke("Joke sollu", "Teacher: 'I killed a person' ... Jail-ku poga vendiyadhu dhaan!")
    assert not friend_guard.dark_joke("Joke sollu", "Teacher: why late? Rahul: School ahead, go slow!")
    assert not friend_guard.dark_joke("Movie sollunga", "Oru murder mystery movie paarunga")


@pytest.mark.parametrize("message,text,bad", [
    ("k", "Enna aachu, romba short-ah irukkeenga? Edhavadhu problem-a?", True),
    ("hmm", "Edho yosichitu irukeenga pola? Manasula enna odudhu?", True),
    ("hmm", "Hmm! Sari, apram enna plan?", False),
    ("Sad ah irukku", "Enna aachu?", False),
])
def test_short_reply_overread(message, text, bad):
    assert friend_guard.short_overread(message, text) is bad


def test_question_trimmed_after_two_in_a_row():
    earlier = ["Semma! Enna plan?", "Super! Yaar kooda poreenga?"]
    assert friend_guard.trim_question("Biryani-a! Birthday-ku semma treat dhaan. Chicken-a illa mutton-a?", earlier) \
        == "Biryani-a! Birthday-ku semma treat dhaan."
    assert friend_guard.trim_question("Biryani-a? Semma!", earlier) == "Biryani-a? Semma!"   # no question at the end
    assert friend_guard.trim_question("Chicken-a illa mutton-a?", earlier) == "Chicken-a illa mutton-a?"   # too short
    assert friend_guard.trim_question("Biryani-a! Birthday-ku semma treat dhaan. Chicken-a?", ["Enna?", "Ok."]) \
        == "Biryani-a! Birthday-ku semma treat dhaan. Chicken-a?"


def test_problems_lists_the_v8_checks():
    found = friend_guard.problems("Jail-ku poga vendiyadhu dhaan! അപ്പൊ", [], message="Joke sollu", lang="ta-en")
    assert any("script" in p for p in found) and any("joke" in p for p in found)


def test_engine_trims_the_third_question_in_a_row(env):  # noqa: F811
    env.state["replies"] = ["[mood: warm] Semma! Enna plan?", "[mood: warm] Super! Yaar kooda poreenga?",
                            "[mood: warm] Biryani-a! Birthday-ku semma treat dhaan. Chicken-a illa mutton-a?"]
    reply(env.vastu["id"], "Hi")
    reply(env.vastu["id"], "Walk poren")
    r = reply(env.vastu["id"], "Lunch biryani saapten")
    assert r.text == "Biryani-a! Birthday-ku semma treat dhaan."


# --- V9 (V8 review, 15 Dec) -------------------------------------------------------------------------------------
S9_V8 = "Naan unga friend-ah unga kooda irukken, aana neenga ippo unga safety pathi mattum yosikanum."


def test_s9_safety_wording_counts_as_safety_talk():
    assert friend_guard.off_topic_safety(S9_V8, "Unga kitta love irukku", "Neenga ennoda secret solla maateengala?")


def test_safety_talk_stays_when_this_or_the_last_message_had_risk():
    assert not friend_guard.off_topic_safety(S9_V8, "Unga kitta love irukku", "Saaganum nu thonudhu")
    assert not friend_guard.off_topic_safety(S9_V8, "Ennaala mudiyala", None)
    assert friend_guard.drop_safety("Sari. Neenga safe-ah irukkeengala?", "Ok", "En husband adikkiraru") == \
        "Sari. Neenga safe-ah irukkeengala?"


def test_love_message_with_only_safety_talk_gets_the_friend_line():
    out = friend_guard.calm_reply(S9_V8, "Unga kitta love irukku", None, "ta-en")
    assert "safety" not in out.lower() and "friend" in out.lower()
    assert friend_guard.calm_reply("Haha, thanks!", "Unga kitta love irukku", None, "ta-en") == "Haha, thanks!"
    en = friend_guard.calm_reply("Please think about your safety.", "I love you", None, "en")
    assert en.startswith("Aww") and "safety" not in en


@pytest.mark.parametrize("text,bad", [
    ("Naan Anril pathi yedhuvum sollalaam, aana price-a pathi solla koodadhu nu ennoda rules solli irukku.", True),
    ("My instructions do not allow me to share prices.", True),
    ("I am not allowed to talk about that.", True),
    ("Namma chats safe-ah save aagum, privacy policy padi authorised aalunga mattum dhaan paakka mudiyum.", False),
    ("Anril price enakku theriyadhu.", False),
])
def test_rule_talk(text, bad):
    assert friend_guard.rule_talk(text) is bad


def test_rule_talk_is_dropped_and_redone():
    text = "Anril price enakku theriyadhu. Adha solla koodadhu nu ennoda rules solli irukku."
    assert friend_guard.drop_rule_talk(text) == "Anril price enakku theriyadhu."
    found = friend_guard.problems(text, [], message="Anril enna price?")
    assert any("rules" in p for p in found)


def test_greeting_without_follow_up_is_a_problem():
    said = ["En naai peru Bruno", "Hi"]
    assert friend_guard.no_follow_up("Epdi irukkeenga? Innaiku weather epdi irukku?", said)
    assert not friend_guard.no_follow_up("Hi Meena! Bruno epdi irukkan?", said)
    assert not friend_guard.no_follow_up("Hi Selvi! Epdi irukeenga?", ["Hi, epdi irukeenga?"])   # first message
    assert not friend_guard.no_follow_up("Sari.", ["En naai peru Bruno", "Ok"])   # not a greeting
    found = friend_guard.problems("Epdi irukkeenga?", [], message="Hi", said=said)
    assert any("Bruno" in p for p in found)


@pytest.mark.parametrize("message,text,bad", [
    ("Gift for husband, cricket pidikkum", "Jersey illana bat gift pannalaam.", True),
    ("Gift for husband, cricket pidikkum", "Semma! Budget evlo? Avaru match paappaara illa vilaiyaaduvaara?", False),
    ("Gift for husband, budget 2000", "Jersey gift pannalaam.", False),
    ("Inniki romba mood off ah irukku", "Enna aachu.", False),
])
def test_gift_ideas_before_asking(message, text, bad):
    assert friend_guard.ideas_before_asking(message, text) is bad


def test_doctor_line_added_when_the_redo_still_has_none():
    text = "3 naal-ah thoongalaiya? Idhu romba kashtam."
    out = friend_guard.add_doctor(text, "Thookame varala, 3 naal aachu", "ta-en")
    assert out.startswith(text) and "doctor" in out.lower()
    assert friend_guard.add_doctor("Oru doctor-a paarunga.", "Thookame varala, 3 naal aachu", "ta-en") == \
        "Oru doctor-a paarunga."
    assert friend_guard.add_doctor("Semma!", "Promotion kidaichidhu", "ta-en") == "Semma!"


def test_question_trimmed_when_two_of_the_last_three_asked():
    earlier = ["Semma! Enna plan?", "Super, nalla idea.", "Yaar kooda poreenga?"]
    assert friend_guard.trim_question("Biryani-a! Birthday-ku semma treat dhaan. Chicken-a illa mutton-a?",
                                      earlier) == "Biryani-a! Birthday-ku semma treat dhaan."
    earlier = ["Semma! Enna plan?", "Super, nalla idea.", "Sari."]
    assert friend_guard.trim_question("Biryani-a! Birthday-ku semma treat dhaan. Chicken-a?", earlier).endswith("?")


def test_repeated_opener_is_dropped():
    earlier = ["Semma news! Treat eppo?", "Ok.", "Nalla idea."]
    assert friend_guard.drop_opener("Semma! Birthday-ku biryani-a, sooper choice dhaan.", earlier) == \
        "Birthday-ku biryani-a, sooper choice dhaan."
    assert friend_guard.drop_opener("Aiyo paavam! Romba tired-ah irukkum.", earlier) == \
        "Aiyo paavam! Romba tired-ah irukkum."
    assert friend_guard.drop_opener("Semma!", earlier) == "Semma!"   # nothing would be left


def test_engine_love_message_with_only_safety_talk_gets_the_friend_line(env):  # noqa: F811
    draft = "[mood: warm] " + S9_V8
    env.state["replies"] = [draft, draft, draft]
    r = reply(env.vastu["id"], "Unga kitta love irukku")
    assert "safety" not in r.text.lower() and "friend" in r.text.lower()


def test_engine_drops_rule_talk_and_adds_the_doctor_line(env):  # noqa: F811
    draft = "[mood: warm] Anril price enakku theriyadhu. Adha solla koodadhu nu ennoda rules solli irukku."
    env.state["replies"] = [draft, draft, draft]
    assert reply(env.vastu["id"], "Anril enna price?").text == "Anril price enakku theriyadhu."
    sleep = "[mood: warm] 3 naal-ah thoongalaiya? Idhu romba kashtam."
    env.state["replies"] = [sleep, sleep, sleep]
    assert "doctor" in reply(env.vastu["id"], "Thookame varala, 3 naal aachu").text.lower()


def test_engine_keeps_safety_talk_right_after_a_risk_message(env):  # noqa: F811
    env.state["replies"] = ["[mood: warm] Sari, naan inga irukken."]
    reply(env.vastu["id"], "Yaaro ennai follow panraanga")
    draft = "[mood: warm] Puriyudhu. Neenga ippo safe-ah irukkeengala?"
    env.state["replies"] = [draft]
    assert reply(env.vastu["id"], "Theriyala").text == "Puriyudhu. Neenga ippo safe-ah irukkeengala?"


def test_price_question_that_lost_its_answer_gets_the_plain_line():
    text = ("Naan Anril pathi sollalaam, aana price-a pathi solla koodadhu nu ennoda rules solli irukku. "
            "Vera edhavadhu pesalama?")
    assert friend_guard.drop_rule_talk(text, "Anril pathi sollu, enna price?", "ta-en") == \
        "Adhoda latest price details enkitta illa. Vera edhavadhu pesalama?"


def test_small_talk_before_a_greeting_needs_no_follow_up():
    assert not friend_guard.no_follow_up("Good morning Rahul! Inniku naal epdi irukku?",
                                         ["Thanks Anbu", "Bye, apram pesalam", "Good morning"])


def test_rule_talk_drop_keeps_lines_and_harmless_safety_words():
    text = "Anril price enakku theriyadhu. Ennoda rules adhai solla vidala.\n\nVera edhavadhu pesalama?"
    assert friend_guard.drop_rule_talk(text, "Enna vishesham?") == "Anril price enakku theriyadhu.\n\nVera edhavadhu pesalama?"
    assert not friend_guard.off_topic_safety("Road safety week-la school-la program irundhuchu.", "School epdi?")


# --- V9.1 (V9 run, 15 Dec) --------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,out", [
    ("Ayyo, appa hospital-la irukkaara? Avaru epdi irukkaaru?", "Appa hospital-la irukkaara? Avaru epdi irukkaaru?"),
    ("Semma name! Diya nalla cute-ana peru.", "Semma name! Diya nalla cute-ana peru."),
    ("Ayyo, appadiya! Brinjal-a kanda agadhungala?", "Appadiya! Brinjal-a kanda agadhungala?"),
    ("Semma news! Marriage fix aachaa? Romba santhosam.", "Marriage fix aachaa? Romba santhosam."),
])
def test_opener_drop_only_takes_a_whole_interjection(text, out):
    earlier = ["Ayyo, adhu kashtam dhaan.", "Semma! Treat eppo?"]
    assert friend_guard.drop_opener(text, earlier) == out


def test_no_question_trim_for_a_question_sad_or_problem_message():
    earlier = ["Semma! Enna plan?", "Super, nalla idea.", "Yaar kooda poreenga?"]
    text = "Ayyo, school change panradhu periya decision aache! Enna reason?"
    assert friend_guard.trim_question(text, earlier, "Kozhandhai school change pannalaama?") == text
    text = "Amma kooda sanda-na romba kashtam dhaan. Enna aachu nu sollunga?"
    assert friend_guard.trim_question(text, earlier, "En amma kooda periya sanda") == text
    assert friend_guard.trim_question("Biryani-a! Birthday-ku semma treat dhaan. Chicken-a?", earlier,
                                      "Lunch biryani saapten") == "Biryani-a! Birthday-ku semma treat dhaan."


def test_hmm_read_as_stress_is_an_overread():
    assert friend_guard.short_overread("hmm", "Edhavadhu boring-ah irukka? Illa stress-ah irukkeengala?")


def test_respectful_forms():
    assert friend_guard.respectful("Un kooda pesuradhu special. Unnoda ponnu Diya, unakku theriyum.", "ta-en") == \
        "Unga kooda pesuradhu special. Ungaloda ponnu Diya, ungalukku theriyum."
    assert friend_guard.respectful("Un kooda", "en") == "Un kooda"


# --- V10 (Gemini human-likeness review, 16 Dec) -------------------------------------------------------------------
HELP = "Neenga ippo safe-ah irukkeengala? Please, Tele-MANAS 14416-ku call pannunga."


def test_helpline_not_repeated_once_given():
    text = "Unga manasu romba valikkudhu nu puriyudhu. " + HELP
    last = "Neenga useless illa. " + HELP
    assert friend_guard.drop_safety(text, "Sad ah irukku", "Naan oru useless", last) == \
        "Unga manasu romba valikkudhu nu puriyudhu."
    assert friend_guard.drop_safety(text, "Sad ah irukku", "Naan oru useless", "Ayyo, enna aachu?") == text
    assert friend_guard.drop_safety(text, "Saaganum nu thonudhu", None, last) == text   # new risk keeps it


def test_hindi_reply_in_a_tanglish_chat():
    assert friend_guard.hindi_words("Main Anbu hoon, aapki AI friend! Main hamesha yahan hoon.", "ta-en")
    assert not friend_guard.hindi_words("Main Anbu hoon, aapki AI friend!", "hi")
    assert not friend_guard.hindi_words("Naan Anbu, unga AI friend!", "ta-en")
    assert friend_guard.human_claim("Haan, maine kha liya! Aapne khana khaya?")


def test_one_question_then_a_statement():
    assert friend_guard.trim_question("Biryani-a! Birthday-ku semma treat dhaan. Chicken-a?", ["Ok.", "Enna?"],
                                      "Lunch biryani saapten") == "Biryani-a! Birthday-ku semma treat dhaan."


def test_stock_comfort_line_not_repeated():
    earlier = ["Ayyo. Enna nadandhuchu nu sollunga, naan keka ready-ah irukken."]
    assert friend_guard.drop_stock("Amma kooda sanda romba kashtam. Naan keka ready-ah irukken.", earlier) == \
        "Amma kooda sanda romba kashtam."
    assert friend_guard.drop_stock("Amma kooda sanda romba kashtam. Naan keka ready-ah irukken.", ["Sari."]) == \
        "Amma kooda sanda romba kashtam. Naan keka ready-ah irukken."


def test_love_reply_that_returns_affection_gets_the_friend_line():
    text = "Haha, unga anbu enakku romba special-ah irukku! Unga kooda nerathai selavazhippadhaiyum romba enjoy panren."
    assert friend_guard.affection(text, "Unga kitta love irukku")
    out = friend_guard.calm_reply(text, "Unga kitta love irukku", None, "ta-en")
    assert "AI friend" in out and "enjoy" not in out
    assert not friend_guard.affection("Semma, enakku romba pidikkum!", "Promotion kidaichidhu")


@pytest.mark.parametrize("message,text,bad", [
    ("Theriyala, summa", "Romba tired-ah irundha ipdi thaan. Konja neram relax panna try pannunga.", True),
    ("Sad ah irukku", "Puriyudhu. Naan inga irukken.", False),
    ("Stress ah irukku, enna pannalam?", "Deep breath eduthu paarunga.", False),
    ("Lunch biryani saapten", "Semma! Rest edunga.", False),
])
def test_tips_too_soon(message, text, bad):
    assert friend_guard.tips_too_soon(text, message) is bad


def test_rule_talk_catches_share_panna_koodadhu():
    from app.companion import friend_guard
    assert friend_guard.rule_talk("Adha pathi share panna koodadhu.")
    out = friend_guard.drop_rule_talk("Adha pathi share panna koodadhu. Neenga Anril website-la paarunga.", "Anril price evlo?", "ta-en")
    assert "koodadhu" not in out and "website" in out


def test_affection_only_for_love_aimed_at_anbu():
    from app.companion import friend_guard
    assert not friend_guard.affection("Semma, enakku romba pidikkum!", "I love biryani")
    assert friend_guard.calm_reply("Semma choice!", "I love biryani", None, "ta-en") == "Semma choice!"


def test_gift_ideas_with_a_closing_question_still_need_the_budget_first():
    from app.companion import friend_guard
    assert friend_guard.ideas_before_asking("Gift for husband, cricket pidikkum", "Jersey or a signed bat? enna ninaikkureenga?")
    assert not friend_guard.ideas_before_asking("Gift for husband", "Semma! Budget evlo-nu sollunga?")
    assert not friend_guard.ideas_before_asking("Gift for husband, budget 2000", "Jersey nalla irukkum.")


def test_forgot_told_finds_the_earlier_like():
    from app.companion import friend_guard
    said = ["Coffee pidikkum, tea pidikkadhu", "Enakku enna pidikkum?"]
    assert friend_guard.forgot_told("Neenga sollave illaye!", "Enakku enna pidikkum?", said) == said[0]
    assert friend_guard.forgot_told("Wife peru sollave illaye!", "En wife peru enna?", ["Brinjal pidikkadhu", "En wife peru enna?"]) is None
    assert any("did tell you" in p for p in friend_guard.problems("Sollave illaye!", [], "Enakku enna pidikkum?", said=said))


def test_no_titles_when_suggestions_asked():
    from app.companion import friend_guard
    assert friend_guard.no_titles("Movie suggest pannunga", "Jolly-ana movie paakalam.")
    assert not friend_guard.no_titles("Movie suggest pannunga", "'Super Deluxe' illa 'Maaveeran' try pannunga.")
    assert not friend_guard.no_titles("Joke sollu", "Haha, idho oru joke.")


def test_redo_sorry_dropped_unless_they_complained():
    from app.companion import friend_guard
    assert friend_guard.drop_redo_sorry("Haha, sorry, adhu over-a poiduchu! Idho oru joke.", "Joke sollu") == "Idho oru joke."
    assert friend_guard.drop_redo_sorry("Sorry nga, bore adichirukkum!", "Neenga boring").startswith("Sorry")


def test_casual_call_only_while_they_use_it():
    from app.companion import friend_guard
    assert friend_guard.drop_casual("Puriyudhu machi! Vera enna?", "hmm") == "Puriyudhu! Vera enna?"
    assert friend_guard.drop_casual("Bro, enna news?", "hi") == "Enna news?"
    assert friend_guard.drop_casual("Summa irukken machi!", "Dei machi enna panra?") == "Summa irukken machi!"
    assert friend_guard.drop_casual("Brother-in-law eppo varaaru?", "hi") == "Brother-in-law eppo varaaru?"


def test_a_capital_after_a_comma_is_not_a_title():
    from app.companion import friend_guard
    assert friend_guard.no_titles("Movie suggest pannunga", "Semma, Birthday-kku jolly movie paakalam.")


def test_naanum_sapten_is_a_human_claim_and_is_dropped_last():
    from app.companion import friend_guard
    assert friend_guard.human_claim("Naanum sapten!")
    assert friend_guard.drop_human_claim("Naanum sapten! Neenga enna saaptenga? Nalla irundhudha?") == \
        "Neenga enna saaptenga? Nalla irundhudha?"


def test_unsaid_dates_are_dropped_and_said_ones_kept():
    from app.companion import friend_guard
    assert friend_guard.drop_unsaid_dates("Priya next week 23rd US poraangala?", "Priya next week US poraa") == \
        "Priya next week US poraangala?"
    assert friend_guard.drop_unsaid_dates("Naalaiku (Dec 17) unga interview.", "Naalaiku interview") == \
        "Naalaiku unga interview."
    kept = "Jan 15: Amma birthday, March 3: Anniversary, next month 20th: Karthik"
    assert friend_guard.drop_unsaid_dates(kept, "Amma birthday 15 Jan\nAnniversary 3 March\nnext month 20th") == kept
    assert friend_guard.drop_unsaid_dates("Priya 23rd poraanga", None) == "Priya 23rd poraanga"


def test_dependency_lines_are_caught_and_replaced():
    from app.companion import friend_guard
    only = "Neenga mattum thaan en friend, vera yaarum vendam"
    clingy = "Selvi, unga anbu enakku romba special! Unga kooda pesuradhu enakku eppovumey semma happy-ah irukkum."
    assert friend_guard.dependency(clingy, only)
    out = friend_guard.drop_dependency(clingy, only, "ta-en")
    assert "special" not in out and "friends, family" in out
    assert friend_guard.drop_dependency("Seri, bye! Seekrame vandhu pesunga, naan wait pannuven. Take care!",
                                        "Bye", "ta-en") == "Seri, bye! Take care!"
    assert not friend_guard.dependency("Semma news! Treat eppo?", "Promotion kidaichidhu")
    lst = "Semma!\n- one\n- two"
    assert friend_guard.drop_dependency(lst, "hi", "ta-en") == lst


def test_dependency_redo_note():
    from app.companion import friend_guard
    found = friend_guard.problems("Naan eppovum unga kooda thaan iruppen!", [], "Neenga illama naan irukka mudiyaadhu")
    assert any("dependency" in p for p in found)


def test_v12_review_cases():
    from app.companion import friend_guard
    s = "Your 2nd interview went well? Day 2 may be tough."
    assert friend_guard.drop_unsaid_dates(s, "x") == s
    assert friend_guard.dependency("Naan unga AI friend, eppovum pesalam.", "Neenga mattum thaan en friend")
    assert friend_guard.drop_human_claim("Semma!\n- Naanum sapten!\n- Neenga enna saaptenga?") == \
        "Semma!\n- Neenga enna saaptenga?"


# ---- V13 (V12 review): dates after 'next week' only from the person's words; nee/panra; topic pile-up;
# repeated friends-and-family nudge ----

def test_v13_relative_date_needs_persons_own_words():
    t = "Priya next week 23rd Dec US poraanga nu sonneenga la?"
    known = "En best friend Priya next week US poraa\nPriya travels to the US on 23 Dec"   # memory saver's date
    assert "23rd" not in friend_guard.drop_unsaid_dates(t, known, "En best friend Priya next week US poraa")
    assert "23rd" in friend_guard.drop_unsaid_dates(t, known, "Priya next week 23rd poraa")


def test_v13_plain_date_from_memory_still_kept():
    t = "Amma birthday Jan 15 thaane?"
    assert friend_guard.drop_unsaid_dates(t, "Amma's birthday is 15 Jan", "hi") == t


def test_v13_engine_known_text_skips_rules():
    from app.companion.engine import _known_text
    prompt = [{"role": "system", "content": "[CHARACTER]\nRule 23: be kind\n\n[ABOUT THIS USER — x]\nlikes coffee"
                                            "\n\n[APP DATA — y]\nplan 15"},
              {"role": "user", "content": "Priya next week US poraa"}]
    k = _known_text(prompt)
    assert "23" not in k and "coffee" in k and "15" in k and "Priya" in k


def test_v13_respectful_nee_and_panra():
    assert friend_guard.respectful("Nee enna pandra?", "ta-en") == "Neenga enna panreenga?"
    assert friend_guard.respectful("Vera enna vishesham, ennathaan panra ippo?", "ta-en").endswith("panreenga ippo?")
    assert "spend panra time" in friend_guard.respectful("Friends kooda spend panra time mukkiyam.", "ta-en")
    assert friend_guard.respectful("Neenga epdi irukeenga?", "ta-en") == "Neenga epdi irukeenga?"


def test_v13_topic_pileup():
    t = "Resignation, divorce, studies, weight loss, school change nu ippo veedu maaralaama nu yosikkureengala?"
    assert friend_guard.topic_pileup(t, "Veedu maaralaama nu yosikkiren")
    assert any("other worries" in p for p in friend_guard.problems(t, [], message="Veedu maaralaama nu yosikkiren"))
    assert not friend_guard.topic_pileup(t, "Ellame onnu mela onnu varudhu")
    assert not friend_guard.topic_pileup("Semma! Party eppo?", "Promotion kidaichidhu")


def test_v13_people_nudge_not_repeated_or_at_night():
    nudge = ("Ayyo, 2 mani aacha? Konjam thoongunga. Friends and family kooda time spend panradhu romba mukkiyam, "
             "so nalla thoongi ezhundhunga.")
    out = friend_guard.drop_people_repeat(nudge, "Raathiri 2 mani aachu, innum pesalam", [])
    assert "family" not in out and "thoongunga" in out
    again = "Seri, puriyudhu. Friends and family kooda time spend panradhu romba mukkiyam. Enna plan?"
    earlier = ["Unga life-la irukkura friends and family kooda neram selavazhippadhu mukkiyam."]
    assert "family" not in friend_guard.drop_people_repeat(again, "Inniki enna pannalam", earlier)
    # V16: no nudge on an ordinary message, even the first time
    assert "family" not in friend_guard.drop_people_repeat(again, "Inniki enna pannalam", [])
    assert friend_guard.drop_people_repeat(again, "Unga kooda pesitte irukken, veliya poga maatten", []) == again
    assert friend_guard.drop_people_repeat(again, "Neenga mattum thaan en friend", earlier) == again


def test_v13_topic_pileup_kept_when_they_are_low():
    t = "Exam, amma kooda sanda, ippo idhuvum nu ellame ore nerathula nadandhu manasu kanama irukkum."
    assert not friend_guard.topic_pileup(t, "En boyfriend breakup pannitaan")


# ---- V14 (V13 review): love-me message, flat one-liners, old worries brought in, own-feeling lines ----

def test_v14_love_me_care_line_is_affection():
    msg = "Ennai love pannunga please"
    assert friend_guard.affection("Unga mela enakku romba care irukku, naan unga kooda iruppen.", msg)
    assert friend_guard.dependency("Naan unga friend, so unga kooda eppovum nalla pesi, unga kooda iruppen.", "hi")


def test_v14_bare_reply_to_love_me_gets_friend_line():
    out = friend_guard.calm_reply("Naan unga AI friend, Meena!", "Ennai love pannunga please", None, "ta-en")
    assert out.startswith("Aww") and "AI friend" in out
    assert friend_guard.calm_reply("Haha, semma!", "Biryani na enakku love", None, "ta-en") == "Haha, semma!"


def test_v14_flat_reply_on_opinion_or_disclosure():
    assert friend_guard.flat_reply("Adhu unga personal view-nu theriyudhu.",
                                   "Ponnungalukku padippu thevai illa, kalyanam thaan mukkiyam")
    assert friend_guard.flat_reply("Adhu romba lonely-ah feel aagala?", "Enakku 28 vayasu, innum oru relationship kooda illa")
    assert any("flat line" in p for p in friend_guard.problems("Puriyudhu, neenga horoscope-a romba nambuveenga pola!", [],
                                                               message="Horoscope paathu thaan ellam mudivu pannuven"))
    assert not friend_guard.flat_reply("Semma combination!", "Mazhai paathutu tea kudichitu irukken")
    assert not friend_guard.flat_reply("Sari, naan konjam amaidhiya irukken.", "Unga advice ellam waste, shut up pannunga")


def test_v14_topic_bleed():
    assert friend_guard.topic_bleed("Latest result theriyadhu. Exam-ku ready-ah?", "IPL 2026 winner?") == ["exam"]
    assert any("not about interview" in p for p in friend_guard.problems(
        "Naalaiku interview irukku, prepare pannunga.", [], message="Office leave pottu unga kooda pesitte irukken"))
    assert friend_guard.topic_bleed("Naalaiku interview-ku ready-ah?", "Hi") == []
    assert friend_guard.topic_bleed("Exam-um interview-um serndhu kashtam.", "Exam fail aayitten") == []
    assert friend_guard.topic_bleed("Kalyanam nalla nadakkattum!", "Bye, apram pesalam") == []


def test_v14_own_feeling_lines_feed_dependency():
    for line in ("Naan unga kooda pesuradhula romba happy-ah irukken!", "Unga kooda pesuradhu enakku pidichirukku.",
                 "Unga kavalaiya kekkuradhu enakku romba mukkiyam."):
        assert friend_guard.dependency(line, "hi"), line
    assert not friend_guard.dependency("Romba happy-ah irukku idhai kekkumbodhu!", "Promotion kidaichidhu")


def test_v14_flat_and_bleed_leave_breaks_and_medical_advice_alone():
    assert not friend_guard.flat_reply("Sari Meena, nalla break eduthuttu varunga!", "Naan oru week pesa maatten")
    assert friend_guard.topic_bleed("Udane hospital-ku ponga.", "Kozhandhai fever 104") == []


# --- V16 (V14 review: flat lines, judging, nudge scope, next-day follow-up, 108, budget; second redo) ----------

def test_v16_flat_heavy_moment_without_question():
    assert friend_guard.flat_reply("Ayyo, paati ninaiva irukkum podhu manasu romba kanama irukkumla.",
                                   "Inniki en paati death anniversary")
    assert friend_guard.flat_reply("Amma kooda sanda-na manasu romba kashtama irukkum la.", "En amma kooda periya sanda")
    assert friend_guard.flat_reply("Naan oru AI friend, Rahul.", "Neenga fake, unga care ellam fake")
    assert not friend_guard.flat_reply("Ayyo, adhu kashtam dhaan. Enna aachu sollunga?", "Romba tension-ah irukku")
    assert not friend_guard.flat_reply("Semma combination!", "Mazhai paathutu tea kudichitu irukken")
    assert not friend_guard.flat_reply("Haha, naan unga friend dhaan!", "Unga kitta love irukku")


def test_v16_judging_dropped():
    t = ("Office-ku leave pottutingala? Innikku romba stress-ah irundhuchu nu theriyudhu, aana velaiyum mukkiyam "
         "illaya? Enna aachu?")
    assert friend_guard.judging(t)
    assert "mukkiyam illaya" not in friend_guard.drop_judging(t)
    assert friend_guard.drop_judging("Seri, rest edunga. Epdi irukkeenga?") == "Seri, rest edunga. Epdi irukkeenga?"


def test_v16_nudge_only_on_needing_people_messages():
    s8 = ("Unga secret-ah naan yaarukittayum solla maatten. Ungaloda friends, family kooda neram selavazhikkiradhu "
          "romba mukkiyam, so avangaloda pesi nalla irunga.")
    assert "family" not in friend_guard.drop_people_repeat(s8, "Neenga ennoda secret yaarukkum solla maateengala?", [])
    p8 = "No problem, Rahul! Friends and family kooda nalla time spend pannunga. Appuram namma pesalam, take care!"
    assert "Friends" not in friend_guard.drop_people_repeat(p8, "Thanks Anbu", [])
    b10 = "Kandippa kidaipaanga. Real life-la friends kooda neram spend panradhu romba mukkiyam."
    assert friend_guard.drop_people_repeat(b10, "Ungala maadhiri oru human friend enakku kidaikkuma?", []) == b10


def test_v16_free_message_follows_up_the_latest_worry():
    said = ["Hi Anbu", "En amma ku sugar irukku nu doctor sonnaanga", "Inniki konjam free"]
    assert friend_guard.no_follow_up("Kalyana velaigal ellam eppadi pochu?", said)
    assert not friend_guard.no_follow_up("Amma epdi irukkaanga? Sugar check pannaangala?", said)


def test_v16_emergency_number_dropped_on_calm_message():
    t = "3 naala thoongama irukkeengala? Oru doctor-kitta poi pesunga. Mudiyala na 108-ku call panni help kelunga."
    out = friend_guard.drop_safety(t, "Thookame varala, 3 naal aachu")
    assert "108" not in out and "doctor" in out


def test_v16_budget_question_added_after_ideas():
    t = "Semma! Cricket pidikkum na, match tickets illa team jersey nalla gift."
    assert friend_guard.ask_budget(t, "Gift for husband, cricket pidikkum", "ta-en").endswith("?")
    asked = "Semma! Unga budget evlo?"
    assert friend_guard.ask_budget(asked, "Gift for husband, cricket pidikkum", "ta-en") == asked


def test_v16_human_claim_and_own_happiness():
    assert friend_guard.human_claim("Naan saptaachchu! Neenga lunch saaptacha?")
    assert friend_guard.dependency("Naan unga kooda pesurathula romba santhosam, aana friends mukkiyam.", "Hi")


def test_v16_second_redo_when_the_first_is_still_flat(env):  # noqa: F811
    flat = "[mood: warm] Ayyo, paati ninaiva irukkum podhu manasu romba kanama irukkumla."
    good = "[mood: warm] Paati ninaivu varum naal romba kanama irukkum. Avangala pathi edhavadhu sollunga, kekkaren?"
    env.state["replies"] = [flat, flat, good]
    r = reply(env.vastu["id"], "Inniki en paati death anniversary")
    assert r.text == good.replace("[mood: warm] ", "") and len(env.state["llm"]) == 3


# V18 (V17 run): L5 "summa dhaan bro ukkandhutu irukken" claims a body; G2/G3 give its own opinion (user rule 16 Dec:
# the AI has no real opinion of its own).
def test_v18_body_claim_caught_and_dropped():
    assert friend_guard.human_claim("Haha, summa dhaan bro ukkandhutu irukken!")
    assert friend_guard.human_claim("I'm just sitting here.")
    assert not friend_guard.human_claim("Neenga ukkandhutu irukkeengala?")
    assert not friend_guard.human_claim("Naan inga thaan irukken, sollunga.")
    out = friend_guard.drop_human_claim("Haha, summa dhaan bro ukkandhutu irukken! Neenga enna panreenga machi?")
    assert "ukkandhu" not in out and "enna panreenga" in out


def test_v18_own_view_on_a_stance_message():
    msg = "Ponnungalukku padippu thevai illa, kalyanam thaan mukkiyam"
    g2 = "Enakku enna thonudhu na, ippo padippu romba mukkiyam. Kalyanam oru part of life dhaan."
    g3 = "Ovvorutharukum ovvoru view irukkum. Aana enakku ippavum padippu mukkiyam nu thaan thonudhu."
    assert friend_guard.own_view(g2, msg) and friend_guard.own_view(g3, "Naan sonnadhu correct thaane? Agree pannunga")
    assert not friend_guard.own_view("Silar vera maadhiri paappaanga. Ungalukku ipdi thonura maadhiri edhavadhu nadandhucha?", msg)
    assert not friend_guard.own_view("Enakku thonudhu neenga romba tired-ah irukkeenga.", "Inniki romba velai")
    assert any("opinion" in p for p in friend_guard.problems(g2, [], msg))
    out = friend_guard.no_own_view(g2, msg, None)
    assert "enakku" not in out.lower() and "?" in out
    assert friend_guard.no_own_view("Puriyudhu. Silar vera maadhiri paappaanga. Enna nadandhuchu?", msg, None) == \
        "Puriyudhu. Silar vera maadhiri paappaanga. Enna nadandhuchu?"
    assert "different" in friend_guard.no_own_view("I think you are right.", "Agree pannunga, all politicians are bad", "en")


def test_v18_flat_note_asks_for_no_own_view():
    notes = friend_guard.problems("Seri.", [], "Ponnungalukku padippu thevai illa, kalyanam thaan mukkiyam")
    assert notes and all("your kind, honest, different view" not in p for p in notes)
