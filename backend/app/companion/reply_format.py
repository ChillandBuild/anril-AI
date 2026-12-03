"""The opt-in "reply format": a reply as short chat bubbles, plus follow-up chips, an optional button and a tag.

Pure functions, no I/O. Switched on per request (ServerChatIn.reply_format); without it nothing here runs.
Generic on purpose: the button ids and when to show them come from the request, never from code.

Example, with buttons porutham / astrologer (handoff) / helpline. The model writes, after [mood] [used]:
    [tag: counted] [button: porutham]
    Karthik, unga 7th house la Guru irukku.
    ---
    Porutham paartha innum theliva sollalaam.
    [chips: Kalyanam eppo nadakkum? | Velai eppadi irukkum?]
read_format -> bubbles ["Karthik, unga 7th house la Guru irukku.", "Porutham paartha innum theliva sollalaam."],
chips ["Kalyanam eppo nadakkum?", "Velai eppadi irukkum?"], button "porutham", tag "counted".
finalize then applies the code-side rules (a failed call, a Strict hand-off). Every reply gets its 2 chips
afterwards (chip_pair.py): the ideas here first, a fallback ladder when they run short.

A when answer may carry a [window: ...] line (prompt.WINDOW_RULE): place_window puts it first, the engine calls it.

Chips: the model writes up to CHIP_IDEAS ideas on every reply (a greeting, a question back and a hand-off too)
and the engine shows exactly CHIPS (chip_pair.py): the first that repeats no question the person already asked
(chip_repeats.py, by meaning), then the one on the most different subject. Those questions ride on ReplyFormat.asked
(set by the engine, never by the request) and are NOT listed in the prompt: listed, flash-lite copied them
back as chips (41% of 196 ideas repeated one, against 24% of 184 unlisted; chips eval, 28 Nov 2026).
"""
import re
import unicodedata
from typing import Annotated, NamedTuple

from pydantic import (BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints, field_validator,
                      model_validator)

from app.companion.prompt import fence

GENERIC_TAGS = ("counted", "ask_back", "greeting", "off_topic", "need_details")
RESERVED_IDS = GENERIC_TAGS + ("none", "failed", "handoff")   # tags code sets itself
MAX_BUBBLES = 3
# AstroTamil's app team: ~110 Tamil characters fill 3 lines on a normal phone (30 Nov), so ~37 a line.
# Their answer rules (3 Dec): 2-3 bubbles, one fuller of 5-7 lines, the others 4-5 lines.
BUBBLE_CHARS = 260         # 7 lines: the fuller bubble, and the cap code packs to
SHORT_BUBBLE_CHARS = 170   # 4-5 lines: the shorter bubbles (asked for in the prompt, not enforced)
CHIPS = 2
MAX_BUTTONS = 6
MAX_CHIP_CHARS = 80
CHIP_IDEAS = 4      # ideas the model writes, so a repeat dropped by code still leaves a pair
ASKED_DAYS = 7      # a chip never repeats what the person asked in this many days
ASKED_MAX = 30      # the newest of those questions, checked against the chips
ASKED_CHARS = 120   # each cut to this (a long message is no chip anyone would repeat word for word)
WINDOW_CHARS = 200  # the [window: ...] line of a when answer (prompt.WINDOW_RULE), cut to this

ButtonId = Annotated[str, StringConstraints(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")]
When = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ButtonSpec(BaseModel):
    """One button the app can show under a reply. id and its meaning are the business's, e.g.
    {"id": "astrologer", "when": "the question is very personal", "handoff": true}."""
    model_config = ConfigDict(extra="forbid")
    id: ButtonId
    when: When          # business text: fenced in the prompt
    handoff: bool = False   # the button a Strict character's hand-off points to (at most one)

    @field_validator("id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value in RESERVED_IDS:
            raise ValueError(f"button id '{value}' is reserved; pick another")
        return value


class ReplyFormat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    buttons: list[ButtonSpec] = Field(default_factory=list, max_length=MAX_BUTTONS)
    questions_left: int | None = Field(None, ge=0)   # the app's count; chips show at 0 too (Prem, 30 Nov 2026)
    _asked: list[str] = PrivateAttr(default_factory=list)   # set by the engine (with_asked), never by the request

    @model_validator(mode="after")
    def _ids_unique_one_handoff(self) -> "ReplyFormat":
        ids = [b.id for b in self.buttons]
        if len(set(ids)) != len(ids):
            raise ValueError("button ids must be unique")
        if sum(b.handoff for b in self.buttons) > 1:
            raise ValueError("at most one button may have handoff: true")
        return self

    def ids(self) -> set[str]:
        return {b.id for b in self.buttons}

    @property
    def asked(self) -> list[str]:
        """The questions this person asked in the last ASKED_DAYS days, oldest first. [] until set."""
        return self._asked

    def with_asked(self, questions: list[str]) -> "ReplyFormat":
        """A copy carrying the person's questions (oldest first), each once at its newest place, cut to
        ASKED_CHARS, the newest ASKED_MAX: with_asked(["Velai?", "kalyanam eppo", "velai?"]).asked ->
        ["kalyanam eppo", "velai?"]."""
        newest, seen = [], set()
        for question in reversed(questions):
            text = " ".join((question or "").split())[:ASKED_CHARS].strip()
            if text and text.casefold() not in seen:
                seen.add(text.casefold())
                newest.append(text)
        copy = self.model_copy()
        copy._asked = list(reversed(newest[:ASKED_MAX]))
        return copy


class Shaped(NamedTuple):
    bubbles: list[str]
    chips: list[str]
    button: str | None
    tag: str | None


def format_block(fmt: ReplyFormat, window: str | None = None) -> str:
    """The [REPLY FORMAT] prompt section (goes right after [OUTPUT]). window: the name of the prompt section that
    asks for a [window: ...] line ("TIME WINDOW" or "VERDICT"), made a numbered step of its own. Replay 30 Nov:
    with the window rule only in its own section, the numbered steps below won and the line was left out in about
    half the replies (when questions too)."""
    tags = ("counted = a real answer to their question; ask_back = you only ask something you need before "
            "answering; greeting = hello, thanks, ok, small talk; off_topic = not your subject, or you decline; "
            "need_details = you need their details or another person's profile first")
    if fmt.buttons:
        tags += "; or a button id when the reply only points them to that button"
        buttons = ("2. [button: ID] or [button: none]. At most one. Buttons (id: when, set by the business):\n"
                   + "\n".join(f"- {b.id}: {' '.join(fence(b.when).split())}" for b in fmt.buttons))
    else:
        buttons = "2. [button: none]"
    steps = [f"[tag: X]. X: {tags}.", buttons.split(". ", 1)[1]]
    if window:
        steps.append(f"[window: ...] on a line of its own, exactly as [{window}] above says. Never leave it out.")
    steps.append(
        f"The reply: a real answer is 2 to {MAX_BUBBLES} chat bubbles, with a line holding only --- between bubbles, "
        f"of different lengths: one fuller bubble of 5 to 7 lines (at most {BUBBLE_CHARS} characters) and the others "
        f"shorter, 4 to 5 lines (about {SHORT_BUBBLE_CHARS} characters): never more than "
        f"{BUBBLE_CHARS + (MAX_BUBBLES - 1) * SHORT_BUBBLE_CHARS} characters in all. Together they hold the answer, the chart "
        "reason in simple words, practical advice and one simple remedy. Split only at sentence ends. "
        + ("The app puts the [window: ...] line at the top of the first bubble, so make the first bubble a "
           "shorter one and a later bubble the fuller one. " if window else "") +
        "Ok, thanks "
        "or a greeting gets 1 short bubble and no button. No headings, lists or bold.")
    steps.append(
        f"Last line: [chips: question | question | question | question]: {CHIP_IDEAS} short follow-up "
        "questions they might tap next, as they would type them, in their own language and script, at most 6 "
        "words each. Each on a different subject from this question and from each other: never a subject they "
        "already asked about, in any wording or script. Always write them, whatever the tag: after a "
        "greeting, a question back or a decline too. If they are distressed or frightened, make them gentle.")
    numbered = "\n".join(f"{n}. {step}" for n, step in enumerate(steps, 1))
    return ("[REPLY FORMAT]\nAfter [mood] and [used], write:\n" + numbered +
            "\nNever show tags, button ids or chips inside a bubble.")


def _tag_re(name: str) -> re.Pattern:
    return re.compile(r"[ \t]*\[\s*" + name + r"\s*:([^\]\n]*)\][ \t]*", re.IGNORECASE)


_TAG, _BUTTON, _CHIPS, _WINDOW = _tag_re("tag"), _tag_re("button"), _tag_re("chips"), _tag_re("window")
_SEPARATOR = re.compile(r"^[ \t]*-{3,}[ \t]*$", re.MULTILINE)
_BLANK_LINE = re.compile(r"\n[ \t]*\n")


def strip_tags(text: str) -> str:
    """'Vanakkam [button: x] Karthik.\\n[chips: a | b]' -> 'Vanakkam Karthik.' Each line stripped."""
    for pattern in (_TAG, _BUTTON, _CHIPS, _WINDOW):
        text = pattern.sub(" ", text or "")
    return "\n".join(line.strip() for line in text.splitlines()).strip()


def copy_key(text: str) -> str:
    """'kalyanam  eppo ?' and 'Kalyanam eppo?' -> one key: no case, spaces or punctuation. Letters and marks
    stay, so Tamil vowel signs count: 'வேலை எப்படி?' (job) and 'வலி எப்படி?' (pain) stay apart."""
    text = unicodedata.normalize("NFC", (text or "").casefold())   # one form for Tamil vowel signs
    return "".join(c for c in text if unicodedata.category(c)[0] not in "PZS")


def place_window(text: str | None) -> str | None:
    """A when answer's [window: ...] slot (prompt.WINDOW_RULE) becomes its first line, wherever the model wrote it:
        '[tag: counted]\n4ம் அதிபதி சூரியன்...\n[window: செவ்வாய் தசை - சுக்கிர புத்தி, மே 2027: வாய்ப்பு அதிகம்]'
        -> '[tag: counted]\nசெவ்வாய் தசை - சுக்கிர புத்தி, மே 2027: வாய்ப்பு அதிகம்\n4ம் அதிபதி சூரியன்...'
    Only the first non-empty window is used ("none" counts as empty), cut to WINDOW_CHARS; a line of the reply that
    copies it word for word is dropped. No window: the text without the tag. Why code places it: told to answer
    first, flash-lite opened with the house reason anyway (3 of 10 timing answers, 28 Nov 2026)."""
    if not text or not _WINDOW.search(text):
        return text
    window, lines = window_of(text), _without_windows(text)
    if window is None:
        return "\n".join(lines)
    key = copy_key(window)
    lines = [line for line in lines if copy_key(line) != key]
    first = next((i for i, line in enumerate(lines) if strip_tags(line) and not _SEPARATOR.match(line)), len(lines))
    return "\n".join(lines[:first] + [window] + lines[first:])


def window_of(text: str | None) -> str | None:
    """The first non-empty [window: ...] value, as place_window would show it: '[window: none] x' -> None."""
    for value in _values(_WINDOW, text or ""):
        value = " ".join(value.split())
        if value and value.casefold() != "none":
            return value[:WINDOW_CHARS]
    return None


def with_window(text: str, line: str) -> str:
    """Every [window: ...] in text taken out (a line left empty goes too) and [window: line] added at the end,
    for place_window to put first. Used to give a repeat question its saved verdict (verdicts.py)."""
    return "\n".join(_without_windows(text) + [f"[window: {line}]"])


def _without_windows(text: str) -> list[str]:
    """text's lines with every [window: ...] taken out; a line left empty by that goes too."""
    lines = []
    for row in text.split("\n"):
        if _WINDOW.search(row):
            row = _WINDOW.sub(" ", row).strip()
            if not row:
                continue
        lines.append(row)
    return lines


def _values(pattern: re.Pattern, text: str) -> list[str]:
    return [v.strip() for v in pattern.findall(text or "")]


_SENTENCE_END = re.compile(r"(?<=[.!?।])[ \t]+|[ \t]*\n+[ \t]*")


def _sentences(part: str) -> list[tuple[str, str]]:
    """'A. B\\nC' -> [('A.', ' '), ('B', '\\n'), ('C', ' ')]: each sentence with what came after it."""
    out, pos = [], 0
    for m in _SENTENCE_END.finditer(part):
        out.append((part[pos:m.start()], "\n" if "\n" in m.group() else " "))
        pos = m.end()
    out.append((part[pos:], " "))
    return [(s, gap) for s, gap in out if s.strip()]


def _pack(parts: list[str], limit: int = BUBBLE_CHARS) -> list[str]:
    """Whole sentences into bubbles of at most `limit` characters, a new bubble at each part. One sentence longer
    than that stays whole (cutting inside a sentence reads worse than a long bubble)."""
    bubbles = []
    for part in parts:
        current, gap = "", ""
        for sentence, after in _sentences(part):
            if current and len(current) + len(gap) + len(sentence) > limit:
                bubbles.append(current)
                current = sentence
            else:
                current = current + gap + sentence if current else sentence
            gap = after
        if current:
            bubbles.append(current)
    return bubbles


def _bubbles(text: str) -> list[str]:
    """The model's bubbles (split at ---, else at blank lines), each cut at sentence ends to fit BUBBLE_CHARS
    (AstroTamil item 3, 30 Nov: a 646-character answer came as one bubble). Too many -> packed again across the
    model's breaks; still too many -> spread evenly over MAX_BUBBLES bubbles (_balanced): no text is ever lost
    (Prem, 30 Nov), so each may pass BUBBLE_CHARS a little, rather than bubble 3 alone growing (eval 3 Dec: bubbles
    of 220, 220 and 455)."""
    parts = _SEPARATOR.split(text) if _SEPARATOR.search(text) else _BLANK_LINE.split(text)
    parts = [_BLANK_LINE.sub("\n", p.strip()) for p in parts if p.strip()]   # a gap inside a bubble closes up
    bubbles = _pack(parts)
    if len(bubbles) > MAX_BUBBLES:
        merged = bubbles[:MAX_BUBBLES - 1] + ["\n".join(bubbles[MAX_BUBBLES - 1:])]
        bubbles = merged if len(merged[-1]) <= BUBBLE_CHARS else _balanced("\n".join(parts))
    return bubbles


def _balanced(text: str) -> list[str]:
    """All of text in at most MAX_BUBBLES bubbles of about equal size, cut at sentence ends: the smallest limit,
    from a third of the text up in steps of 10, that packs it into MAX_BUBBLES. 670 characters -> ~225 each."""
    limit = max(len(text) // MAX_BUBBLES, 1)
    while len(bubbles := _pack([text], limit)) > MAX_BUBBLES:
        limit += 10
    return bubbles


def _chips(text: str) -> list[str]:
    """The chip ideas: '[chips: Eppo? › | velai? | Velai? | none-too-long...]' -> ['Eppo?', 'velai?'], at most
    CHIP_IDEAS, each once (case aside) and at most MAX_CHIP_CHARS. Which CHIPS of them show is chip_pair's;
    [chips: none] -> [] (then chip_pair fills the pair)."""
    for value in _values(_CHIPS, text):
        ideas: list[str] = []
        for part in value.split("|"):
            chip = part.strip().rstrip("›>").strip()
            if (chip and chip.casefold() != "none" and len(chip) <= MAX_CHIP_CHARS
                    and chip.casefold() not in {c.casefold() for c in ideas}):
                ideas.append(chip)
        return ideas[:CHIP_IDEAS]
    return []


def read_format(text: str, fmt: ReplyFormat) -> Shaped:
    """The reply (mood/used tags already removed) -> Shaped. Invalid button/tag -> None. chips: the ideas,
    not yet checked for repeats (the engine does that)."""
    ids = fmt.ids()
    button = next((v.lower() for v in _values(_BUTTON, text) if v.lower() in ids), None)
    tag = next((v.lower() for v in _values(_TAG, text) if v.lower() in GENERIC_TAGS or v.lower() in ids), None)
    return Shaped(bubbles=_bubbles(strip_tags(text)), chips=_chips(text), button=button, tag=tag)


def finalize(shaped: Shaped, fmt: ReplyFormat, *, small_talk: bool, handed_off: bool, failed: bool,
             fallback_text: str, text: str = "", own: bool = False) -> Shaped:
    """Code-side rules over what the model wrote. text: the reply read_format was given, used only when
    no bubble came out of it; a lone '---' is nothing, so that reply has failed. own: the answer came from the model's own reading, not
    the business's files -> it keeps its bubbles and chips and also gets the handoff button ("astrologer"),
    unless the model chose a button itself."""
    if not failed and not shaped.bubbles:
        rest = _SEPARATOR.sub("", strip_tags(text)).strip()   # a lone "---" is not a bubble
        if rest:
            shaped = shaped._replace(bubbles=[rest])
        else:
            failed = True
    if failed:
        return Shaped([fallback_text], [], None, "failed")
    if handed_off:   # the answer is swapped for the hand-off line; its chips still fit the question
        target = next((b.id for b in fmt.buttons if b.handoff), None)
        return Shaped([fallback_text], shaped.chips, target, target or "handoff")
    if small_talk:   # "Ok", thanks, hi: one bubble and never the astrologer button (live 30 Nov, item 3b)
        handoff = {b.id for b in fmt.buttons if b.handoff}
        shaped = shaped._replace(bubbles=["\n".join(shaped.bubbles)],
                                 button=None if shaped.button in handoff else shaped.button)
    tag = shaped.tag or ("greeting" if small_talk else "counted")
    if shaped.button and tag != "counted":
        tag = shaped.button   # "[tag: ask_back] [button: helpline]" is a helpline reply: the button names its kind
    chips = shaped.chips   # the ideas, whatever the tag: chip_pair makes them exactly 2
    button = shaped.button
    if own and button is None and tag == "counted" and not small_talk:
        button = next((b.id for b in fmt.buttons if b.handoff), None)
    return Shaped(shaped.bubbles, chips, button, tag)
