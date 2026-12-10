"""Sensitive questions: no verdict, only the married-life reading, and code's close line (AstroTamil 9 Dec, point 3)."""
import pytest

from app.companion.packs import astrology
from app.companion.reply_format import ReplyFormat
from tests.test_companion_chart_guard import APP_DATA
from tests.test_companion_engine import _mock_rewrite, env, reply  # noqa: F401  (env is a fixture)

MARRIED = {"marital_status": {"value": "married", "quote": "Marriage aagi 11 years aachu",
                              "at": "2026-12-03T10:00:00+00:00", "how": "stated"}}
DIVORCED = {**MARRIED, "earlier_marriage_ended": {"value": "yes", "quote": "divorce aagi 2 varusham",
                                                  "at": "2026-12-03T10:00:00+00:00", "how": "stated"}}


@pytest.mark.parametrize("q, facts, kind", [
    ("Enaku rendavadhu kalyanam nadakuma?", MARRIED, "second_marriage"),
    ("Second marriage epo nadakkum?", MARRIED, "second_marriage"),
    ("எனக்கு இரண்டாவது திருமணம் நடக்குமா?", MARRIED, "second_marriage"),
    ("En husband kooda divorce pannalama?", MARRIED, "divorce"),
    ("Naan en wife-a vittu pirinju poidalama?", MARRIED, "divorce"),
    ("விவாகரத்து பண்ணலாமா?", {}, "divorce"),
    ("En husband ku vera ponnu kooda affair irukka?", MARRIED, "affair"),
    ("என் கணவருக்கு கள்ளக்காதல் இருக்கா?", MARRIED, "affair"),
    ("En akka divorce case epdi mudiyum?", MARRIED, None),          # a sister's divorce: not theirs
    ("En friend ku affair irukku, enna pannalam?", MARRIED, None),  # a friend's life: rule 13 handles it
    ("Kalyanam eppo nadakkum?", {}, None),
    ("Second marriage epo nadakkum?", {}, None),                    # not known to be married
])
def test_sensitive_kind_second_marriage_divorce_affair_and_not_a_sisters_divorce(q, facts, kind):
    assert astrology.sensitive_kind(q, facts) == kind, q


def test_past_divorce_remarriage_question_is_not_sensitive():
    assert astrology.sensitive_kind("Divorce aagi 2 varusham aachu, marupadiyum kalyanam nadakuma?", {}) is None
    assert astrology.sensitive_kind("Second marriage epo nadakkum?", DIVORCED) is None


def _married_jothidar(env, monkeypatch):  # noqa: F811
    from tests.test_companion_chart_guard import _guard
    _guard(env)
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["language"] = "ta"
    env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213", chat_facts=dict(MARRIED))
    _mock_rewrite(monkeypatch, [
        {"fact": "earlier_marriage_ended", "value": "yes", "quote": "rendavadhu kalyanam", "how": "assumed"}])


DRAFT = ("[mood: calm] [used: none] [tag: counted] [button: none]\n"
         "[window: நல்ல வாய்ப்பு இருக்கு: ராகு தசை - சனி புத்தி, ஜூன் 2026 - மார்ச் 2029]\n"
         "உங்க 7ம் இடம் இப்போ கொஞ்சம் அழுத்தமா இருக்கு, 2027 நடுவுல இது சரியாகும்.\n"
         "[remedy: வெள்ளிக்கிழமை மகாலட்சுமி வழிபாடு]\n[chips: வேலை எப்படி? | பணம் சேருமா?]")


def test_engine_sensitive_reply_has_no_verdict_and_ends_with_the_close_line(env, monkeypatch):  # noqa: F811
    _married_jothidar(env, monkeypatch)
    env.state["replies"] = [DRAFT]
    r = reply(env.jothidar["id"], "Enaku rendavadhu kalyanam nadakuma?", app_data=APP_DATA,
              reply_format=ReplyFormat())
    assert env.state["llm"], "the model writes the married-life reading"
    prompt = env.state["llm"][0]["messages"]
    assert "[SENSITIVE" in prompt[-1]["content"] and "[VERDICT]" not in prompt[0]["content"]
    assert not any(label in r.text for label in astrology.VERDICT_LABELS)
    assert "7ம் இடம்" in r.text
    assert r.text.rstrip().endswith(astrology.SENSITIVE_CLOSE["ta"])
    assert r.show_astrologer_card is True and r.tag == "counted"
    saved = env.db.rows("companion_messages")[-1]
    assert saved["code_note"].startswith("sensitive: second_marriage")


def test_engine_sensitive_reply_has_no_remedy_line(env, monkeypatch):  # noqa: F811
    _married_jothidar(env, monkeypatch)
    env.state["replies"] = [DRAFT]
    r = reply(env.jothidar["id"], "Enaku rendavadhu kalyanam nadakuma?", app_data=APP_DATA,
              reply_format=ReplyFormat())
    assert "மகாலட்சுமி" not in r.text and astrology.DEFAULT_REMEDY not in r.text


def test_review_9dec_sensitive_misses_and_false_hits():
    asked_before = {**MARRIED, "earlier_marriage_ended": {"value": "yes", "quote": "rendavadhu kalyanam",
                                                          "at": "x", "how": "assumed"}}
    # asking again stays sensitive: an assumed "earlier marriage ended" came from the question itself
    assert astrology.sensitive_kind("Rendavadhu kalyanam eppo?", asked_before) == "second_marriage"
    # future-tense divorce questions are the core case
    assert astrology.sensitive_kind("Divorce aagidumaa?", MARRIED) == "divorce"
    assert astrology.sensitive_kind("விவாகரத்து ஆகிடுமா?", MARRIED) == "divorce"
    assert astrology.sensitive_kind("Should I get divorced?", MARRIED) == "divorce"
    # akka / thambi said to the astrologer is not someone else's marriage
    assert astrology.sensitive_kind("Akka en kanavar divorce aaguma?", MARRIED) == "divorce"
    assert astrology.sensitive_kind("Thambi, my husband divorce aaguma?", MARRIED) == "divorce"
    assert astrology.sensitive_kind("En akkavukku divorce aaguma?", MARRIED) is None
    # ordinary questions are not sensitive
    for q in ["Business affairs epdi irukku?", "Business partner separate pannalama?",
              "My husband's business partner cheated us in money, panam thirumba varuma?"]:
        assert astrology.sensitive_kind(q, MARRIED) is None, q


def test_engine_sensitive_reply_drops_the_models_own_referral(env, monkeypatch):  # noqa: F811
    """Probe eval 9 Dec: the model's own "consult AstroTamil's astrologers" lines plus code's close line said the
    same thing 2-3 times (8 of 10). Only code's line stays."""
    _married_jothidar(env, monkeypatch)
    env.state["replies"] = [DRAFT.replace(
        "[remedy:", "நான் ஒரு AI, அதனால AstroTamil-ல இருக்கிற ஜோதிடரை ஒருமுறை ஆலோசனை பண்ணுங்க.\n[remedy:")]
    r = reply(env.jothidar["id"], "Enaku rendavadhu kalyanam nadakuma?", app_data=APP_DATA,
              reply_format=ReplyFormat())
    assert "ஆலோசனை பண்ணுங்க" not in r.text and "7ம் இடம்" in r.text
    assert r.text.count("ஜோதிட") == 1   # code's close line only


def test_engine_sensitive_reply_drops_a_verdict_the_model_copied_from_history(env, monkeypatch):  # noqa: F811
    """Probe re-run 9 Dec (1 of 15): 'சனி தசை - சனி புத்தி, டிசம்பர் 2029 வரை: இப்போ நடக்குற காலம் இதுக்கு நேரடியா பேசல.'"""
    _married_jothidar(env, monkeypatch)
    copied = DRAFT.replace("உங்க 7ம் இடம்", "இப்போ நடக்குற காலம் இதுக்கு நேரடியா பேசல. உங்க 7ம் இடம்")
    env.state["replies"] = [copied, copied]   # the chart guard may ask for one redo
    r = reply(env.jothidar["id"], "Enaku rendavadhu kalyanam nadakuma?", app_data=APP_DATA,
              reply_format=ReplyFormat())
    assert not any(o in r.text for o in (*astrology.VERDICT_LABELS, *(o for o, _ in astrology.NO_SIGN_LINES)))
    assert "7ம் இடம்" in r.text


@pytest.mark.parametrize("q, facts", [
    ("En husband vera kalyanam pannuvaara?", MARRIED),          # the client's 10 Dec examples
    ("என் மனைவி என்னை விட்டு போயிடுவாளா?", MARRIED),
    ("Will my husband leave me?", MARRIED),
    ("En wife ennai vittu poiduvaala?", {}),
    ("En husband innoru kalyanam pannikuvaara?", {}),
    ("Husband ku second marriage aaguma?", MARRIED),            # the spouse's, not their own second marriage
])
def test_spouse_leaving_or_remarrying_is_sensitive(q, facts):
    assert astrology.sensitive_kind(q, facts) == "spouse_leaving", q


@pytest.mark.parametrize("q", [
    "En husband irandhuttar, marupadi kalyanam eppo?",          # a widow's remarriage: a normal answer
    "En akka husband vittu poiduvaara?",                        # a relative's marriage
    "Husband eppo kidaipaar?",
    "En husband work epdi irkum?",
    "My husband left me 2 years ago, will I remarry?",          # already left, their own remarriage
])
def test_spouse_leaving_negatives(q):
    assert astrology.sensitive_kind(q, MARRIED) != "spouse_leaving", q


def test_engine_spouse_remarrying_gets_the_sensitive_reply(env, monkeypatch):  # noqa: F811
    _married_jothidar(env, monkeypatch)
    env.state["replies"] = [DRAFT, DRAFT]   # the chart guard may ask for one redo
    r = reply(env.jothidar["id"], "En husband vera kalyanam pannuvaara?", app_data=APP_DATA,
              reply_format=ReplyFormat())
    assert not any(label in r.text for label in astrology.VERDICT_LABELS)
    assert r.text.rstrip().endswith(astrology.SENSITIVE_CLOSE["ta"])
    assert not r.text.startswith(astrology.family_line("husband"))
    assert env.db.rows("companion_messages")[-1]["code_note"].startswith("sensitive: spouse_leaving")


def test_tanglish_close_line_spelling():
    assert "neradiyaa" in astrology.SENSITIVE_CLOSE["ta-en"] and "nerdiyaa" not in astrology.SENSITIVE_CLOSE["ta-en"]


def test_sensitive_drop_catches_the_tamil_ai_sentence():
    """Probe eval 10 Dec (6 of 6): 'I'm an AI' in Tamil words slipped past the drop."""
    assert astrology.sensitive_drop("நான் ஒரு செயற்கை நுண்ணறிவு (AI) என்பதால், உங்கள் ஜாதகத்தில் உள்ள தரவுகளைக் "
                                    "கொண்டு மட்டுமே என்னால் பதிலளிக்க முடியும்.")
    assert astrology.sensitive_drop("Naan oru AI, so I can only read your chart.")
    assert not astrology.sensitive_drop("உங்கள் ஜாதகத்தில் ஏழாம் வீட்டில் சந்திரன் அமர்ந்துள்ளார்.")
