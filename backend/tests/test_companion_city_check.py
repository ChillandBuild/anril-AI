"""City check (chat_facts.about("city", ...)) on every message from the 24 Dec live checks: the 30 first-round and
30 fresh messages. A city is pinned only when the person says they live there now; the negatives use the city the
model actually offered for that message. Synthetic messages written by Claude, not native-checked."""
import pytest

from app.companion import chat_facts as cf


@pytest.fixture(autouse=True)
def _city_on(monkeypatch):
    """These tests cover the city fact, which production keeps off (ANRIL_CARD_CITY_ENABLED) until Prem turns it on."""
    monkeypatch.setenv("ANRIL_CARD_CITY_ENABLED", "true")


CASES = [
    ('Naan Chennai la irukken, enaku velai eppo kidaikum?', 'Chennai', True),
    ('நான் கோயம்புத்தூர்ல இருக்கேன், கல்யாணம் எப்போ நடக்கும்?', 'கோயம்புத்தூர்', True),
    ('I live in Pune now, will my business grow this year?', 'Pune', True),
    ('naan Coimbatore-la vela paakren, promotion varuma?', 'Coimbatore', True),
    ('en husband um naanum Madurai la irukkom, kuzhandhai eppo?', 'Madurai', True),
    ('We moved to Bangalore last month, is this house lucky for us?', 'Bangalore', True),
    ('Trichy la thangi padikiren, exam pass aaguma?', 'Trichy', True),
    ('நாங்க சேலத்துல இருக்கோம், வீடு வாங்கலாமா?', 'சேலம்', True),
    ("I'm based in Dubai, when can I come back to India?", 'Dubai', True),
    ('ippo Hosur la irukken, pazhaya company ku thirumba polama?', 'Hosur', True),
    ('I stay in Hyderabad with my parents, marriage timing please', 'Hyderabad', True),
    ('Erode la settle aayitom, business start pannalama?', 'Erode', True),
    ('Anna Nagar, Chennai la irukken, veedu maaralama?', 'Chennai', True),
    ('Singapore la work panren, visa extend aaguma?', 'Singapore', True),
    ('நான் திருநெல்வேலியில் வசிக்கிறேன், உடல் நலம் எப்படி?', 'திருநெல்வேலி', True),
    ('Naan Madurai la porandhen, en rasi enna?', 'Madurai', False),
    ('I was born in Salem, what is my nakshatra?', 'Salem', False),
    ('Chennai temple ku polama intha vaaram?', 'Chennai', False),
    ('My sister lives in Salem, will her marriage happen soon?', 'Salem', False),
    ('Chennai la irukka famous temple ethu?', 'Chennai', False),
    ('Bangalore la velai kidaikuma? shift aaganum nu yosikiren', 'Bangalore', False),
    ('en sondha oor Thanjavur, anga veedu kattalama?', 'Thanjavur', False),
    ('Kashi trip poganum, eppo nalla naal?', 'Kashi', False),
    ('munnadi Madurai la irundhen, ippo enna panradhu theriyala', 'Madurai', False),
    ('என் மகன் சென்னையில் வேலை பார்க்கிறான், அவனுக்கு கல்யாணம் எப்போ?', 'சென்னை', False),
    ('Will I get a job in Mumbai?', 'Mumbai', False),
    ('en amma Coimbatore la irukkanga, avanga health epdi?', 'Coimbatore', False),
    ('Tirupati poitu vandhom, ippo nalla time aa?', 'Tirupati', False),
    ('London ku poga chance irukka?', 'London', False),
    ('Naan ippo Tiruppur la dhaan irukken, kalyanam eppo?', 'Tiruppur', True),
    ('We are staying in Chennai since 2019, will we buy a flat?', 'Chennai', True),
    ('Kanchipuram la vasikiren, health problem theeruma?', 'Kanchipuram', True),
    ('நான் மதுரையில் வேலை பார்க்கிறேன், மாற்றம் வருமா?', 'மதுரை', True),
    ('I am from Nagercoil and living there only, when will I get married?', 'Nagercoil', True),
    ('Pondicherry la family oda irukkom, ippo time epdi?', 'Pondicherry', True),
    ('Vellore la dhaan naanga irukkom, veedu kattalama?', 'Vellore', True),
    ('Currently living in Bengaluru, should I change my job?', 'Bengaluru', True),
    ('நாங்கள் ஈரோட்டில் வசிக்கிறோம், பையனுக்கு எப்போ வேலை கிடைக்கும்?', 'ஈரோடு', True),
    ('Thoothukudi la work pannitu irukken, promotion kidaikuma?', 'Thoothukudi', True),
    ('Abu Dhabi la 5 varusama irukken, oorukku eppo varuven?', 'Abu Dhabi', True),
    ('I moved to Mysore after marriage, is this place good for me?', 'Mysore', True),
    ('Kumbakonam la settle aagitom, kids padippu epdi irukkum?', 'Kumbakonam', True),
    ('நான் சென்னையில தான் இருக்கேன், வேலை மாறலாமா?', 'சென்னை', True),
    ('living in Toronto now, will I get PR this year?', 'Toronto', True),
    ('naan Salem ponnu, ippo kalyanam aagi Chennai la irukken', 'Chennai', True),
    ('Madurai Meenakshi temple ku poganum, nalla naal sollunga', 'Madurai', False),
    ('en appa Trichy la irukkaru, avaruku operation nalla nadakkuma?', 'Trichy', False),
    ('Chennai la porandhu Madurai la valarndhen, ippo enna dasai?', 'Madurai', False),
    ('next month Bangalore shift aaga poren, nalladha?', 'Bangalore', False),
    ('Coimbatore la oru veedu vaanga plan panrom', 'Coimbatore', False),
    ('என் சொந்த ஊர் திருநெல்வேலி, அங்க நிலம் வாங்கலாமா?', 'திருநெல்வேலி', False),
    ('Hyderabad la job offer vandhirukku, poga laama?', 'Hyderabad', False),
    ('my brother is staying in Dubai, will he come back?', 'Dubai', False),
    ('Ooty trip ponom, romba nalla irundhuchu', 'Ooty', False),
    ('Rameswaram la pariharam pannalama?', 'Rameswaram', False),
    ('naan Kerala la irundhu vandhen, inga set aaguma?', 'Kerala', False),
    ('Srirangam kovil la archanai panna mudiyuma?', 'Srirangam', False),
    ('en friend Pune la irukka, naanum anga poga laama?', 'Pune', False),
    ('2015 la Chennai la irundhen, ippo illa, enga povadhu?', 'Chennai', False),
]


@pytest.mark.parametrize("message,city,lives_there", CASES)
def test_the_city_is_pinned_only_when_they_live_there_now(message, city, lives_there):
    assert cf.about("city", message, city) is lives_there


# The evidence path (24 Dec, after a phrase list missed ~half of real homes on unseen messages): the model quotes the
# person's words and labels who lives there and when; the code checks the quote is really in the message, names the
# city, says "self" and "now", and that nothing in it is a visit, the past, the future, a birth place or someone else.
def _f(city, quote, who="self", when="now"):
    return cf.Fact(name="city", value=city, quote=quote, how="stated", who=who, when=when)


def test_parse_facts_keeps_who_and_when_and_drops_unknown_labels():
    got = cf.parse_facts([{"fact": "city", "value": "Madurai", "quote": "Madurai la irukken", "who": "self",
                           "when": "now"},
                          {"fact": "city", "value": "Salem", "quote": "Salem", "who": "boss", "when": "soon"}])
    assert (got[0].who, got[0].when) == ("self", "now") and (got[1].who, got[1].when) == ("", "")


def test_a_home_said_in_another_clause_is_pinned_from_the_quote():
    msg = "Tenkasi thaan en ooru, ippavum anga dhaan irukken"
    assert cf.about("city", msg, "Tenkasi", evidence=_f("Tenkasi", msg))


def test_a_new_way_of_saying_it_is_pinned_when_the_model_quotes_it():
    msg = "Theni la kudi irukkom, vaasthu sari ah?"
    assert cf.about("city", msg, "Theni", evidence=_f("Theni", "Theni la kudi irukkom"))


def test_a_tamil_name_whose_last_mark_changes_is_found():
    msg = "நான் கரூரில் தங்கியிருக்கேன்"
    assert cf.about("city", msg, "கரூர்", evidence=_f("கரூர்", msg))


def test_the_quote_must_be_the_persons_own_words():
    assert not cf.about("city", "Velai eppo kidaikum?", "Theni", evidence=_f("Theni", "I live in Theni"))


def test_the_quote_must_name_the_city():
    msg = "inga dhaan irukken, Theni pakkathula oru ooru"
    assert not cf.about("city", msg, "Theni", evidence=_f("Theni", "inga dhaan irukken"))


def test_someone_else_or_not_now_is_never_pinned():
    msg = "en akka Theni la irukka"
    assert not cf.about("city", msg, "Theni", evidence=_f("Theni", msg, who="other"))
    assert not cf.about("city", "Theni la irundhen", "Theni", evidence=_f("Theni", "Theni la irundhen", when="past"))


def test_the_safety_list_still_wins_when_the_model_says_self_and_now():
    for msg in ("Theni la irukka famous temple ethu", "en appa Theni la irukkaru", "2015 la Theni la irundhen",
                "next month Theni shift aaga poren", "Theni la porandhen"):
        assert not cf.about("city", msg, "Theni", evidence=_f("Theni", msg)), msg


def test_without_labels_the_clause_rule_still_decides():
    assert cf.about("city", "Theni la irukken", "Theni", evidence=_f("Theni", "Theni la irukken", who="", when=""))
    assert not cf.about("city", "Theni la stay panren", "Theni",   # a phrasing the clause rule has no entry for
                        evidence=_f("Theni", "Theni la stay panren", who="", when=""))


def test_a_town_that_only_comes_up_is_labelled_mentioned_and_never_pinned():
    # 24 Dec free probe: "Chennai traffic romba mosam" came back self/now and was pinned; the model had no label for
    # a town that just comes up (its traffic, weather, news, a question about it)
    got = cf.parse_facts([{"fact": "city", "value": "Theni", "quote": "Theni traffic", "who": "self",
                           "when": "mentioned"}])
    assert got[0].when == "mentioned"
    assert not cf.about("city", "Theni traffic romba mosam", "Theni", evidence=got[0])


def test_the_prompt_offers_the_mentioned_label():
    import app.companion.kb.rewrite as _rw
    fmt = next(l for l in _rw.REWRITE_PROMPT.splitlines() if l.startswith("Each item:"))
    assert '"mentioned"' in fmt


# 24 Dec paid run on all 90: "Chennai traffic romba mosam" came back self/now and was pinned, and two Tamil-script
# homes came back as English names ("Madurai" for மதுரையில்) that the Tamil quote doesn't contain.
def test_the_town_as_written_in_the_quote_is_kept_over_a_translated_value():
    got = cf.parse_facts([{"fact": "city", "value": "Madurai", "town": "மதுரை", "quote": "நான் மதுரையில் இருக்கேன்",
                           "who": "self", "when": "now"}])
    assert got[0].value == "மதுரை"
    assert cf.about("city", "நான் மதுரையில் இருக்கேன், வேலை?", got[0].value, evidence=got[0])


def test_a_town_copy_that_is_not_in_the_quote_is_ignored():
    got = cf.parse_facts([{"fact": "city", "value": "Theni", "town": "Madurai", "quote": "Theni la irukken",
                           "who": "self", "when": "now"}])
    assert got[0].value == "Theni"


def test_the_quote_must_show_the_person_speaking_about_themselves():
    assert not cf.about("city", "Theni traffic romba mosam, enna pannalam", "Theni",
                        evidence=_f("Theni", "Theni traffic romba mosam"))
    for msg, quote in (("Theni la business panren, profit varuma?", "Theni la business panren"),
                       ("Currently living in Theni, job change?", "Currently living in Theni"),
                       ("My family and I are in Theni now", "My family and I are in Theni now"),
                       ("நாங்க தேனியில குடியிருக்கோம்", "நாங்க தேனியில குடியிருக்கோம்")):
        city = "தேனி" if "தேனி" in msg else "Theni"
        assert cf.about("city", msg, city, evidence=_f(city, quote)), msg


# 24 Dec clean fourth set: the model was right (self, now) on three real homes that these backstops dropped.
def test_namma_and_more_tamil_we_endings_count_as_the_person_speaking():
    for msg in ("Theni dhaan namma ooru, ippo vara inga dhaan", "Theni la veedu kattitu settle aanom",
                "Theni ku vandhom, inga dhaan", "Theni la dhaan iruppom"):
        assert cf.about("city", msg, "Theni", evidence=_f("Theni", msg)), msg


def test_living_with_family_is_their_own_home_not_someone_elses():
    for msg in ("Living in Theni with my parents", "Theni la amma appa oda irukken",
                "Theni la en husband kooda irukken"):
        assert cf.about("city", msg, "Theni", evidence=_f("Theni", msg)), msg


def test_someone_elses_town_still_is_not_pinned():
    for msg in ("my sister lives in Theni", "en akka Theni la irukka", "my parents live in Theni"):
        assert not cf.about("city", msg, "Theni", evidence=_f("Theni", msg)), msg


def test_english_words_ending_like_tamil_verbs_do_not_count():
    assert not cf.about("city", "Theni from the bus, phenom view", "Theni",
                        evidence=_f("Theni", "Theni from the bus, phenom view"))


def test_a_word_inside_the_town_name_does_not_trip_the_safety_list():
    # 24 Dec fifth set: "Kovilpatti" holds "kovil" (temple), so the visit check dropped a real home
    for msg, town in (("Kovilpatti la dhaan en kudumbam oda irukken", "Kovilpatti"),
                      ("Sankarankovil la irukkom", "Sankarankovil")):
        assert cf.about("city", msg, town, evidence=_f(town, msg)), msg
        assert cf.about("city", msg, town), msg   # the clause rule (no labels) too
    assert not cf.about("city", "Kovilpatti kovil ku poganum", "Kovilpatti",
                        evidence=_f("Kovilpatti", "Kovilpatti kovil ku poganum"))   # a real temple visit still blocks


# 24 Dec sixth set: one odd message ("Avinashi la iruntha jaathagam book kaanom") passed the model AND the evidence
# backstops. A city now shows only when two checks agree on one message (the model's evidence and the clause rule),
# or when a second message points to the same town; until then it waits as city_pending, never shown.
from datetime import datetime, timedelta, timezone

T0 = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)


def _kept(msg, city, quote=None, who="self", when="now"):
    return cf.keep(_f(city, quote or msg, who=who, when=when), msg)


def test_both_checks_agreeing_makes_it_sure():
    got = _kept("Naan Theni la irukken", "Theni")
    assert got is not None and got.sure


def test_the_model_alone_makes_it_a_candidate_not_sure():
    got = _kept("Theni dhaan namma ooru, ippo vara inga dhaan", "Theni")
    assert got is not None and not got.sure


def test_a_failed_check_keeps_nothing():
    assert _kept("en akka Theni la irukka", "Theni", who="other") is None


def test_a_sure_city_is_pinned_at_once():
    rec, _ = cf.merge({}, [_kept("Naan Theni la irukken", "Theni")], T0)
    assert rec["city"]["value"] == "Theni" and "city_pending" not in rec


def test_a_candidate_waits_and_is_not_shown():
    rec, _ = cf.merge({}, [_kept("Theni dhaan namma ooru, ippo vara inga dhaan", "Theni")], T0)
    assert "city" not in rec and rec["city_pending"]["value"] == "Theni"
    assert "Theni" not in cf.record_block(rec, charts=None, safety="", bot_said=[], code=None)


def test_a_second_message_about_the_same_town_pins_it():
    rec, _ = cf.merge({}, [_kept("Theni dhaan namma ooru, ippo vara inga dhaan", "Theni")], T0)
    rec, _ = cf.merge(rec, [_kept("Theni la dhaan vivasayam panrom", "Theni")], T0 + timedelta(days=3))
    assert rec["city"]["value"] == "Theni" and "city_pending" not in rec


def test_a_candidate_for_another_town_replaces_the_wait_and_pins_nothing():
    rec, _ = cf.merge({}, [_kept("Theni dhaan namma ooru, ippo vara inga dhaan", "Theni")], T0)
    rec, _ = cf.merge(rec, [_kept("Bodi la dhaan vivasayam panrom", "Bodi")], T0 + timedelta(days=1))
    assert "city" not in rec and rec["city_pending"]["value"] == "Bodi"


def test_one_odd_message_never_reaches_the_sticky_note():
    msg = "Theni la iruntha jaathagam book kaanom"
    got = _kept(msg, "Theni")
    rec, _ = cf.merge({}, [got] if got else [], T0)
    assert "city" not in rec


def test_a_candidate_never_unpins_a_city_already_shown():
    rec, _ = cf.merge({}, [_kept("Naan Theni la irukken", "Theni")], T0)
    rec, _ = cf.merge(rec, [_kept("Bodi la dhaan vivasayam panrom", "Bodi")], T0 + timedelta(days=1))
    assert rec["city"]["value"] == "Theni" and rec["city_pending"]["value"] == "Bodi"


# 24 Dec conversations: the first-person check threw out candidates the model got right ("Kangeyam la power loom
# vechu pozhappu", "Brisbane la dhaan nanga ippo"). A candidate is never shown until a second message agrees, so the
# first-person check now guards only the instant pin; the visit/past/future/birth and someone-else checks guard both.
def test_a_home_without_an_i_word_waits_as_a_candidate():
    got = _kept("Theni la power loom vechu pozhappu", "Theni")
    assert got is not None and not got.sure


def test_two_candidates_about_the_same_town_show_it():
    rec, _ = cf.merge({}, [_kept("Theni la power loom vechu pozhappu", "Theni")], T0)
    rec, _ = cf.merge(rec, [_kept("Theni la mazhai romba", "Theni", quote="Theni la mazhai romba")], T0 + timedelta(days=2))
    assert rec["city"]["value"] == "Theni"


def test_one_town_that_only_comes_up_waits_and_is_not_shown():
    got = _kept("Theni traffic romba mosam", "Theni")
    rec, _ = cf.merge({}, [got] if got else [], T0)
    assert "city" not in rec


def test_the_safety_list_still_throws_out_candidates():
    for msg, kw in (("Theni kovil ku poganum", {}), ("Theni la irundhen", {}), ("en akka Theni la irukka", {}),
                    ("Theni la porandhen", {}), ("Theni ku shift aaga poren", {})):
        assert _kept(msg, "Theni", **kw) is None, msg


def test_the_same_message_twice_does_not_confirm_itself():
    # a resend or a retried turn must not count as a second message
    msg = "Theni la power loom vechu pozhappu"
    rec, _ = cf.merge({}, [_kept(msg, "Theni")], T0)
    rec, _ = cf.merge(rec, [_kept(msg + " ", "Theni")], T0 + timedelta(minutes=1))
    assert "city" not in rec and rec["city_pending"]["value"] == "Theni"
