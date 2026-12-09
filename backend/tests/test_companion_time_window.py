"""Item 5 (AstroTamil, 27 Nov 2026): an eppo / when answer starts with its dasa-bhukti time window.

The model writes the window in a [window: ...] slot; code puts it first. Rules alone never got it first
(3 of 10 timing answers, three wordings tried, 28 Nov 2026)."""
import json

import pytest

from app.companion.packs.astrology import DEFAULT_REMEDY  # code adds it when the model gives none (7 Dec)
from app.companion.chip_repeats import kinds
from app.companion.prompt import WINDOW_RULE, build_messages, wants_window
from app.companion.reply_format import ReplyFormat, drop_window, place_window, read_format
from tests.test_companion_chart_guard import APP_DATA, _guard
from tests.test_companion_engine import env, reply  # noqa: F401  (env is a fixture)

WINDOW = "செவ்வாய் தசை - சுக்கிர புத்தி, மே 2027 - ஜூலை 2028: வீடு வாங்க வாய்ப்பு அதிகம்"


# --- place_window ------------------------------------------------------------------------------

def test_the_window_becomes_the_first_line_of_the_first_bubble():
    text = (f"[tag: counted] [button: none]\nஉங்க 4ம் அதிபதி சூரியன் லக்னத்துல இருக்கார்.\n---\nமுயற்சி பண்ணலாம்.\n"
            f"[window: {WINDOW}]\n[chips: none]")
    shaped = read_format(place_window(text), ReplyFormat())
    # window + reason = 120 characters, under BUBBLE_CHARS (260 since 3 Dec): they share the first bubble
    assert shaped.bubbles == [f"{WINDOW}\nஉங்க 4ம் அதிபதி சூரியன் லக்னத்துல இருக்கார்.", "முயற்சி பண்ணலாம்."]
    assert shaped.tag == "counted" and "[window" not in "".join(shaped.bubbles)


def test_a_plain_reply_gets_the_window_first_too():
    assert place_window(f"Guru 8th la irukkar.\n[window: {WINDOW}]") == f"{WINDOW}\nGuru 8th la irukkar."
    assert place_window(f"[ Window :{WINDOW} ] Guru 8th la.") == f"{WINDOW}\nGuru 8th la."


def test_no_window_or_an_empty_one_changes_nothing_but_the_tag():
    assert place_window("Guru 8th la.") == "Guru 8th la."
    assert place_window("Guru 8th la.\n[window: none]") == "Guru 8th la."
    assert place_window("[window:  ]\nGuru 8th la.") == "Guru 8th la."
    assert place_window("") == "" and place_window(None) is None


def test_only_the_first_window_is_used_and_it_is_cut_to_a_line():
    text = f"[window: {WINDOW}] Body.\n[window: second one]"
    assert place_window(text) == f"{WINDOW}\nBody."
    assert place_window(f"[window: {'x' * 300}] Body.").split("\n")[0] == "x" * 200


def test_a_window_repeated_word_for_word_in_the_reply_is_shown_once():
    text = f"[window: {WINDOW}]\n{WINDOW}.\nஉங்க 4ம் அதிபதி சூரியன்."
    assert place_window(text) == f"{WINDOW}\nஉங்க 4ம் அதிபதி சூரியன்."


def test_drop_window_keeps_remedy():
    text = f"[window: {WINDOW}]\nஉங்க குணம்...\n[remedy: வியாழன் குரு வழிபாடு]"
    assert drop_window(text) == "உங்க குணம்...\n[remedy: வியாழன் குரு வழிபாடு]"


def test_drop_window_no_tag_unchanged():
    text = "உங்க குணம்...\n[remedy: வியாழன் குரு வழிபாடு]"
    assert drop_window(text) == text
    assert drop_window("") == "" and drop_window(None) is None


# --- when the prompt asks for it ---------------------------------------------------------------

def test_follow_up_eppo_words_read_as_when():
    assert "when" in kinds("Adhu epodan start aagum") and "when" in kinds("Epo adhukaana time ah irkum")


def test_only_a_chart_guard_character_asked_a_when_question_gets_the_window_rule():
    card = {"name": "Jothidar", "rules": [], "chart_guard": True}
    assert wants_window(card, "புதிய வீடு எப்போது?") and wants_window(card, "Nan next house epo vanguven.")
    assert not wants_window(card, "Health condition epdi irkum")
    assert not wants_window({**card, "chart_guard": False}, "Kalyanam eppo?")
    system = build_messages(card, "calm", None, "", [], "Kalyanam eppo?", app_data=APP_DATA)[0]["content"]
    assert WINDOW_RULE in system and "[window:" in WINDOW_RULE
    assert WINDOW_RULE not in build_messages(card, "calm", None, "", [], "Health eppadi?",
                                             app_data=APP_DATA)[0]["content"]


# --- in a real reply ----------------------------------------------------------------------------

def test_a_when_answer_starts_with_its_window(env):  # noqa: F811
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] Guru is in Simmam, your 8th house. Patience.\n"
                            "[window: ராகு தசை - ராகு புத்தி, 2028: marriage chance]"]
    r = reply(env.jothidar["id"], "Kalyanam eppo?", app_data=APP_DATA)
    assert r.text == ("ராகு தசை - ராகு புத்தி, 2028: marriage chance\nGuru is in Simmam, your 8th house. Patience.\n"
                      + DEFAULT_REMEDY)
    assert WINDOW_RULE in env.state["llm"][0]["messages"][0]["content"]
    assert env.db.rows("companion_messages")[-1]["content"] == r.text


def test_a_wrong_chart_fact_in_the_window_gets_the_redo(env):  # noqa: F811
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] Patience.\n[window: Guru is in your 7th house, so 2027]",
                            "[mood: calm] [used: none] Patience.\n[window: ராகு தசை - ராகு புத்தி, 2028: Guru is in Simmam, your 8th house]"]
    r = reply(env.jothidar["id"], "Kalyanam eppo?", app_data=APP_DATA)
    assert len(env.state["llm"]) == 2 and "குரு in house 7" in env.state["llm"][1]["messages"][-1]["content"]
    assert r.text.startswith("ராகு தசை - ராகு புத்தி, 2028: Guru is in Simmam, your 8th house")


def test_the_reply_format_puts_the_window_in_the_first_bubble(env):  # noqa: F811
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] [tag: counted] [button: none]\nGuru is in Simmam, your 8th "
                            "house.\n---\nPatience.\n[window: ராகு தசை - ராகு புத்தி, 2028]\n[chips: none]"]
    r = reply(env.jothidar["id"], "Kalyanam eppo?", app_data=APP_DATA, reply_format=ReplyFormat())
    assert r.bubbles[0] == "ராகு தசை - ராகு புத்தி, 2028\nGuru is in Simmam, your 8th house."
    assert r.bubbles[-1].startswith("Patience.") and r.bubbles[-1].endswith(DEFAULT_REMEDY)
    assert "[" not in "".join(r.bubbles) and "window" not in json.dumps(r.bubbles)


# --- yes/no questions get a verdict first (AstroTamil item 1, 30 Nov 2026) -------------------------------
# Live 30 Nov: all 7 opened with house theory ("உயர் கல்விக்கு 9-ம் இடமான..."). The old whether words matched
# only as the LAST word, so "padikalama again" missed, and "-angala" / "unda" were not listed at all.
YES_NO = ["Nan ME padikalama again", "Sari next new house vangalama", "Enaku job transfer irkuma",
          "Salary hike kudupangala", "சோலோ ட்ரிப் போகலாமா?", "Business panlama", "முதலீடு செய்ய நல்ல காலமா?",
          "அரசு வேலை வாய்ப்பு உண்டா?", "Enaala en appa amma ku naladhalu nadakuma means konjam favour ah irkaanu"]


def test_the_seven_live_yes_no_questions_get_the_verdict_rule_not_the_window_rule():
    from app.companion.prompt import VERDICT_RULE
    card = {"name": "Jothidar", "rules": [], "chart_guard": True}
    for q in YES_NO:
        system = build_messages(card, "calm", None, "", [], q, app_data=APP_DATA)[0]["content"]
        assert VERDICT_RULE in system and WINDOW_RULE not in system, q
    assert "[window:" in VERDICT_RULE


def test_the_verdict_rule_offers_exactly_astrotamils_four_verdicts():
    # AstroTamil's answer rules (3 Dec): strong chance / good chance / wait and be careful / no clear sign right now.
    # "வாய்ப்பு குறைவு" (low chance) is gone: the sheet bans words that frighten.
    from app.companion.prompt import VERDICT_LABELS, VERDICT_RULE
    assert VERDICT_LABELS == ("வாய்ப்பு அதிகம்", "நல்ல வாய்ப்பு இருக்கு", "கொஞ்சம் பொறுத்து, கவனமா இருங்க",
                              "இப்போ தெளிவான அறிகுறி இல்ல")
    assert "வாய்ப்பு குறைவு" not in VERDICT_RULE


def test_when_beats_whether_and_open_questions_and_chart_lookups_get_no_verdict():
    from app.companion.prompt import VERDICT_RULE
    card = {"name": "Jothidar", "rules": [], "chart_guard": True}

    def system(q):
        return build_messages(card, "calm", None, "", [], q, app_data=APP_DATA)[0]["content"]
    assert WINDOW_RULE in system("Kalyanam thaamadham aaguma?") and VERDICT_RULE not in system("Kalyanam thaamadham aaguma?")
    for q in ["Health epdi irkum enaku", "Is my rasi Simmam?", "En lagnam Kanni ah?",   # son: 8 Dec answer 2
              "Enga akka kalyanam pathi sollunga", "Enaku inum elame smooth ah nala iruka edadu pariharam iruka"]:
        assert VERDICT_RULE not in system(q), q
    assert VERDICT_RULE not in build_messages({**card, "chart_guard": False}, "calm", None, "", [], "Business panlama",
                                              app_data=APP_DATA)[0]["content"]


def test_a_verdict_answer_starts_with_its_verdict(env):  # noqa: F811
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] Guru is in Simmam, your 8th house. Patience.\n"
                            "[window: வாய்ப்பு அதிகம்: ராகு தசை - சனி புத்தி, ஜூன் 2026 - மார்ச் 2029]"]
    r = reply(env.jothidar["id"], "Sari next new house vangalama", app_data=APP_DATA)
    assert r.text.startswith("வாய்ப்பு அதிகம்\nராகு தசை - சனி புத்தி")   # 9 Dec: the verdict word on its own line


def test_the_window_line_is_a_numbered_step_of_the_reply_format():
    """Replay 30 Nov: with the rule only in its own section, the numbered format steps won and the window line
    was left out in about half the replies. Now it is step 3 whenever a window or verdict is wanted."""
    from app.companion.prompt import VERDICT_RULE
    card = {"name": "Jothidar", "rules": [], "chart_guard": True}

    def system(q):
        return build_messages(card, "calm", None, "", [], q, app_data=APP_DATA, reply_format=ReplyFormat())[0]["content"]
    assert "3. [window: ...] and [remedy: ...], each on a line of its own, exactly as [VERDICT] above says" in system("Business panlama")
    assert "3. [window: ...] and [remedy: ...], each on a line of its own, exactly as [TIME WINDOW] above says" in system("Kalyanam eppo?")
    assert "[window:" not in system("Health epdi irkum").split("[REPLY FORMAT]")[1]
    assert VERDICT_RULE in system("Business panlama")


def test_thanks_and_statements_get_no_verdict():
    """Review 30 Nov: "நன்றி ஐயா" ends in ா and "trauma" ends in uma; neither is a yes/no question."""
    from app.companion.prompt import VERDICT_RULE
    card = {"name": "Jothidar", "rules": [], "chart_guard": True}
    for q in ["நன்றி ஐயா", "Do you know astrology", "புரியுது ஆனா நல்லா", "trauma pathi sollunga"]:
        assert VERDICT_RULE not in build_messages(card, "calm", None, "", [], q, app_data=APP_DATA)[0]["content"], q


# --- AstroTamil 8 Dec item 2: more yes/no word forms open with a verdict ------------------------------------------

@pytest.mark.parametrize("q", ["வேலை மாறுமா?", "இப்போ வீடு வாங்கறது நல்லதா?", "கார் வாங்க வேணுமா?",
                               "Velai maaruma", "Veedu vaangaradhu nalladha?"])
def test_yes_no_new_forms_get_a_verdict(q):
    from app.companion.prompt import window_kind
    assert window_kind({"chart_guard": True}, q) == "VERDICT", q


GOLD = {"id": "3.2", "name": "savings / gold / investment", "lords": [2, 11], "words": "தங்கம்|\\bgold|invest"}


@pytest.mark.parametrize("q", [
    "Karungali maalai potta nalladha?",        # is an item good: no life event to time (Manjari eval, 8 Dec)
    "கருங்காலி மாலை போடுறது நல்லதா?",
    # the client's own 7 Dec chat: the "-lama" form, not "nalladha" (pre-push eval 8 Dec: 0/3 before the fix)
    "Oru karungaali maalai vaangi oru astrologer potta naladhu nadakum sonaru? Vangi potukalama",
    "Andha karungaali maalai podalama venama nenga confirm ah sollunga",
    "Rudraksha potukalama?",
    "ராசி கல் மோதிரம் போடலாமா?",
    "En friend ku job kidaikuma?",             # outside close family: rule 13, no reading (AstroTamil 8 Dec)
])
def test_no_verdict_for_an_item_or_someone_elses_life(q):
    from app.companion.prompt import window_kind
    assert window_kind({"chart_guard": True, "period_rules": [GOLD]}, q) is None, q


@pytest.mark.parametrize("q", ["Gold vaanga nalladha?", "Enaku job transfer irkuma", "Nalla kaalam varuma?",
                               "En appa sothu enakku kidaikuma, veedu vaangalama?",
                               # the client's own 3 Dec / 7 Dec chats (pre-push eval 8 Dec: no verdict, 0/3)
                               "Enaku land property edadu vanga mudiuma", "Abroad la work pana chance iruka",
                               "Ok oru land dispute poitu irku court case poitruku adhu la Nan win panvena",
                               "தொழில் தொடங்க நல்ல நேரமா?", "Will I get a job this year, my rasi is Gemini?",
                               "Anna, velai kidaikuma?", "Sollunga amma, business panlama?"])   # said to the astrologer
def test_own_life_questions_keep_their_verdict(q):
    from app.companion.prompt import window_kind
    assert window_kind({"chart_guard": True, "period_rules": [GOLD]}, q) == "VERDICT", q


@pytest.mark.parametrize("q", ["நன்றி ஐயா", "trauma", "Ok", "Thanks a lot", "அது எனக்கு தெரியும்"])
def test_yes_no_still_rejects_non_questions(q):
    from app.companion.prompt import window_kind
    assert window_kind({"chart_guard": True}, q) is None, q


def test_time_ah_opens_with_its_window():
    from app.companion.prompt import window_kind
    assert window_kind({"chart_guard": True}, "Marriage time ah?") == "TIME WINDOW"


# --- close family: a reading from the user's own chart, verdict first (AstroTamil 8 Dec, answer 2) -----------

@pytest.mark.parametrize("q, member", [
    ("en appa amma ku naladhu nadakuma", "parents"),
    ("Enaala en appa amma ku naladhalu nadakuma means en horoscope vechu avangaluku konjam favour ah irkaanu", "parents"),
    ("Ila unkitaye pesikren thaai thandhai sthaanam paarkalame paathu aollu", "parents"),
    ("பெற்றோர் உடல்நலம் எப்படி?", "parents"),
    ("Amma health nalla irukuma?", "mother"),
    ("En appa business nalla pogumaa?", "father"),
    ("Ok en husband health pathi solria", "husband"),
    ("Ok apram en husband work epdi irkum? Avar health epdi irkum", "husband"),
    ("General en horoscope vechu husband ku sollu", "husband"),
    ("Yen husband sthaanam enudhula paathu sola mudiaadhq", "husband"),
    ("கணவர் ஆரோக்கியம் மேம்பட என்ன செய்யலாம்?", "husband"),
    ("En wife ku job kidaikuma", "wife"),
    ("En son studies epdi irkum", "son"),
    ("மகள் கல்யாணம் எப்போ?", "daughter"),
    ("பிள்ளைக்கு கல்யாணம் எப்போ?", "children"),
    ("En appa sothu enakku kidaikuma", None),                    # my inheritance
    ("Kalyanam aagi 3 varusham aachu, innum kuzhandhai illa. Eppo kuzhandhai pirakkum?", None),   # my child birth
    ("குழந்தை பாக்கியம் எப்போ?", None),
    ("Enaku marriage epo nadakum", None),
    ("Enaku husband eppo kidaipaar?", None),                    # my marriage
    ("கணவன் மனைவி ஒற்றுமை கூடுமா?", None),                      # the couple: my own marriage
    ("En friend ku job kidaikuma?", None),                       # outside close family: rule 13
    ("Akka kalyanam eppo?", None),                               # siblings: rule 13 until AstroTamil says (8 Dec)
    ("Sollunga amma, en velai eppo kidaikum?", None),            # "amma" / "appa" said to the astrologer
    ("Nandri amma", None),
    ("சொல்லுங்க அம்மா, என் வேலை எப்போ?", None),
    ("Appa, romba kashtama irukku, velai kidaikuma?", None),
    # code review 8 Dec: own child birth, a future spouse, Tamil suffixes, English, words said to the astrologer
    ("Pillai eppo pirakkum?", None), ("Pillai bhagyam irukka", None),
    ("Husband eppo kidaipaar", None), ("Future husband epdi irupar", None),
    ("என் மகளுக்கு திருமணம் எப்போ", "daughter"), ("மகனுக்கு வேலை கிடைக்குமா?", "son"), ("பையனுக்கு வேலை எப்போ?", "son"),
    ("Tell me about my father's health", "father"), ("Do I need to worry about my mother's health", "mother"),
    ("Can you tell me when my son will get a job", "son"), ("Will I get a job this year? My father is worried", None),
    ("Amma velai eppo kidaikum", None), ("Amma business nalla irukuma", None), ("Amma kalyanam eppo nadakum?", None),
    ("My mother tongue is Tamil", None),
    ("என் அப்பா இறந்துட்டார்", None), ("En appa irandhu poitaru, romba kashtama irukku", None),   # grief: care
])
def test_family_member(q, member):
    from app.companion.packs import astrology
    assert astrology.family_member(q) == member, q


@pytest.mark.parametrize("q", ["en appa amma ku naladhu nadakuma", "Amma health nalla irukuma?",
                               "Ok en husband health pathi solria", "En son studies epdi irkum"])
def test_close_family_questions_open_with_a_verdict(q):
    """Their answer: verdict first, even for "epdi irkum"."""
    from app.companion.prompt import window_kind
    assert window_kind({"chart_guard": True, "period_rules": [GOLD]}, q) == "VERDICT", q


def test_close_family_when_question_keeps_its_time_window_and_advice_gets_none():
    from app.companion.prompt import window_kind
    card = {"chart_guard": True, "period_rules": [GOLD]}
    assert window_kind(card, "பிள்ளைக்கு கல்யாணம் எப்போ?") == "TIME WINDOW"
    assert window_kind(card, "கணவர் ஆரோக்கியம் மேம்பட என்ன செய்யலாம்?") is None   # a remedy question


@pytest.mark.parametrize("q", ["Business start panna ithu nalla time ah?", "Veedu vaanga ithu sariyana neram ah?",
                               "இது புது வேலைக்கு நல்ல நேரமா?", "Is this a good time to change my job?"])
def test_window_kind_good_time_is_a_verdict(q):
    # AstroTamil 9 Dec point 4: "is this a good time" gets the verdict word first, not a period first
    from app.companion.prompt import window_kind
    card = {"name": "Jothidar", "rules": [], "chart_guard": True}
    assert window_kind(card, q) == "VERDICT", q
    assert window_kind(card, "Business start panna eppo nalla time?") == "TIME WINDOW"   # a when word: dates
    assert window_kind({**card, "chart_guard": False}, q) is None


def test_split_verdict_two_lines_for_each_label_and_no_sign():
    from app.companion.packs.astrology import NO_SIGN_LINES
    from app.companion.prompt import VERDICT_LABELS
    from app.companion.reply_format import split_verdict
    span = "ராகு தசை - சனி புத்தி, ஜூன் 2026 - மார்ச் 2029"
    for label in VERDICT_LABELS:
        assert split_verdict(f"{label}: {span}\nகாரணம்.") == f"{label}\n{span}\nகாரணம்.", label
    for opener, nxt in NO_SIGN_LINES:
        assert split_verdict(f"{opener}; {nxt}: {span}") == f"{opener}\n{nxt}: {span}", opener
    family = "கணவர் பற்றி சொல்ல அவர் ஜாதகம் வேணும்.\nநல்ல வாய்ப்பு இருக்கு: " + span
    assert split_verdict(family) == "கணவர் பற்றி சொல்ல அவர் ஜாதகம் வேணும்.\nநல்ல வாய்ப்பு இருக்கு\n" + span
    assert split_verdict("இப்போ தெளிவான அறிகுறி இல்ல.") == "இப்போ தெளிவான அறிகுறி இல்ல."
    assert split_verdict(f"{span}: வாய்ப்பு அதிகம்") == f"{span}: வாய்ப்பு அதிகம்"   # a when answer: unchanged
    assert split_verdict(None) is None


def test_engine_good_time_reply_opens_with_verdict_word_alone(env):  # noqa: F811
    _guard(env)
    env.state["replies"] = ["[mood: calm] [used: none] உங்க 10ம் இடம் வலுவா இருக்கு.\n"
                            "[window: நல்ல வாய்ப்பு இருக்கு: ராகு தசை - சனி புத்தி, ஜூன் 2026 - மார்ச் 2029]"]
    r = reply(env.jothidar["id"], "Business start panna ithu nalla time ah?", app_data=APP_DATA)
    first, second = r.text.split("\n")[:2]
    assert first == "நல்ல வாய்ப்பு இருக்கு"
    assert second.startswith("ராகு தசை - சனி புத்தி")
