"""chip_audience: which suggestion chips a person sees, by what the chat already knows about them."""
import pytest

from app.companion.packs.chip_audience import AUDIENCES, BLOCKED, audience_of, fits, status_of

CLIENT_TAGS = {
    "unmarried": [
        "கல்யாணம் எப்போ?", "இந்த வரன் பொருத்தமா?", "கல்யாணம் தள்ளிப்போகுதா?",
        "காதல் கல்யாணம் கைகூடுமா?",
    ],
    "married": ["குழந்தை பாக்கியம் எப்போ?", "கணவன் மனைவி ஒற்றுமை கூடுமா?"],
    "has_children": ["பிள்ளைக்கு கல்யாணம் எப்போ?", "பிள்ளைகள் படிப்பு எப்படி?"],
    "working": [
        "வேலை மாறலாமா?", "Promotion கிடைக்குமா?", "சம்பளம் உயருமா?", "Transfer கிடைக்குமா?",
        "திறமைக்கு அங்கீகாரம் கிடைக்குமா?", "மேலதிகாரி ஆதரவு கிடைக்குமா?",
    ],
    "business": ["வியாபாரம் வளருமா?"],
    "all": [
        "அரசு வேலை கிடைக்குமா?", "வெளிநாடு யோகம் இருக்கா?", "கடன் சீக்கிரம் அடையுமா?",
        "சொந்த தொழில் தொடங்கலாமா?", "வீடு வாங்கும் நேரமா?", "வீட்ல நிம்மதி வருமா?",
        "காரியம் தடைபடுதா?", "2027 எப்படி இருக்கும்?", "பணம் சேருமா?",
        "படிப்புக்கு எந்த துறை சரி?", "உடல்நலம் சீராகுமா?", "வேலை எப்போ கிடைக்கும்?",
        "வெளிநாட்டு வேலை கிடைக்குமா?", "சொத்து விஷயம் சாதகமா?", "புது வண்டி வாங்கலாமா?",
        "பணம் முதலீடு செய்யலாமா?", "தேர்வில் வெற்றி கிடைக்குமா?", "பெற்றோர் உடல்நலம் எப்படி?",
        "வெளியூர் பயணம் சாதகமா?", "வழக்கு சாதகமா முடியுமா?", "தங்கம் வாங்கலாமா?",
        "நிலம் வாங்கலாமா?", "கடன் வாங்கலாமா?", "வீடு மாறலாமா?", "கூட்டுத் தொழில் சரியா?",
        "மேல் படிப்பு படிக்கலாமா?", "வெளிநாட்டில் படிக்கலாமா?", "எந்த வேலை எனக்கு சரி?",
        "சொந்த ஊர் திரும்பலாமா?", "கொடுத்த பணம் திரும்ப வருமா?", "பேர் புகழ் கிடைக்குமா?",
        "நண்பர்கள் ஆதரவு கிடைக்குமா?", "இந்த மாசம் எப்படி இருக்கும்?",
        "புது முயற்சி வெற்றி தருமா?", "Interview-ல வெற்றி கிடைக்குமா?",
    ],
}


def test_audience_of_matches_the_clients_own_tags_on_all_50():
    pairs = [(t, tag) for tag, texts in CLIENT_TAGS.items() for t in texts]
    assert len(pairs) == 50
    wrong = [(t, tag, audience_of(t)) for t, tag in pairs if audience_of(t) != tag]
    assert wrong == []


def test_audience_of_reads_tanglish_and_english():
    assert audience_of("Kalyanam eppo nadakkum?") == "unmarried"
    assert audience_of("Kuzhandhai bhaagyam eppo?") == "married"
    assert audience_of("Will I get a promotion?") == "working"
    assert audience_of("Business valarumaa?") == "business"
    assert audience_of("Velai eppo kidaikkum?") == "all"
    assert set(AUDIENCES) >= {"all", "unmarried", "married", "has_children", "working", "business"}


def test_status_of_reads_marital_children_work():
    facts = {
        "marital_status": {"value": "married"},
        "children": {"value": "has_children"},
        "work": {"value": "job"},
    }
    assert status_of(facts) == {"married", "has_children", "working"}
    assert status_of({"marital_status": {"value": "unmarried"}, "work": {"value": "business"}}) == {
        "unmarried", "business"}
    assert status_of(None) == set()
    assert status_of({"children": {"value": "none"}}) == set()
    assert status_of({"marital_status": "married", "work": None}) == set()
    assert status_of("garbage") == set()


def test_fits_unknown_status_shows_only_all():
    assert fits("கல்யாணம் எப்போ?", None, set()) is False
    assert fits("பணம் சேருமா?", None, set()) is True
    assert fits("பணம் சேருமா?", "married", {"married"}) is True


@pytest.mark.parametrize("text", [
    "என்ன பரிகாரம் செய்யலாம்?", "Parigaram enna?", "Kalyana muhurtham eppo?",
    "எந்த ரத்தினம் அணியலாம்?",
])
def test_fits_never_shows_a_remedy_or_muhurtham_chip(text):
    assert BLOCKED.search(text)
    full = {"unmarried", "married", "has_children", "working", "business"}
    assert fits(text, "all", full) is False
    assert fits(text, None, full) is False


def test_fits_tag_wins_over_words_only_when_not_all():
    assert fits("பணம் சேருமா?", "working", set()) is False
    assert fits("பணம் சேருமா?", "working", {"working"}) is True
    assert fits("கல்யாணம் எப்போ?", "all", set()) is False
    assert fits("கல்யாணம் எப்போ?", "all", {"unmarried"}) is True


def test_floor_lines_pass_as_all():
    from app.companion.chip_pair import FLOOR
    for lines in FLOOR.values():
        for line in lines:
            assert fits(line, None, set()), line


def test_fits_an_unknown_tag_falls_back_to_codes_reading():
    assert fits("பணம் சேருமா?", "nonsense", set())
    assert not fits("கல்யாணம் எப்போ?", "nonsense", set())


def test_married_life_chip_is_for_married_people():
    assert audience_of("Marriage life epdi irukkum?") == "married"
    assert audience_of("திருமண வாழ்க்கை எப்படி இருக்கும்?") == "married"
