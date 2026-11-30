"""chip_repeats: a follow-up chip never repeats a question the person already asked (28 Nov 2026)."""
import asyncio
import math

import pytest

from app.companion import chip_pair, chip_repeats, memory_embed
from app.companion.chip_repeats import kinds


def pick(ideas, vectors, asked, asked_vectors):
    """The ladder's first step on its own (chip_pair.pair, no question vector): the first 2 fresh ideas."""
    return chip_pair.pair([list(zip(ideas, vectors))], list(zip(asked, asked_vectors)), None, strict=False)


async def fresh(tenant_id, ideas, asked):
    """pick with vectors from the cache, as chip_pair.two reads them."""
    vectors = await chip_repeats.vectors(tenant_id, list(asked) + list(ideas))
    return pick(ideas, vectors[len(asked):], asked, vectors[:len(asked)])


@pytest.fixture(autouse=True)
def _empty_cache():
    chip_repeats._CACHE.clear()
    chip_repeats._PENDING.clear()
    yield
    chip_repeats._CACHE.clear()
    chip_repeats._PENDING.clear()


def _unit(angle: float) -> list[float]:
    """A 2-d unit vector: cos between _unit(a) and _unit(b) is cos(a - b)."""
    return [math.cos(angle), math.sin(angle)]


def _at(similarity: float) -> list[float]:
    """A vector whose cos with _unit(0) is `similarity`."""
    return _unit(math.acos(similarity))


# --- kinds: the kind of ask, read from the question words ------------------------------------------

@pytest.mark.parametrize("question, expected", [
    ("kalyanam eppo", {"when"}),
    ("கல்யாணம் எப்போ", {"when"}),
    ("enaku when job kidaikum?", {"when"}),
    ("Kalyanam thaamadham aaguma?", {"when", "whether"}),     # Prem: "will it be delayed" is a when
    ("Will my loan be cleared soon?", {"when", "whether"}),
    ("வெளிநாடு போக நல்ல காலம் எது?", {"when"}),                  # a good time = a when
    ("Is this a good time to change jobs?", {"when", "whether"}),
    ("வேலை வாய்ப்பு எப்படி இருக்கும்?", {"how"}),
    ("Health condition epdi irkum", {"how"}),
    ("How is my career overall?", {"how"}),
    ("வெளிநாடு போக வாய்ப்பு இருக்கா?", {"whether"}),
    ("அரசு வேலை கிடைக்குமா?", {"whether"}),
    ("overseas job kidaikuma ?", {"whether"}),
    ("Higher studies abroad pannalama?", {"whether"}),
    ("Should I start a business?", {"whether"}),
    ("Love-a arranged-a?", {"which"}),
    ("எந்த கோவிலுக்கு போகணும்?", {"which", "advice"}),
    ("குழந்தை பாக்கியம் தாமதம் ஏன்?", {"when", "why"}),
    ("Parigaaram edaadbu iruka", {"advice", "whether"}),
    ("What is my lagnam and rasi?", set()),
    ("கல்யாணம் எப்ப?", {"when"}),                                 # no space after எப்ப
    ("yeppo kalyanam", {"when"}),
    ("kidaikuma!", {"whether"}),
    ("எதிர்காலம் எப்படி இருக்கும்?", {"how"}),                      # the future: not a when
])
def test_kinds_reads_the_kind_of_ask_in_tamil_tanglish_and_english(question, expected):
    assert kinds(question) == expected


# --- pick: the first two chips that repeat nothing ------------------------------------------------

ASKED = ["kalyanam eppo"]
ASKED_V = [_unit(0)]


def test_a_chip_on_an_asked_topic_is_dropped_whatever_the_kind_of_ask():
    # AstroTamil item 2 (30 Nov): the topic alone decides. "Love-a arranged-a?" asks which, kalyanam eppo asks
    # when: still marriage, so it goes (the 28 Nov rule kept it)
    ideas = ["கல்யாணம் எப்போ", "Love-a arranged-a?", "Sontha veedu eppo?", "Velai eppadi?"]
    assert pick(ideas, [_at(0.90), _at(0.90), _at(0.40), _unit(-1.2)], ASKED, ASKED_V) == ["Sontha veedu eppo?",
                                                                                         "Velai eppadi?"]


def test_the_same_topic_with_a_different_kind_of_ask_is_dropped_too():
    assert pick(["வெளிநாடு வேலை எப்போ?", "Dasa eppadi?"], [_at(0.93), _at(0.30)],
                ["வெளிநாடு போக வாய்ப்பு இருக்கா?"], ASKED_V) == ["Dasa eppadi?"]


@pytest.mark.parametrize("asked, chip", [
    # live 30 Nov, Manjari's chat: both chips at the end were topics she had asked in Tanglish
    ("Sari next new house vangalama", "புதிய வீடு எப்போது?"),
    ("Nan ME padikalama again", "ME படிக்கலாமா?"),
    ("Enaku job transfer irkuma", "வேலை உயர்வு எப்போ?"),
    ("முதலீடு செய்ய நல்ல காலமா?", "Investment panna nalla time eppo?"),
    ("Health epdi irkum enaku", "உடல்நலம் எப்படி இருக்கும்?"),
    ("சோலோ ட்ரிப் போகலாமா?", "Foreign trip eppo?"),
    ("En husband health and work epdi irkum", "கணவர் வேலை எப்படி?"),
])
def test_an_asked_topic_is_caught_across_scripts_without_any_vector(asked, chip):
    assert chip_repeats.topics(chip) & chip_repeats.topics(asked), (chip, asked)
    assert pick([chip, "Dasa eppadi?"], [None, None], [asked], [None]) == ["Dasa eppadi?"]


@pytest.mark.parametrize("a, b", [
    ("Sari next new house vangalama", "Kalyanam eppo?"),
    ("Health epdi irkum enaku", "En son studies epdi irkum"),
    ("Appadi na velai eppo?", "Amma udal nalam epdi?"),          # "appadi" is not appa
    ("Can you tell me more?", "ME padikalama"),                    # "me" is not the ME degree
])
def test_different_topics_are_not_matched(a, b):
    assert not (chip_repeats.topics(a) & chip_repeats.topics(b)), (a, b)


def test_a_near_copy_is_dropped_whatever_its_question_words():
    assert pick(["What about my lagnam?", "Dasa eppadi?", "Velai eppadi?"], [_at(0.96), _unit(1.3), _unit(-1.4)],
                ["What is my lagnam and rasi?"], ASKED_V) == ["Dasa eppadi?", "Velai eppadi?"]


def test_below_the_topic_line_a_chip_stays_even_with_the_same_kind_of_ask():
    ideas = ["Sontha veedu eppo?", "Velai eppo?"]
    assert pick(ideas, [_at(chip_repeats.SAME_TOPIC - 0.02), _at(0.2)], ASKED, ASKED_V) == ideas


def test_two_chips_that_repeat_each_other_never_show_together():
    # the 2nd idea repeats the 1st (0.90 alike, both when): the 3rd takes its place
    ideas = ["Kalyanam eppo nadakkum?", "Thirumanam eppo?", "Velai eppadi?"]
    vectors = [_unit(1.5), _unit(1.5 + math.acos(0.90)), _unit(-1.5)]
    assert pick(ideas, vectors, ["En lagnam enna?"], ASKED_V) == ["Kalyanam eppo nadakkum?", "Velai eppadi?"]


def test_two_questions_without_question_words_count_as_the_same_ask():
    ideas = ["My lagnam pathi sollunga", "Velai eppadi?", "Dasa eppadi?"]
    assert pick(ideas, [_at(0.88), _unit(-1.2), _unit(1.3)], ["What is my lagnam?"], ASKED_V) == ["Velai eppadi?",
                                                                                              "Dasa eppadi?"]


def test_without_vectors_only_an_exact_copy_is_dropped():
    ideas = ["Kalyanam  EPPO?", "Dasa eppadi?", "Veedu eppo?"]
    assert pick(ideas, [None, None, None], ASKED, [None]) == ["Dasa eppadi?", "Veedu eppo?"]
    assert pick(["Velai?", "velai"], [None, None], [], []) == ["Velai?"]   # a copy of the chip before it


def test_fewer_than_two_fresh_chips_show_what_is_fresh():
    """The ladder's next steps fill the rest (chip_pair.two, tested in test_companion_chip_pair.py)."""
    assert pick(["கல்யாணம் எப்போ", "Veedu eppo?"], [_at(0.95), _at(0.1)], ASKED, ASKED_V) == ["Veedu eppo?"]
    assert pick([], [], ASKED, ASKED_V) == []


def test_tamil_vowel_signs_keep_two_words_apart_in_the_copy_check():
    # வேலை (job) and வலி (pain) differ only in vowel signs: not a copy
    assert pick(["வலி எப்படி?", "Dasa?"], [None, None], ["வேலை எப்படி?"], [None]) == ["வலி எப்படி?", "Dasa?"]


# --- fresh: embeds through a cache, never fails the reply --------------------------------------------

def _counting_embed(monkeypatch, vectors: dict[str, list[float]] | None = None):
    calls = []

    async def embed(texts, kind, tenant_id, model=None, retries=True):
        calls.append(list(texts))
        return [(vectors or {}).get(t, [1.0, 0.0]) for t in texts]
    monkeypatch.setattr(memory_embed, "embed", embed)
    return calls


def test_fresh_embeds_each_text_once_and_reuses_it_on_the_next_reply(monkeypatch):
    calls = _counting_embed(monkeypatch, {"kalyanam eppo": _unit(0), "கல்யாணம் எப்போ": _at(0.9),
                                          "Dasa eppadi?": _unit(1.0), "Veedu eppo?": _unit(2.0)})

    async def two_replies():
        chip_repeats.prefetch("t1", ["kalyanam eppo"])
        first = await fresh("t1", ["கல்யாணம் எப்போ", "Dasa eppadi?", "Veedu eppo?"],
                                         ["kalyanam eppo"])
        second = await fresh("t1", ["Dasa eppadi?", "Veedu eppo?"], ["kalyanam eppo"])
        return first, second
    first, second = asyncio.run(two_replies())
    assert first == ["Dasa eppadi?", "Veedu eppo?"] and second == first
    assert calls == [["kalyanam eppo"], ["கல்யாணம் எப்போ", "Dasa eppadi?", "Veedu eppo?"]]


def test_a_cache_entry_belongs_to_one_business(monkeypatch):
    calls = _counting_embed(monkeypatch)
    asyncio.run(fresh("t1", ["a?", "b?"], ["c"]))
    asyncio.run(fresh("t2", ["a?", "b?"], ["c"]))
    assert len(calls) == 2


def test_a_failed_embedding_falls_back_to_the_copy_check(monkeypatch):
    async def broken(*a, **kw):
        raise RuntimeError("quota")
    monkeypatch.setattr(memory_embed, "embed", broken)
    chips = asyncio.run(fresh("t1", ["Kalyanam eppo?", "Dasa eppadi?", "Veedu eppo?"],
                                           ["kalyanam eppo"]))
    assert chips == ["Dasa eppadi?", "Veedu eppo?"]
    assert not chip_repeats._CACHE   # nothing cached, so the next reply tries again


def test_a_slow_embedding_costs_the_meaning_check_not_the_reply(monkeypatch):
    monkeypatch.setattr(chip_repeats, "WAIT_SECONDS", 0.05)

    async def slow(texts, *a, **kw):
        await asyncio.sleep(1)
        return [[1.0, 0.0] for _ in texts]
    monkeypatch.setattr(memory_embed, "embed", slow)
    chips = asyncio.run(fresh("t1", ["Kalyanam eppo?", "Velai?", "Veedu?"], ["kalyanam eppo"]))
    assert chips == ["Velai?", "Veedu?"]


def test_the_cache_keeps_only_the_newest_entries(monkeypatch):
    _counting_embed(monkeypatch)
    monkeypatch.setattr(chip_repeats, "CACHE_MAX", 3)
    asyncio.run(fresh("t1", ["a?", "b?", "c?", "d?"], []))
    assert [text for _, text in chip_repeats._CACHE] == ["b?", "c?", "d?"]


@pytest.mark.parametrize("text, topic", [("என் மனைவி எப்படி?", "house"), ("பொருத்தமான வேலை கிடைக்குமா?", "marriage"),
                                         ("அப்பாடா, நன்றி", "parents"), ("தாய்மொழி தமிழ்", "parents"),
                                         ("How does this work?", "job"), ("Idhu eppadi work aagum?", "job"),
                                         ("I love this app", "marriage"), ("degree of luck", "study")])
def test_a_word_inside_another_word_is_not_its_topic(text, topic):
    assert topic not in chip_repeats.topics(text), chip_repeats.topics(text)


@pytest.mark.parametrize("text, topic", [("வீட்டில் பிரச்சனை", "house"), ("Sothu vaanga mudiyuma", "money"),
                                         ("Sambalam eppo yerum", "job")])
def test_more_forms_of_a_topic_word(text, topic):
    assert topic in chip_repeats.topics(text)


def test_two_different_word_topics_are_never_a_repeat_whatever_their_meaning_score():
    # "Veedu eppo?" (house) and an asked "Velai eppo?" (job) read alike to an embedding: still not a repeat
    assert not chip_repeats.repeats("Veedu eppo vaangalam?", _at(0.9), "Velai eppo kidaikkum?", _unit(0))
