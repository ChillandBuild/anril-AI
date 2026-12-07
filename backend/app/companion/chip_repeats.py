"""A follow-up chip never repeats a question the person already asked (28 Nov 2026).

Why code and not the prompt: told "never one already asked", the model kept offering "Kalyanam eppo nadakkum?"
back to someone who had asked "kalyanam eppo" (27 of 100 chips repeated). Letting the model label its own
questions did not work either: flash-lite left 26% unlabelled, labelled a child question "marriage when", and
showed the labels themselves as chips (16 of 42). So code compares each chip with the person's real questions.

The rule since 30 Nov 2026 (AstroTamil item 2, Prem agreed): a chip on a topic already asked is a repeat, whatever
the kind of ask or the script. Until then it was "same topic AND same kind of ask", which let "புதிய வீடு எப்போது?"
through after "Sari next new house vangalama" (a when vs a whether, and Tanglish vs Tamil scored under SAME_TOPIC).
  - The topic comes first from a word list in Tamil, Tanglish and English (topics()): "vangalama ... house" and
    "புதிய வீடு" are both "house", no embedding needed.
  - Embeddings decide only when a side has no listed topic: at least SAME_TOPIC alike is a repeat.
    asked "kalyanam eppo"; ideas "கல்யாணம் எப்போ" (marriage) | "Love-a arranged-a?" (marriage) | "Veedu eppo?"
    -> chips ["Veedu eppo?", ...the ladder fills the second]
kinds() (when / how / whether ...) no longer decides repeats; prompt.wants_window still reads it.
repeats() is that rule; chip_pair.py applies it to every chip on its fallback ladder (30 Nov 2026).
Vectors are cached per business and text, so the person's questions are embedded once (prefetch() starts that
while the model writes the reply). A failed or slow embedding costs the meaning check, never the reply: then
only an exact copy is dropped.
"""
import asyncio
import logging
import math
import re
from array import array
from collections import OrderedDict

from app.companion import memory_embed

logger = logging.getLogger(__name__)

SAME_TOPIC = 0.80    # this alike and the same kind of ask = a repeat (chips eval grid, 28 Nov 2026)
WAIT_SECONDS = 3.0   # longest the reply waits for vectors
CACHE_MAX = 6000     # (business, text) vectors kept, the newest: ~3 KB each, ~20 MB; a person needs up to 34

# The kinds of ask, from question words in Tamil, Tanglish and English. A question can have several
# ("Kalyanam thaamadham aaguma?" = when + whether); two questions share a kind when the sets meet.
# "Will it be delayed" (தாமதம், thaamadham) is a when (Prem, 27 Nov 2026). No \b next to Tamil letters:
# Tamil vowel signs are not word characters to Python, so a boundary there falls inside a word.
_KINDS = {
    "when": r"எப்ப(?!டி)|எந்த வருஷ|எந்த வருட|எந்த மாச|தாமத|(?<!எதிர்)காலம்|நேரம்|\by?eppo|\by?epo|\beppa\b"
            r"|\bwhen\b|\bsoon\b|which (year|month)|thaamadh|thamadh|\bdelay|\blate\b|\btime\b|\bperiod\b",
    "how": r"எப்படி|\beppadi|\bepdi|\byepadi|\beppdi|\bhow\b",
    "whether": r"ா\s*[?!.]*\s*$|(uma|umaa|lama|laama|kka|kkaa|ruka|rukka)\s*[?!.]*\s*$"
               r"|^\s*(will|would|is|are|am|can|could|should|shall|do|does|did|any)\b",
    "why": r"ஏன்|\byen\b|\bean\b|\bwhy\b",
    "which": r"எந்த|அல்லது|\bendha\b|\bentha\b|\bwhich\b|\bor\b|-a\b.*-a\b",
    "advice": r"பரிகாரம்|என்ன செய்ய|கோவி|கோயி|\bparig?h?aa?ram|\bremed|\bwhat should\b|\bwhat to do\b|\btemple"
              r"|\bkovil|\bkoil\b",
}
_KIND_RES = {kind: re.compile(pattern, re.IGNORECASE) for kind, pattern in _KINDS.items()}

_CACHE: "OrderedDict[tuple[str, str], array]" = OrderedDict()   # (tenant_id, text) -> unit vector
_PENDING: dict[tuple[str, str], asyncio.Task] = {}                # (tenant_id, text) -> the embedding under way


def kinds(question: str) -> set[str]:
    """The kinds of ask in a question: kinds("Kalyanam thaamadham aaguma?") -> {"when", "whether"}."""
    text = " ".join((question or "").split())
    return {kind for kind, pattern in _KIND_RES.items() if pattern.search(text)}


def cos(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))   # unit vectors


# Life topics by their words in Tamil, Tanglish and English. Embeddings alone missed the script gap (live 30 Nov:
# "Sari next new house vangalama" asked, "புதிய வீடு எப்போது?" shown), so a word list decides first. Tanglish words
# that are also common words get \b on both sides ("appadi" is not appa, "land" is not "Thailand"). The degree
# names are case-sensitive: "ME" is the degree, "tell me" is not.
_TOPICS = {
    # the spouse is the marriage topic: after "En husband health..." a "திருமண வாழ்க்கை எப்படி?" chip came back 8 times
    "marriage": r"கல்யாண|திருமண|வரன்|பொருத்த(?!மான)|காதல்|கணவ|மனைவி|kalyan|thiruman|marriage|wedding|\bmarry|"
                r"\blove[ -]?(?:marriage|life|affair|a\b)|"
                r"porutham|husband|\bwife\b|spouse|kanavar|manaivi",
    "job": r"வேலை(?!\s*செய்)|உத்யோக|உத்தியோக|பதவி|சம்பள|இடமாற்ற|ப்ரமோஷ|ஜாப்|\bvelai|\bvela\b|\bjobs?\b|career|"
           r"salary|promotion|transfer|\boffice\b|sambal",
    "business": r"தொழில்|வியாபார|பிசினஸ்|business|thozhil|vyabar|viyabar|startup|\bshop\b",
    "money": r"பணம்|பணத்|முதலீ|சொத்து|கடன்|நிதி|லாபம்|\bpanam|money|invest|muthalee|finance|\bloan|\bdebt|\bkadan|"
             r"\bsoth?u|"
             r"wealth|savings|share market",
    "house": r"வீடு|வீட்ட|மனை(?!வி)|நிலம்|வாஸ்து|\bveedu|\bveet|\bhouse|\bhome\b|property|\bland\b|\bflat\b|"
             r"vaast?hu|vasthu|vastu|\bmanai(?!vi)",
    "study": r"படிப்பு|படிக்க|கல்வி|தேர்வு|பரீட்சை|\bpadip|\bpadik|\bpadikk|\bstud(?:y|ies)|education|\bexams?\b|"
             r"\bdegree\b(?!\s+of)|college|(?-i:\bME\b|\bMBA\b|\bMS\b|\bPhD\b)",
    "health": r"உடல்|ஆரோக்கிய|நோய்|மருத்துவ|health|\budal\b|arokiya|aarokkiya|disease|illness|surgery|hospital",
    "travel": r"பயண|வெளிநாடு|டிரிப்|ட்ரிப்|யாத்திரை|travel|\btrip\b|abroad|foreign|velinaad|\bvisa\b|\btour\b",
    "children": r"குழந்தை|மகன்|மகள்|பிள்ளை|சந்தான|kuzhandh|kulandh|\bchild|\bbaby\b|\bson\b|daughter|pregnan|"
                r"santhana",
    "parents": r"பெற்றோர்|அப்பா(?!டா)|அம்மா|தாய்(?!மொழி)|தந்தை|\bappa\b|\bamma\b|parents|father|mother|\bthaai|thandhai",
    "remedy": r"பரிகார|கோவில|கோயில|வழிபா|பூஜை|மந்திர|parih?aa?ram|parig?h?aa?ram|remed|temple|\bkovil|\bkoil\b|"
              r"pooja|puja|mantra",
    "dosham": r"தோஷ|dosh",
}
_TOPIC_RES = {topic: re.compile(pattern, re.IGNORECASE) for topic, pattern in _TOPICS.items()}
TOPIC_NAMES = tuple(sorted(_TOPICS))


def topics(text: str) -> set[str]:
    """The life topics a question is about: topics("Sari next new house vangalama") -> {"house"};
    topics("En husband velai epdi irkum") -> {"marriage", "job"}; topics("Dasa eppadi?") -> set()."""
    return {topic for topic, pattern in _TOPIC_RES.items() if pattern.search(text or "")}


def repeats(chip: str, vector, other: str, other_vector) -> bool:
    """AstroTamil's rule (item 2, 30 Nov 2026, Prem agreed): a chip on a topic already asked is a repeat, whatever
    the kind of ask or the script. The 28 Nov rule (same topic AND same kind of ask) let "புதிய வீடு எப்போது?"
    through after "Sari next new house vangalama". The word topics decide when both sides have one: shared -> a
    repeat, different -> never (an embedding scores "Veedu eppo?" ~ "Velai eppo?" high). Meaning decides only
    when a side has no word topic ("what is my lagnam" ~ "my lagnam pathi sollunga")."""
    mine, theirs = topics(chip), topics(other)
    if mine and theirs:
        return bool(mine & theirs)
    if vector is None or other_vector is None:
        return False
    return cos(vector, other_vector) >= SAME_TOPIC


def _unit(vector: list[float]) -> array | None:
    norm = math.sqrt(sum(x * x for x in vector))
    return array("f", (x / norm for x in vector)) if norm else None


def _in_flight(task: asyncio.Task | None) -> bool:
    """A task still running on this event loop (one from a loop that has closed is never waited on)."""
    if task is None or task.done():
        return False
    try:
        return task.get_loop() is asyncio.get_running_loop()
    except RuntimeError:
        return False


async def _embed(tenant_id: str, texts: list[str]) -> None:
    try:
        vectors = await memory_embed.embed(texts, "query", tenant_id, retries=False)
    except Exception as exc:
        logger.warning("chip repeats: embedding failed for %d text(s) (%s)", len(texts), type(exc).__name__)
        vectors = [None] * len(texts)
    finally:   # also on a cancel: nothing is left marked under way
        for text in texts:
            _PENDING.pop((tenant_id, text), None)
    for text, vector in zip(texts, vectors):
        unit = _unit(vector) if vector else None
        if unit is not None:
            _CACHE[(tenant_id, text)] = unit
            _CACHE.move_to_end((tenant_id, text))
    while len(_CACHE) > CACHE_MAX:
        _CACHE.popitem(last=False)


def prefetch(tenant_id: str, texts: list[str]) -> None:
    """Start embedding the texts not cached or under way, in one call, and return at once. Call it with the
    person's questions before the model writes, so only the chips are left to embed after."""
    missing = [t for t in dict.fromkeys(texts) if t and (tenant_id, t) not in _CACHE
               and not _in_flight(_PENDING.get((tenant_id, t)))]
    if not missing:
        return
    task = asyncio.ensure_future(_embed(tenant_id, missing))
    for text in missing:
        _PENDING[(tenant_id, text)] = task


async def vectors(tenant_id: str, texts: list[str]) -> list:
    """One unit vector per text, or None (failed, or slower than WAIT_SECONDS: only the copy check then).
    Never raises."""
    prefetch(tenant_id, texts)
    tasks = {task for t in texts if _in_flight(task := _PENDING.get((tenant_id, t)))}
    if tasks:
        await asyncio.wait(tasks, timeout=WAIT_SECONDS)   # a slow call keeps going and fills the cache later
    out = []
    for text in texts:
        vector = _CACHE.get((tenant_id, text))
        if vector is not None:
            _CACHE.move_to_end((tenant_id, text))
        out.append(vector)
    return out
