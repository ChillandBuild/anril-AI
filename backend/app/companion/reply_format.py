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
MAX_BUBBLE_CHARS = 300     # the hard cap (Prem, 7 Dec 2026): too much text loses middle sentences, never the first or last
CRISIS_CHARS = 220         # a crisis reply: one short care bubble, then the helpline in its own bubble
CHIPS = 2
MAX_BUTTONS = 6
MAX_CHIP_CHARS = 80
CHIP_IDEAS = 4      # ideas the model writes, so a repeat dropped by code still leaves a pair
ASKED_DAYS = 7      # a chip never repeats what the person asked in this many days
ASKED_MAX = 30      # the newest of those questions, checked against the chips
ASKED_CHARS = 120   # each cut to this (a long message is no chip anyone would repeat word for word)
WINDOW_CHARS = 200  # the [window: ...] line of a when answer (prompt.WINDOW_RULE), cut to this
REMEDY_CHARS = 200  # the [remedy: ...] line that goes with it (prompt.REMEDY_LINE), cut to this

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


CHIP_AUDIENCE_NOTE = (
    " After each question write who it fits, in braces: {all}, {unmarried}, {married}, {has_children}, {working} or "
    "{business}, judged only by what this chat shows about their life ({all} when it fits anyone). Never a question "
    "about a remedy, a gemstone or a muhurtham.")


def format_block(fmt: ReplyFormat, window: str | None = None, chip_audience: bool = False) -> str:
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
        steps.append(f"[window: ...] and [remedy: ...], each on a line of its own, exactly as [{window}] above says. "
                     "Never leave them out.")
    steps.append(
        f"The reply: a real answer is 2 to {MAX_BUBBLES} chat bubbles, with a line holding only --- between bubbles, "
        f"of different lengths: one fuller bubble of 5 to 7 lines (at most {BUBBLE_CHARS} characters) and the others "
        f"shorter, 4 to 5 lines (about {SHORT_BUBBLE_CHARS} characters): never more than "
        f"{BUBBLE_CHARS + (MAX_BUBBLES - 1) * SHORT_BUBBLE_CHARS} characters in all. Together they hold the answer, the chart "
        "reason in simple words and practical advice" + (" (the remedy is only in [remedy: ...])" if window else
                                                          " and one simple remedy") + ". Split only at sentence ends. "
        + ("The app puts the [window: ...] line at the top of the first bubble and the [remedy: ...] line at the end "
           "of the last, so make the first bubble a shorter one and a later bubble the fuller one. " if window else "") +
        "Ok, thanks "
        "or a greeting gets 1 short bubble and no button. No headings, lists or bold.")
    steps.append(
        f"Last line: [chips: question | question | question | question]: {CHIP_IDEAS} short follow-up "
        "questions they might tap next, as they would type them, in their own language and script, at most 6 "
        "words each. Each on a different subject from this question and from each other: never a subject they "
        "already asked about, in any wording or script. Always write them, whatever the tag: after a "
        "greeting, a question back or a decline too. If they are distressed or frightened, make them gentle."
        + (CHIP_AUDIENCE_NOTE if chip_audience else ""))
    numbered = "\n".join(f"{n}. {step}" for n, step in enumerate(steps, 1))
    return ("[REPLY FORMAT]\nAfter [mood] and [used], write:\n" + numbered +
            "\nNever show tags, button ids or chips inside a bubble.")


def _tag_re(name: str) -> re.Pattern:
    """'[chips: a | b]', or one the model left open at its line end ('[chips: a | b', eval 7 Dec): both are tags."""
    return re.compile(r"[ \t]*\[\s*" + name + r"\s*:([^\]\n]*)(?:\]|(?=\n)|\Z)[ \t]*", re.IGNORECASE)


_TAG, _BUTTON, _CHIPS, _WINDOW = _tag_re("tag"), _tag_re("button"), _tag_re("chips"), _tag_re("window")
_REMEDY = _tag_re("remedy")
_CODE_NOTE = _tag_re(r"code\s+note")
_TAG_LINE = re.compile(r"^[ \t]*\[\s*(?:chips|button|tag|window|remedy|mood|used|code\s+note)\s*:", re.IGNORECASE)
_ONLY_TAGS = re.compile(r"[ \t]*(?:\[[^\]\n]*\]?[ \t]*)+")   # the whole line is tags, no reply text after them
_SEPARATOR = re.compile(r"^[ \t]*-{3,}[ \t]*$", re.MULTILINE)
_BLANK_LINE = re.compile(r"\n[ \t]*\n")


def strip_tags(text: str) -> str:
    """'Vanakkam [button: x] Karthik.\\n[chips: a | b]' -> 'Vanakkam Karthik.' Each line stripped."""
    for pattern in (_TAG, _BUTTON, _CHIPS, _WINDOW, _REMEDY, _CODE_NOTE):
        text = pattern.sub(" ", text or "")
    return "\n".join(line.strip() for line in text.splitlines()).strip()


def drop_format_tags(text: str | None) -> str | None:
    """A reply sent without a reply_format never shows its tag, button or chips slots: they mean nothing there.
    Example: '[tag: off_topic] Sorry, I only read charts.' -> 'Sorry, I only read charts.'"""
    for pattern in (_TAG, _BUTTON, _CHIPS):
        if text and pattern.search(text):
            text = "\n".join(_without(text, pattern))
    return text


def drop_code_notes(text: str | None) -> str | None:
    """Strip any [code note: ...] tag written by the model so the person never sees one.
    Example: 'சரிங்க. [code note: test]' -> 'சரிங்க.'."""
    if not text or not _CODE_NOTE.search(text):
        return text
    return "\n".join(_without(text, _CODE_NOTE))


def copy_key(text: str) -> str:
    """'kalyanam  eppo ?' and 'Kalyanam eppo?' -> one key: no case, spaces or punctuation. Letters and marks
    stay, so Tamil vowel signs count: 'வேலை எப்படி?' (job) and 'வலி எப்படி?' (pain) stay apart."""
    text = unicodedata.normalize("NFC", (text or "").casefold())   # one form for Tamil vowel signs
    return "".join(c for c in text if unicodedata.category(c)[0] not in "PZS")


def place_lines(text: str | None) -> str | None:
    """Both slots of a when / yes-no answer put in place: the [window: ...] line first, the [remedy: ...] line last."""
    return place_remedy(place_window(text))


def fit_bubbles(bubbles: list[str], max_bubbles: int) -> list[str]:
    """At most max_bubbles, losing nothing: the trailing ones are joined into the last. Used when code puts a
    bubble of its own first (a clash, AstroTamil 9 Dec). (['a', 'b', 'c'], 2) -> ['a', 'b\nc']."""
    keep = max(1, max_bubbles)
    if len(bubbles) <= keep:
        return list(bubbles)
    return [*bubbles[:keep - 1], "\n".join(bubbles[keep - 1:])]


def split_verdict(text: str | None) -> str | None:
    """The verdict word on a line of its own, the period on the next (AstroTamil 9 Dec, point 4), at the first line
    that opens with a verdict or a no-sign opener: 'நல்ல வாய்ப்பு இருக்கு: ராகு தசை…' -> 'நல்ல வாய்ப்பு இருக்கு\nராகு தசை…';
    'இப்போ தெளிவான அறிகுறி இல்ல; அடுத்த நல்ல காலம்: X' -> two lines. A when answer ('<period>: வாய்ப்பு அதிகம்') is left."""
    if not text:
        return text
    return _verdict_head().sub(r"\1\n", text, count=1)


_VERDICT_HEAD: re.Pattern | None = None


def _verdict_head() -> re.Pattern:
    global _VERDICT_HEAD
    if _VERDICT_HEAD is None:   # built on first use: packs.astrology imports this module's neighbours
        from app.companion.packs.astrology import NO_SIGN_LINES
        from app.companion.prompt import VERDICT_LABELS
        heads = sorted({*VERDICT_LABELS, *(opener for opener, _ in NO_SIGN_LINES)}, key=len, reverse=True)
        _VERDICT_HEAD = re.compile(r"^(" + "|".join(map(re.escape, heads)) + r")[ \t]*[:;][ \t]*(?=\S)", re.M)
    return _VERDICT_HEAD


def place_window(text: str | None) -> str | None:
    """A when answer's [window: ...] slot (prompt.WINDOW_RULE) becomes its first line, wherever the model wrote it:
        '[tag: counted]\n4ம் அதிபதி சூரியன்...\n[window: செவ்வாய் தசை - சுக்கிர புத்தி, மே 2027: வாய்ப்பு அதிகம்]'
        -> '[tag: counted]\nசெவ்வாய் தசை - சுக்கிர புத்தி, மே 2027: வாய்ப்பு அதிகம்\n4ம் அதிபதி சூரியன்...'
    Only the first non-empty window is used ("none" counts as empty), cut to WINDOW_CHARS; a line of the reply that
    copies it word for word is dropped. No window: the text without the tag. Why code places it: told to answer
    first, flash-lite opened with the house reason anyway (3 of 10 timing answers, 28 Nov 2026)."""
    found = _place(text, _WINDOW, WINDOW_CHARS)
    if found is None:
        return text
    line, lines = found
    first = next((i for i, row in enumerate(lines) if strip_tags(row) and not _SEPARATOR.match(row)), len(lines))
    return "\n".join(lines[:first] + [line] + lines[first:]) if line else "\n".join(lines)


def put_first(text: str, line: str) -> str:
    """A line code writes to open the reply, before the window line, after any leading tags:
    put_first('[tag: counted]\nவாய்ப்பு அதிகம்\nஉங்க 7ம் இடம்…', 'கணவர் பற்றி…')
    -> '[tag: counted]\nகணவர் பற்றி…\nவாய்ப்பு அதிகம்\nஉங்க 7ம் இடம்…'."""
    lines = (text or "").split("\n")
    first = next((i for i, row in enumerate(lines) if strip_tags(row) and not _SEPARATOR.match(row)), len(lines))
    return "\n".join(lines[:first] + [line] + lines[first:])


def drop_window(text: str | None) -> str | None:
    """Remove every [window: ...] tag when the question is not a when/yes-no prediction, leaving
    everything else (including [remedy: ...]).
    Example: '[window: சனி தசை - புதன் புத்தி, டிசம்பர் 2029: வாய்ப்பு அதிகம்]\\nஉங்க குணம்...' -> 'உங்க குணம்...'."""
    if not text or not _WINDOW.search(text):
        return text
    return "\n".join(_without(text, _WINDOW))


def drop_remedy(text: str | None) -> str | None:
    """Every [remedy: ...] tag out, everything else kept (a remedy line with no remedy in it is replaced by code)."""
    if not text or not _REMEDY.search(text):
        return text
    return "\n".join(_without(text, _REMEDY))


def place_remedy(text: str | None) -> str | None:
    """The [remedy: ...] slot becomes the last line the person sees (end of the last bubble), wherever the model
    wrote it; a line copying it word for word is dropped. 'Guru 8th la.\n[remedy: வியாழன் குரு வழிபாடு]\n[chips: a | b]'
    -> 'Guru 8th la.\nவியாழன் குரு வழிபாடு\n[chips: a | b]' (before the chips line: a line after it would become
    a bubble of its own). Code places it so a repeat question can get the saved remedy back (verdicts.py)."""
    found = _place(text, _REMEDY, REMEDY_CHARS)
    if found is None:
        return text
    line, lines = found
    last = max((i for i, row in enumerate(lines) if strip_tags(row) and not _SEPARATOR.match(row)), default=-1)
    return "\n".join(lines[:last + 1] + [line] + lines[last + 1:]) if line else "\n".join(lines)


def _place(text: str | None, pattern: re.Pattern, limit: int) -> tuple[str | None, list[str]] | None:
    """(the slot's value or None, text's lines without the slot or a line copying it); None = no such slot."""
    if not text or not pattern.search(text):
        return None
    line, lines = _first(pattern, text, limit), _without(text, pattern)
    if line is not None:
        key = copy_key(line)
        lines = [row for row in lines if copy_key(row) != key]
    return line, lines


def window_of(text: str | None) -> str | None:
    """The first non-empty [window: ...] value, as place_window would show it: '[window: none] x' -> None."""
    return _first(_WINDOW, text, WINDOW_CHARS)


def remedy_of(text: str | None) -> str | None:
    """The first non-empty [remedy: ...] value, as place_remedy would show it."""
    return _first(_REMEDY, text, REMEDY_CHARS)


def with_window(text: str, line: str) -> str:
    """Every [window: ...] in text taken out (a line left empty goes too) and [window: line] added at the end,
    for place_window to put first. Used to give a repeat question its saved verdict (verdicts.py)."""
    return "\n".join(_without(text, _WINDOW) + [f"[window: {line}]"])


def with_remedy(text: str, line: str) -> str:
    """The same for [remedy: ...]: a repeat question gets its saved remedy back (verdicts.py)."""
    return "\n".join(_without(text, _REMEDY) + [f"[remedy: {line}]"])


def _first(pattern: re.Pattern, text: str | None, limit: int) -> str | None:
    for value in _values(pattern, text or ""):
        value = " ".join(value.split())
        if value and value.casefold() != "none":
            return value[:limit]
    return None


def _without(text: str, pattern: re.Pattern) -> list[str]:
    """text's lines with every such slot taken out; a line left empty by that goes too."""
    lines = []
    for row in text.split("\n"):
        if pattern.search(row):
            row = pattern.sub(" ", row).strip()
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
    if len(bubbles) > MAX_BUBBLES or any(len(b) > MAX_BUBBLE_CHARS for b in bubbles):
        bubbles = _capped("\n".join(parts))
    return bubbles


def _fits(sentences: list[tuple[str, str]], limit: int = MAX_BUBBLE_CHARS) -> bool:
    return len(_pack([_join(sentences)], limit)) <= MAX_BUBBLES


def _join(sentences: list[tuple[str, str]]) -> str:
    return "".join(s + gap for s, gap in sentences).strip()


def _capped(text: str) -> list[str]:
    """Too much for MAX_BUBBLES bubbles of MAX_BUBBLE_CHARS (eval 7 Dec: 367, 343 and 301): the longest middle
    sentences go, one at a time, until it fits. The first two (the answer and its reason) and the last (the remedy,
    placed last by place_remedy) always stay. Then spread evenly as _balanced does. A single sentence longer than
    the cap still stays whole (cutting inside a sentence reads worse)."""
    sentences = _sentences(text)
    while not _fits(sentences) and len(sentences) > 3:
        middle = range(2, len(sentences) - 1)
        drop = max(middle, key=lambda i: len(sentences[i][0]))
        sentences = sentences[:drop] + sentences[drop + 1:]
    return _balanced(_join(sentences))


def drop_sentences(text: str, drop) -> str:
    """text without the sentences `drop` flags, line breaks kept; '' when nothing is left.
    Example: drop_sentences('சரிங்க. உங்க ஜாதகத்துல சனி 6ல்.', is_chart_talk) -> 'சரிங்க.'."""
    pieces, prose, kept_any = [], [], False
    for line in (text or "").split("\n") + [None]:
        if line is not None and not (_TAG_LINE.match(line) and _ONLY_TAGS.fullmatch(line)):
            prose.append(line)
            continue
        if prose:   # a run of reply lines: sentence by sentence
            kept = _drop_in("\n".join(prose), drop)
            kept_any = kept_any or bool(_SEPARATOR.sub("", kept).strip())   # a lone "---" is no reply (eval 7 Dec)
            pieces += [kept] if kept else []
            prose = []
        if line is not None:   # a tag line ("[chips: a? | b?]") stays whole: cut at "?" it lost its "]" (eval 7 Dec)
            pieces.append(line.strip())
    return "\n".join(pieces) if kept_any else ""


def _drop_in(text: str, drop) -> str:
    out = ""
    for s, gap in _sentences(text):
        if _SEPARATOR.fullmatch(s.strip()):   # a bubble break stays on a line of its own (eval 7 Dec: "விவேக். ---")
            out = out.rstrip() + "\n---\n"
        elif not drop(s):
            out += s + gap
    return out.strip()


def crisis_bubbles(text: str, drop=None) -> list[str]:
    """A crisis reply's own shape: one care bubble of at most CRISIS_CHARS (its first sentences), then the
    helpline sentence(s) in a bubble of their own. drop: a test for sentences that don't belong in a crisis
    (the astrology pack passes its chart-talk test), dropped first.
    Example: 'நீங்க தனியா இல்ல. உங்க ஜாதகத்துல சனி... Tele-MANAS 14416-க்கு அழையுங்க.' ->
    ['நீங்க தனியா இல்ல.', 'Tele-MANAS 14416-க்கு அழையுங்க.']."""
    sentences = [s.strip() for s, _ in _sentences(text or "") if s.strip()]
    helpline = [s for s in sentences if "14416" in s]
    care, size = [], 0
    for s in sentences:
        if s in helpline or (drop is not None and drop(s)):
            continue
        if care and size + 1 + len(s) > CRISIS_CHARS:
            break
        care.append(s)
        size += len(s) + (1 if care[:-1] else 0)
    return [b for b in (" ".join(care), " ".join(helpline)) if b]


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
            chip = _CHIP_TAG.sub("", part.strip()).rstrip("›>").strip()
            if (chip and chip.casefold() != "none" and len(chip) <= MAX_CHIP_CHARS
                    and chip.casefold() not in {c.casefold() for c in ideas}):
                ideas.append(chip)
        return ideas[:CHIP_IDEAS]
    return []


_CHIP_TAG = re.compile(r"\s*\{\s*([A-Za-z_]*)\s*\}\s*$")


def chip_tags(text: str | None) -> dict[str, str]:
    """Who each chip idea is for, as the model tagged it ('[chips: Kalyanam eppo? {unmarried} | Panam?]' ->
    {'Kalyanam eppo?': 'unmarried', 'Panam?': 'all'}). No tag -> 'all'. Which tags count is the pack's call."""
    tags: dict[str, str] = {}
    for value in _values(_CHIPS, text or ""):
        for part in value.split("|"):
            m = _CHIP_TAG.search(part.strip())
            chip = _CHIP_TAG.sub("", part.strip()).rstrip("›>").strip()
            if chip:
                tags.setdefault(chip, (m.group(1).lower() if m and m.group(1) else "all"))
        break
    return tags


def read_format(text: str, fmt: ReplyFormat) -> Shaped:
    """The reply (mood/used tags already removed) -> Shaped. Invalid button/tag -> None. chips: the ideas,
    not yet checked for repeats (the engine does that)."""
    ids = fmt.ids()
    button = next((v.lower() for v in _values(_BUTTON, text) if v.lower() in ids), None)
    tag = next((v.lower() for v in _values(_TAG, text) if v.lower() in GENERIC_TAGS or v.lower() in ids), None)
    return Shaped(bubbles=_bubbles(strip_tags(text)), chips=_chips(text), button=button, tag=tag)


def finalize(shaped: Shaped, fmt: ReplyFormat, *, small_talk: bool, handed_off: bool, failed: bool,
             fallback_text: str, text: str = "") -> Shaped:
    """Code-side rules over what the model wrote. text: the reply read_format was given, used only when
    no bubble came out of it; a lone '---' is nothing, so that reply has failed. The handoff button ("astrologer")
    shows only when the model picks it: an answer from its own reading no longer gets it added (AstroTamil's
    answer rules, 3 Dec 2026: offer the astrologer only for secret or very personal matters, pooja, or when asked;
    from 23 Nov to 3 Dec every own reading got it, 9 of 14 eval replies)."""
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
        joined = "\n".join(shaped.bubbles)
        # "I feel very sad" counts as small talk too (no book answers it): never merged past the cap (eval 7 Dec)
        bubbles = [joined] if len(joined) <= MAX_BUBBLE_CHARS else _bubbles("\n---\n".join(shaped.bubbles))
        shaped = shaped._replace(bubbles=bubbles, button=None if shaped.button in handoff else shaped.button)
    tag = shaped.tag or ("greeting" if small_talk else "counted")
    if shaped.button and tag != "counted":
        tag = shaped.button   # "[tag: ask_back] [button: helpline]" is a helpline reply: the button names its kind
    chips = shaped.chips   # the ideas, whatever the tag: chip_pair makes them exactly 2
    return Shaped(shaped.bubbles, chips, shaped.button, tag)
