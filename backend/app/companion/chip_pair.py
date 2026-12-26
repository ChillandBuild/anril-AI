"""Every reply with a reply_format shows 2 follow-up chips, or fewer once this person has used up every candidate:
never a repeat (AstroTamil 8 Dec answer 1; until then 2 always, Prem 30 Nov 2026). Neither chip is on a
topic the person asked (or tapped: a tap comes back as their message) in the last 7 days, this message included,
in any script (chip_repeats.py; AstroTamil item 2, 30 Nov: until then chip 1 went on with this reply's topic).

The pair comes down a ladder, each step only when the one above left it short:
  1. the model's own ideas for this reply (4 of them; reply_format.format_block)
  2. the character's starter set in this language: written once by the model from the character's own settings
     (no customer text), in the background the first time step 2 is needed
  3. FLOOR: 4 plain lines per language about the chat itself, only for a character with no starter set in this
     language yet, and only after steps 1-2 left the pair short: they never compete for chip 2 (eval 30 Nov: in
     the ladder, "இது எப்படி வேலை செய்கிறது?" won chip 2 in 7 of 50 replies over the model's own ideas).
Nothing left -> 1 chip or none. up_to_two() is the last word: at most 2, and FLOOR lines only if the ladder failed.

A chip this person was already shown (their last SHOWN_MAX shown chips, kept KEEP_DAYS) is dropped from every step
above (text compared after strip(), case aside), the model's own ideas and FLOOR lines included. The old step
"reuse the chips this person was shown before" is gone.
Reason: AstroTamil 8 Dec: a chip already shown never comes back (7 Dec: 37 of 50 shown chips had been shown before);
their answer 1 (8 Dec evening): when their 30 general questions are used up, 1 chip or none.

Example, the hardest case: Karthik's very first message "வேலை எப்போ கிடைக்கும்?" and the AI call fails.
  1. no ideas  2. Jothidar AI's Tamil starter set: "அரசு வேலை கிடைக்குமா?" (most like his
  question, but asks whether, not when: no repeat) and "கல்யாணம் எப்போ நடக்கும்?" (least like it: chip 2).

Chip 2 is the candidate LEAST like chip 1 and everything asked this week, among those under
chip_repeats.SAME_TOPIC to the question.
No fixed "different topic" line: on 90 real questions (30 Nov) different-topic pairs scored 0.52-0.85
(median 0.67) and same-topic pairs 0.59-0.93 (median 0.76): a 0.6 cut would have thrown out 91% of real
different-topic chips. Ranking works where a cut does not.
"""
import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from app.companion import request_diagnostics
from app.companion import chip_repeats, store
from app.companion.languages import LANGUAGES
from app.companion.packs import chip_audience
from app.companion.prompt import fence
from app.companion.reply_format import CHIPS, MAX_CHIP_CHARS, copy_key
from app.services import ai_reply

logger = logging.getLogger(__name__)

SHOWN_MAX = 200       # the person's past shown chips read (newest first) to keep them from coming back
KEEP_DAYS = 30        # shown chips kept this long (chip_pair.prune, nightly)
SEED_COUNT = 30       # questions in a starter set
SEED_MIN = 10         # fewer starter chips than this in a language -> write a set (background)
SEED_RETRY_SECONDS = 3600
READ_SECONDS = 2.0    # longest the reply waits for the fallback reads

# Last resort, any business: about the chat itself, never about a subject the business may not cover.
FLOOR = {
    "ta": ["நீங்கள் எதில் உதவுவீர்கள்?", "வேறு என்ன கேட்கலாம்?", "இது எப்படி வேலை செய்கிறது?",
           "இன்னும் விளக்கமாக சொல்லுங்கள்"],
    "ta-en": ["Neenga enna help pannuveenga?", "Vera enna kekkalam?", "Idhu eppadi work aagum?",
              "Innum konjam sollunga"],
    "en": ["What can you help me with?", "What else can I ask?", "How does this work?", "Tell me more"],
}
_TAMIL = re.compile(r"[\u0B80-\u0BFF]")
_ENGLISH = re.compile(r"\b(what|when|will|how|is|are|my|the|can|should|do|does|i|which|why|me)\b", re.IGNORECASE)

_seeding: dict[tuple[str, str], float] = {}   # (companion_id, language) -> when a starter set was last asked for
_tasks: set[asyncio.Task] = set()


def chip_language(companion: dict, message: str) -> str:
    """The language the chips are in: the app's reply_language for this reply, else the message's own script.
    ({}, "வேலை எப்போ?") -> "ta"; ({}, "velai eppo") -> "ta-en"; ({}, "When will I marry?") -> "en";
    a message with neither ("hi") -> the character's language."""
    if companion.get("reply_language_code"):
        return companion["reply_language_code"]
    text = message or ""
    found = ai_reply._detect_lang(text)   # the reply's own check: script, then its Tanglish word list
    if found == "tanglish":
        return "ta-en"
    if found != "en" or _ENGLISH.search(text):
        return found
    return companion.get("language") or "ta-en"   # Latin letters with no sign either way ("hi", "ok")


def _fits(text: str, language: str) -> bool:
    """Tamil chips for Tamil, Latin-letter chips for Tanglish and English (the two can't be told apart well)."""
    if language == "ta":
        return bool(_TAMIL.search(text))
    return language not in ("ta-en", "en") or not _TAMIL.search(text)


def _alike(a, b) -> float:
    return chip_repeats.cos(a, b) if a is not None and b is not None else 1.0


def _fresh(text: str, vector, against: list[tuple[str, object]], against_keys: set[str]) -> bool:
    key = copy_key(text)
    return bool(key) and key not in against_keys and not any(chip_repeats.repeats(text, vector, o, ov)
                                                             for o, ov in against)


def pair(tiers: list[list[tuple[str, object]]], asked: list[tuple[str, object]], question_vector, *,
         strict: bool) -> list[str]:
    """Up to 2 chips out of the tiers (each a list of (text, unit vector or None)), none repeating `asked`.
    Chip 1: tier 1's first fresh idea (the model writes the deeper one first); with none, the fresh candidate
    most like the question in the first tier that has one. Chip 2: in tier order, among the fresh candidates under
    SAME_TOPIC to the question, the one least like anything known: chip 1 and every question asked this week
    (eval 30 Nov: ranking by the question alone picked "ஆரோக்கியம் பற்றி சொல்லுங்க" for an abroad question from
    someone who had asked "Health condition epdi irkum" days before; the 7-day check misses some cross-script
    repeats, and this keeps chip 2 away from them). strict=False: with none under it,
    the next fresh candidate in tier order (also what happens with no vectors at all)."""
    asked_keys = {copy_key(o) for o, _ in asked}
    tiers = [[c for c in tier if _fresh(c[0], c[1], asked, asked_keys)] for tier in tiers]
    first = None
    for n, tier in enumerate(tiers):
        if tier:
            first = tier[0] if n == 0 or question_vector is None else max(
                tier, key=lambda c: _alike(c[1], question_vector) if c[1] is not None else -1.0)
            break
    if first is None:
        return []
    rest = [[c for c in tier if c is not first and _fresh(c[0], c[1], [first], {copy_key(first[0])})]
            for tier in tiers]
    known = [first[1]] + [v for _, v in asked if v is not None]   # chip 1 and everything asked this week

    def nearest(c) -> float:
        return max(_alike(c[1], v) for v in known)
    for tier in rest:
        away = [c for c in tier if _alike(c[1], question_vector) < chip_repeats.SAME_TOPIC]   # None: 1.0
        if away:
            return [first[0], min(away, key=nearest)[0]]
    if strict:
        return [first[0]]
    second = next((c for tier in rest for c in tier), None)
    return [first[0], second[0]] if second else [first[0]]


def up_to_two(chips: list[str] | None, language: str, asked: list[str]) -> list[str]:
    """The final check, on every reply_format reply: at most 2 chips, no doubles. None (the ladder failed: nothing
    could be read) -> FLOOR lines that copy nothing asked, so an outage still leaves something to tap.
    up_to_two([], "en", []) -> [] (everything used up: none, never a repeat; AstroTamil 8 Dec answer 1)."""
    if chips is None:
        floor = FLOOR.get(language) or FLOOR["en"]
        used = {copy_key(t) for t in asked}
        return [line for line in floor if copy_key(line) not in used][:CHIPS]
    return list(dict.fromkeys(c for c in chips if c))[:CHIPS]


async def _read(coro) -> list[str]:
    """A failed or slow read costs that step, never the reply."""
    try:
        return await asyncio.wait_for(coro, READ_SECONDS)
    except Exception as exc:
        logger.warning("chip pair: fallback read failed (%s)", type(exc).__name__)
        return []


def _norm(text: str) -> str:
    return (text or "").strip().casefold()


async def _shown_keys(tenant_id: str, companion: dict, person_id: str | None) -> set[str]:
    """What this person was already shown by this character, normalised (_norm). Nothing known -> empty."""
    if not person_id:
        return set()
    return {_norm(t) for t in await _read(store.shown_chips(tenant_id, companion["id"], person_id, SHOWN_MAX))}


async def _seeds(tenant_id: str, companion: dict, language: str, may_seed: bool,
                 status: set[str] | None = None) -> list[str]:
    """Step 2 of the ladder: the starter set (only the lines in the right script, and that fit the person)."""
    seeds = await _read(store.seed_chips(tenant_id, companion["id"], language))
    if may_seed and len(seeds) < SEED_MIN:
        _schedule_seed(tenant_id, companion, language)
    return [text for text, audience in seeds
            if _fits(text, language) and (status is None or chip_audience.fits(text, audience, status))]


def _fitting(ideas: list[str], tags: dict[str, str] | None, status: set[str] | None) -> list[str]:
    """The model's ideas that fit the person: its own tag AND code's reading of the words must both fit
    (AstroTamil 9 Dec, point 1). status None (not an astrology character) -> all of them."""
    if status is None:
        return ideas
    return [i for i in ideas
            if chip_audience.fits(i, (tags or {}).get(i), status) and chip_audience.fits(i, None, status)]


async def two(tenant_id: str, companion: dict, person_id: str | None, ideas: list[str], asked: list[str],
              language: str, *, may_seed: bool = True, status: set[str] | None = None,
              tags: dict[str, str] | None = None) -> list[str] | None:
    """The ladder (module docstring). asked: the person's questions, cleaned, the newest message last.
    language: chip_language(). may_seed=False: never start a starter-set call (a 503: the server is busy, or
    has no AI key). status: what the chat says of the person's life (packs.chip_audience.status_of), for an
    astrology character; None leaves every chip in. tags: the model's tag per idea (reply_format.chip_tags).
    2 chips, fewer once every candidate was used; None when the ladder failed. Never raises."""
    seed_task = shown_task = None
    ideas = _fitting(ideas, tags, status)
    try:
        shown_task = asyncio.ensure_future(_shown_keys(tenant_id, companion, person_id))
        if len(ideas) < CHIPS:   # sure to need the fallback: read it while the ideas are embedded
            seed_task = asyncio.ensure_future(_seeds(tenant_id, companion, language, may_seed, status))
        vectors = await chip_repeats.vectors(tenant_id, asked + ideas)
        shown = await shown_task

        def unseen(pairs):
            return [c for c in pairs if _norm(c[0]) not in shown]
        asked_pairs = list(zip(asked, vectors[:len(asked)]))
        question_vector = vectors[len(asked) - 1] if asked else None
        top = [unseen(zip(ideas, vectors[len(asked):]))]
        chips = pair(top, asked_pairs, question_vector, strict=True)
        if len(chips) == CHIPS:
            return chips
        seeds = await (seed_task or _seeds(tenant_id, companion, language, may_seed, status))
        texts = list(dict.fromkeys(t for t in seeds if _norm(t) not in shown))
        fill = list(zip(texts, await chip_repeats.vectors(tenant_id, texts)))
        chips = pair(top + [fill], asked_pairs, question_vector, strict=False)
        if len(chips) < CHIPS and not seeds:   # no starter set yet: FLOOR fills, each line once per person
            used = {copy_key(t) for t in chips + asked}
            chips += [line for line in FLOOR.get(language) or FLOOR["en"]
                      if _norm(line) not in shown and copy_key(line) not in used][:CHIPS - len(chips)]
        return chips
    except Exception as exc:
        logger.warning("chip pair: ladder failed (%s)", type(exc).__name__)
        for task in (seed_task, shown_task):
            if task is not None:
                task.cancel()
        return None


# ---- remembering what was shown, and the starter set ---------------------------------------------------

def _background(coro) -> None:
    try:
        with request_diagnostics.capture(False):
            task = asyncio.get_running_loop().create_task(coro)
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    except Exception as exc:
        coro.close()
        logger.warning("chip pair: could not schedule (%s)", type(exc).__name__)


def remember(tenant_id: str, companion_id: str, person_id: str | None, chips: list[str], language: str) -> None:
    """Keeps the pair this person was shown, FLOOR lines included, so it never comes back (two()). Background."""
    if not person_id:
        return
    rows = [{"tenant_id": tenant_id, "companion_id": companion_id, "end_user_id": person_id, "text": c,
             "language": language, "source": "shown"} for c in chips]
    if rows:
        _background(_save(rows))


async def _save(rows: list[dict]) -> None:
    try:
        await store.save_chips(rows)
    except Exception as exc:
        logger.warning("chip pair: save failed (%s)", type(exc).__name__)


def _schedule_seed(tenant_id: str, companion: dict, language: str) -> None:
    key, now = (companion["id"], language), time.monotonic()
    last = _seeding.get(key)
    if language not in LANGUAGES or (last is not None and now - last < SEED_RETRY_SECONDS):
        return
    _seeding[key] = now
    _background(_seed(tenant_id, companion, language))


def seed_prompt(companion: dict, language: str) -> str:
    about = " ".join(fence(" ".join(str(companion.get(f) or "") for f in ("role", "backstory"))).split())[:1500]
    name = fence(companion.get("name") or "")
    return (f"A chat app shows tappable follow-up questions under the replies of \"{name}\""
            f" ({companion.get('industry') or 'general'}). About this character: {about or 'no details'}\n\n"
            f"Write {SEED_COUNT} short questions a customer might type to this character, in "
            f"{LANGUAGES[language]}. "
            "At most 6 words each, as a customer would type them, about many different subjects this character "
            "can help with. No names, no dates. One question per line, no numbering, nothing else.")


def parse_seed(raw: str | None, language: str) -> list[str]:
    """The model's lines -> up to SEED_COUNT clean questions in the right script, each once."""
    out, seen = [], set()
    for line in (raw or "").splitlines():
        text = re.sub(r"^\s*(\d+[.)]|[-*•])\s*", "", line).strip().strip('"')
        key = copy_key(text)
        if text and key and key not in seen and len(text) <= MAX_CHIP_CHARS and _fits(text, language):
            seen.add(key)
            out.append(text)
    return out[:SEED_COUNT]


async def _seed(tenant_id: str, companion: dict, language: str) -> None:
    try:
        raw = await ai_reply._llm_chat([{"role": "user", "content": seed_prompt(companion, language)}],
                                       max_tokens=1200, tenant_id=tenant_id, purpose="companion_chip_seed",
                                       temperature=0.7)
        lines = parse_seed(raw, language)
        if len(lines) >= SEED_MIN:
            await store.save_chips([{"tenant_id": tenant_id, "companion_id": companion["id"], "end_user_id": None,
                                     "text": t, "language": language, "source": "seed"} for t in lines])
            logger.info("chip pair: starter set of %d for %s (%s)", len(lines), companion["id"], language)
        else:
            logger.warning("chip pair: starter set too short (%d lines)", len(lines))
    except Exception as exc:
        logger.warning("chip pair: starter set failed (%s)", type(exc).__name__)


async def prune(now: datetime | None = None) -> None:
    """Deletes shown chips older than KEEP_DAYS (nightly job companion-chips-prune). Raises on a DB error."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=KEEP_DAYS)
    await store.prune_shown_chips(cutoff.isoformat())
