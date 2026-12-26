"""What every agent's memory writer is told on top of Mem0's own prompt, and how its two small labels are read.

Mem0 only ever adds memories, so an old city stays beside the new one. The writer therefore marks a memory that
holds one current fact (``slot``) and names a shown memory that is no longer true (``replaces``), with the part of it
that still holds (``still_true``). The labels are hints: a missing or nonsense label never stops a memory from being
saved, and an old memory only goes when the writer has said what, if anything, is left of it."""
from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping

# Facts with one current value. Children are left out on purpose: "has a son" and "has a daughter" are both true.
SINGLE_SLOTS = ("name", "birth_date", "birth_time", "birth_place", "home_city", "job", "studies", "marital_status")
SLOT_KEY, REPLACES_KEY, SAID_AT_KEY = "anril_slot", "anril_replaces", "anril_said_at"
LOSES_TO_KEY, LOST_WORDS_KEY = "anril_loses_to", "anril_lost_words"
PARTIALLY_OUTDATED_KEY, INVENTED_DATES_KEY = "anril_partially_outdated", "anril_invented_dates"

RULES = f"""Address and family words: words such as bhai, anna, akka, beta, bro or dear often only address or \
nickname someone. Keep such a word exactly as written; never translate it into a relation. Name a relation \
(brother, sister, son, daughter) only when the person stated it. A stated relation always wins over what an \
address word usually means. When the user's own messages or the Existing Memories make it clear which person such a \
word means, say who it is as well, as in "Bro (the one planning the trip)". Say only what the chat says about \
them, never what the word suggests. If it is not clear, keep only the word.

Labels: a memory object may carry three optional fields. They never make something worth saving: whatever \
another rule says not to save stays unsaved.
- "slot": only when the memory is about the user themself (never family or others), the user said it, and it states \
exactly one of these current facts and nothing else: {", ".join(SINGLE_SLOTS)}. Write such a fact as its own memory. \
"Lives in Pune" is home_city; a visit, a plan, a past fact, a question or guess gets no slot. "job" and "studies" \
mean the current main one; never put a label's name in the memory text. Write "Lives in Pune", \
never "home city is Pune". A hometown or native place the user names keeps that word and gets \
no slot, as where someone is from is not always where they live.
- "replaces": a list of Existing Memories ids the user's new message shows are no longer true, fully or in part. \
Adding a fact (a second child, another hobby) replaces nothing, nor does a question, a plan or anything the assistant \
said.
- "still_true": needed with "replaces": the part of that memory still true, copied word for word, or "" if none is. For \
"Works at a bank, has two cats", once they leave the bank: "has two cats"."""


def with_rules(custom: str | None) -> str:
    return f"{custom}\n\n{RULES}" if custom else RULES


def text_key(text: str) -> str:
    """Names a memory by its words without keeping them."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _words(text: str) -> list[str]:
    return re.findall(r"[^\s.,!?;:\"'“”‘’()\[\]…।]+", text.casefold())


def _holds(words: list[str], part: list[str]) -> bool:
    return any(words[i:i + len(part)] == part for i in range(len(words) - len(part) + 1))


def _after_user(words: list[str]) -> list[str] | None:
    """What a sentence about the user says of them, or None when it does not open with them."""
    start = 2 if words[:2] == ["the", "user"] else 1 if words[:1] == ["user"] else 0
    return words[start:] if start else None


def _users_later_half(part: list[str], old: str) -> list[str] | None:
    """The words after "User" in a part that repeats only that word in front of the old memory's last piece: "User is
    from Agra" out of "User is in Pune and is from Agra". The piece has to open with a verb, and nothing before it may
    give that verb another subject, as in "User has a brother who is a doctor and lives in Canada"."""
    whole = _after_user(_words(old))
    piece = _after_user(part) or part
    if whole is None or not 2 <= len(piece) < len(whole) - 1 or whole[-len(piece):] != piece:
        return None
    if whole[-len(piece) - 1] not in ("and", "but") or not _opens_with_a_verb(piece):
        return None                                                  # "and move to Canada" may only be a plan
    # The old memory's own words up to the piece, with its commas: they show where a new clause starts.
    text = re.sub(r"(?<=\d)[:.](?=\d)", " ", old).strip().rstrip(".!…। ")      # 6:15 and 2.5 are not sentence ends
    marks = re.findall(r"[^\s.,!?;:\"'“”‘’()\[\]…।]+|[,.!?;:()\[\]\n…।]", text)
    count, cut = 0, len(marks)
    while count <= len(piece):
        cut -= 1
        count += marks[cut][0] not in _MARKS
    before = marks[2 if marks[0].casefold() == "the" else 1:cut]
    if set(marks[cut:]) & (_MARKS - {","}) or set(piece) & _HEARSAY or not _only_the_user_acts(before):
        return None
    return piece


def _opens_with_a_verb(words: list[str]) -> bool:
    """English only: "now works", "moved", "will travel", but not "move", which may belong to a plan."""
    first = next((w.casefold() for w in words if w.casefold() not in _ADVERBS), "")
    return first in _VERBS or len(first) > 3 and first.endswith(("s", "ed")) and first not in _PEOPLE


def _only_the_user_acts(before: list[str]) -> bool:
    """Whether the first part of a memory, after "User", leaves the user as the one its next verb is about."""
    if [w.casefold() for w in before[:2]] in (["asks", "about"], ["asked", "about"], ["asks", "for"], ["asked", "for"]):
        before = before[1:]                                          # they asked about a thing, no clause follows
    low = ["in may" if w == "May" else w.casefold() for w in before]
    if not low or low[0] == "s" or set(low) & (_NEW_SUBJECT | _HEARSAY | (_MARKS - {","})):
        return False
    people = _PEOPLE | {p + "s" for p in _PEOPLE}
    if "," in low and people & set(low):
        return False                                                 # "has a cousin, a doctor, and lives in Canada"
    for i, word in enumerate(low):
        if word in _TIME and not (i + 1 < len(low) and (low[i + 1][0].isdigit() or low[i + 1] in _TIME_WORDS)):
            return False                                             # "since the shop closed", but not "since 2019"
        if word in _FEELINGS and low[i + 1:i + 2] and low[i + 1] not in _PREPOSITIONS | {"at", "in", "over", "but", ","}:
            return False                                             # "is worried Ravi lost the job"
        if word in _STEMS and (i == 0 or low[i - 1] not in _PREPOSITIONS | {"their"}):
            return False
        opening = max((j + 1 for j in range(i) if low[j] in ("and", "but", ",")), default=0)
        if word in _BE_HAVE and not all(w in _BE_HAVE | _ADVERBS | {"not", "been"} for w in low[opening:i]):
            return False                                             # "is worried the shop is empty"
        named = i > opening + 1 and before[i - 1][0].isupper() and low[i - 2] not in _PREPOSITIONS | {"in", "at"}
        plural = word.endswith("s") and (i + 1 == len(low) or low[i + 1] in _PREPOSITIONS | {"in", "at", "on", "but", ","})
        if (named or i > opening + 2 and low[i - 2] in _POINTS_AT) and _opens_with_a_verb([word]) and not plural:
            return False                                             # "supposes the clinic lost the file"
        if i and i == opening and not _opens_with_a_verb(low[i:]):
            end = next((j for j in range(i, len(low)) if low[j] in ("and", "but", ",")), len(low))
            clause = low[i:end]                                      # "and English" is fine, "and Ravi runs a shop" is not
            if people & set(clause) or any(_opens_with_a_verb([w]) for w in clause[1:]):
                return False
    return True


def _is_a_copy(part: list[str], old: list[str]) -> bool:
    """Whether a part stands in the old memory word for word. One that leaves out who it is about ("moved to Canada")
    will be read as the user, so nobody else may come before it there."""
    at = next((i for i in range(len(old) - len(part), -1, -1) if old[i:i + len(part)] == part), None)
    if at is None or len(part) < 2 or part == old:
        return False
    if _after_user(part) or part[0] in _PEOPLE:                      # it says itself who it is about
        return old[max(at - 1, 0):at] not in (["his"], ["her"])      # but "his wife" is not the user's wife
    # "hometown is Karaikudi" after "their" or "User's" is still the user's; "is in Pune" after "a bank that" is not.
    others = _SOMEONE_ELSE if part[0].endswith("s") else _SOMEONE_ELSE - _POINTERS
    return not others & set(old[:at])


def _points_back(part: list[str], old: list[str]) -> bool:
    """Whether a part cut out of an old memory uses a word for something named before it: "moved there in 2024", kept
    without "lives in Pune", would read as whichever city is saved next."""
    if old[:len(part)] == part:
        return False
    if any(w in _POINTS_BACK and not (w == "this" and part[i + 1:i + 2] and part[i + 1] in _THIS_TIME | _TIME_WORDS)
           for i, w in enumerate(part)):
        return True
    at = next((i for i in range(len(old) - len(part), -1, -1) if old[i:i + len(part)] == part), len(old))
    return "their" in part and bool((_PEOPLE | {p + "s" for p in _PEOPLE}) & set(old[:at]))    # whose, then?


def _left_over(answers: list[Any], old: str) -> str | None:
    """What the writer says still holds of an old memory: "" for nothing, None when that is unclear. The part has to
    stand in the old memory word for word: matching loose words would let "is in Pune, from Agra" become "is in Agra".
    Only the word "User" may be repeated in front of it."""
    parts: dict[tuple[str, ...], str] = {}
    for answer in answers:
        if not isinstance(answer, str):
            return None
        if part := _words(answer):
            if (later := _users_later_half(part, old)) is not None:
                part = later
            elif not _is_a_copy(part, _words(old)):
                return None
            if _points_back(part, _words(old)):
                return None
            parts[tuple(part)] = answer.strip()
    return None if len(parts) > 1 else next(iter(parts.values()), "")


def _note(out: dict[str, dict[str, Any]], text: str, label: str, old: str) -> None:
    kept = out.setdefault(text, {})
    kept[label] = sorted({*kept.get(label, ()), text_key(old)})


def read_labels(items: list[dict[str, Any]], shown: Mapping[str, str],
                said: str = "") -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Memory text → what to keep with it, and the still-true parts that have to be saved as memories of their own.

    ``shown``: the memories in the prompt, by the id the writer saw. ``said``: the person's own message. An old
    memory's replacement is noted on the memory that carries its still-true part, so if that one is not stored the
    old memory stays. The new fact itself then only notes which memory it loses to if it turns out to be the older."""
    items = [i for i in items if i.get("attributed_to") in (None, "user")]
    out: dict[str, dict[str, Any]] = {}
    extra: list[dict[str, Any]] = []
    named: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if isinstance(slot := item.get("slot"), str) and slot in SINGLE_SLOTS:
            out.setdefault(item["text"], {})[SLOT_KEY] = slot
        ids = item.get("replaces")
        for n in dict.fromkeys(str(n) for n in ids if isinstance(n, (str, int))) if isinstance(ids, list) else ():
            if n in shown and shown[n] != item["text"]:
                named.setdefault(n, []).append(item)
    for n, by in named.items():
        left = _left_over([item.get("still_true") for item in by], shown[n])
        if left is None:
            # Unsafe/unclear partial replacement: never misattribute the leftover to the user and never
            # drop valid facts silently. Mark the old memory as partially outdated via the newer card(s).
            if any(isinstance(item.get("still_true"), str) and item["still_true"].strip() for item in by):
                for item in by:
                    _note(out, item["text"], PARTIALLY_OUTDATED_KEY, shown[n])
            continue
        carriers = [item["text"] for item in by]
        if left and not any(_holds(_words(text), _words(left)) for m, text in shown.items() if m not in named):
            saved = next((i["text"] for i in [*items, *extra] if _holds(_words(i["text"]), _words(left))), None)
            if saved is None:
                extra.append({"text": left, "attributed_to": "user"})
            carriers = [saved or left]
            for item in by:
                if item["text"] != carriers[0]:
                    _note(out, item["text"], LOSES_TO_KEY, shown[n])
        for text in carriers:
            _note(out, text, REPLACES_KEY, shown[n])
    if lost := lost_words(said, [i["text"] for i in items]):
        for item in items:
            out.setdefault(item["text"], {})[LOST_WORDS_KEY] = lost
    if said:
        for item in items:
            if bad_dates := invented_dates(item["text"], said):
                out.setdefault(item["text"], {})[INVENTED_DATES_KEY] = bad_dates
    return out, extra


# Words people use as a nickname or to address someone, with the relations a writer tends to turn them into, and
# whether "my <word>" already states that relation. The same for every agent. It can never be complete: a word that is
# not here is not checked.
_ADDRESS_WORDS = (
    ({"brother"}, True, "anna annan thambi tambi bhai bhaiya bro அண்ணா அண்ணன் தம்பி भाई भैया"),
    ({"sister"}, True, "akka thangachi didi sis அக்கா தங்கச்சி दीदी"),
    ({"friend", "brother-in-law"}, False, "machan macha machi mapla yaar dude buddy மச்சான் மச்சி यार"),
    ({"son", "daughter", "child", "baby", "kid"}, False, "kutty kutti beta beti chellam kannu குட்டி செல்லம் बेटा बेटी"),
)
_STEMS = {stem: (relations, stated) for relations, stated, stems in _ADDRESS_WORDS for stem in stems.split()}
_ENDING = re.compile(r"(?:k?ku|[yv]?oda|kitta|kooda|kaga|வுக்கு|க்கு|க்காக|ஓட|கிட்ட|கூட)$")
_PLAIN = re.compile(r"[a-z]+")
# Other people a sentence may be about, so that what it says is not said of the user, or of the nickname before it.
_PEOPLE = {stem for _, _, stems in _ADDRESS_WORDS for stem in stems.split()} | set().union(
    *(relations for relations, _, _ in _ADDRESS_WORDS)) | set(
    "mother father mom dad mum parent parents husband wife spouse partner sibling cousin uncle aunt nephew niece "
    "grandmother grandfather boss manager colleague neighbour neighbor doctor teacher appa amma paiyan ponnu avan aval "
    "avar avanga josiyar jothidar".split())
_SOMEONE_ELSE = _PEOPLE | {p + "s" for p in _PEOPLE} | set(
    "s who whom whose that which where he she they his her him their them says said tells told thinks believes knows "
    "hears heard reports asks asked".split())       # "s" is what is left of "User's" or "Ravi's"
_POINTERS = {"s", "that", "which", "where", "they", "their", "them"}
# Whose verb it is when an old memory is cut in two: words that bring in another subject, or make a fact a wish or hearsay.
_NEW_SUBJECT = set(
    "who whom whose which that where he she they it i we because if when while whether how why what although though "
    "unless so says said tells told thinks thought believes believed knows knew hears heard reports reported claims "
    "claimed asks asked wonders wondered hopes hoped wishes wished feels felt fears feared expects expected dreams "
    "supposes guesses assumes imagines doubts insists predicts worries prays suspects "
    "noticed found saw sees learned mentioned".split())
_TIME = {"since", "after", "before", "until", "till"}
_TIME_WORDS = set("last childhood birth breakfast lunch dinner food meals bed sleep work college school marriage january "
                  "february march april may june july august september october november december monday tuesday wednesday "
                  "thursday friday saturday sunday".split())
_HEARSAY = {"according", "apparently", "supposedly", "reportedly", "allegedly", "case"}       # and "in case it shuts"
_POINTS_AT = set("the a an their this these those my our your".split())
_POINTS_BACK = set("there here it its he she him her his hers they them this that these those".split())
_THIS_TIME = set("year month week morning afternoon evening".split())
_FEELINGS = set("worried sad happy glad afraid scared sure certain confident hopeful upset angry proud excited relieved "
                "aware convinced surprised shocked concerned anxious sorry thankful grateful disappointed pleased".split())
_ADVERBS = set("now currently also still originally recently already always usually often sometimes never previously "
               "presently mostly mainly only just then regularly generally rarely".split())
_BE_HAVE = set("is was are were has had have does did will would can could might may".split())
_VERBS = _BE_HAVE | set("cannot doesn didn isn wasn hasn won went came got left took bought sold began started made gave "
                        "met became lost ate paid spent grew chose brought found kept taught ran drove flew wrote fell "
                        "broke built slept".split())
_PREPOSITIONS = set("with for to from by about of near and called".split())
_MARKS = set(",.!?;:()[]\n…।")
_ABOUT = {"ku", "kku", "oda", "kitta", "kooda", "ne", "ko", "ka", "ke", "ki", "se", "said", "says", "told", "has",
          "ने", "को", "का", "के", "की", "से"}
_THEY_DID = re.compile(r"\w{2,}(?:aan|aar|aaru|aal|aanga)$")   # sollittaan, vandhaar: he, she or they did it
# The same later in the sentence, where only clear verb endings count: "dukaan" and "dhaan" are no verbs.
_THEY_DID_LATER = re.compile(
    r"(?!naan)(?:\w*(?:r|kk|pp|tt|pt|[iu]t|ndh|nth|nj|[aeiou]ch|\wn|uv|lv)aa(?:n|r|ru|nga)|\w+raal)$")
_CALLED = re.compile(r"koo?p|kuu?p|azhai|azhek")               # koopiduvom: we call him that
_MY = {"en", "enga", "ennoda", "my", "our", "mera", "mere", "meri", "hamare", "என்", "எங்க", "मेरा", "मेरे", "मेरी"}


def _keeps(kept: set[str], stem: str) -> bool:
    """Whether a memory still has the word, whatever ending it carries there. A Latin-letter word has to match whole:
    "brother" and "brought" also start with "bro"."""
    if _PLAIN.fullmatch(stem):
        return any(stem in (word, _ENDING.sub("", word), word.removesuffix("s")) for word in kept)
    return any(word.startswith(stem) for word in kept)


def _is_about(rest: str) -> bool:
    """Whether the words after a nickname, up to the next pause, say what that person did or that they are called so."""
    after = _words(re.split(r"[,.!?;:\n…।]", rest, maxsplit=1)[0])
    if after[:1] in (["nu"], ["nnu"]) and any(_CALLED.match(word) for word in after[1:4]):
        return True
    for word in after:
        if word in _MY or word in _PEOPLE:
            return False
        if _THEY_DID_LATER.match(word):
            return True
    return False


def lost_words(said: str, saved: list[str]) -> list[str]:
    """The nicknames and address words a message used for a person that none of its memories kept.

    A flag for someone to look at, never a reason to refuse or rewrite a memory: "Anna, will I get a job?" only calls
    the assistant, and leaving that word out is right. So a word counts only when the message talks about the person,
    or when a memory names the very relation the word is usually mistaken for."""
    kept = {w for text in saved for w in _words(text)}
    words, out, rest = _words(said), [], said.casefold()
    for i, word in enumerate(words):
        rest = rest.partition(word)[2]
        bare = _ENDING.sub("", word)
        stem = word if word in _STEMS else bare
        if stem not in _STEMS or _keeps(kept, stem):
            continue
        relations, stated = _STEMS[stem]
        after = words[i + 1] if i + 1 < len(words) else ""
        if stated and i and words[i - 1] in _MY:
            continue
        if stem != word or after in _ABOUT or _THEY_DID.match(after) or relations & kept - set(words) \
                or _is_about(rest):
            out.append(_as_written(said, word))
    return list(dict.fromkeys(out)) if saved else []


_RECORDS = re.compile(r"\b(?:(?:existing|previous|earlier|stored|saved|recorded) memor(?:y|ies)"
                      r"|previously (?:stated|mentioned|recorded|saved|noted)|memory (?:id|record|entry))\b", re.IGNORECASE)


def talks_about_records(text: str) -> bool:
    """Whether a memory speaks of our own records instead of the person. A flag for someone to look at; English only."""
    return bool(_RECORDS.search(text))


_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH_NAMES = "|".join(sorted(_MONTH_MAP, key=len, reverse=True))
_DATE_MDY_RE = re.compile(rf"\b({_MONTH_NAMES})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.IGNORECASE)
_DATE_DMY_RE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_NAMES})\.?(?:,?\s+(\d{{4}}))?\b", re.IGNORECASE)
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DATE_NUM_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b")
_REL_DATE_CUE_RE = re.compile(
    r"\b(?:today|yesterday|tomorrow|tonight|this\s+(?:morning|afternoon|evening|week|month|year)|"
    r"last\s+(?:night|week|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"next\s+(?:week|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"innaik?u|inraikku|nethu|netru|naalaik?u|naalai|pona\s+vaaram|adutha\s+vaaram)\b|"
    r"இன்று|நேற்று|நாளை",
    re.IGNORECASE,
)


def _extract_dates(text: str) -> list[tuple[str, int, int, int | None]]:
    """Returns (raw_text, month, day, year_or_None) for explicit calendar dates in text."""
    found: list[tuple[str, int, int, int | None]] = []
    for m in _DATE_ISO_RE.finditer(text):
        yr, mo, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= dy <= 31:
            found.append((m.group(0), mo, dy, yr))
    for m in _DATE_NUM_RE.finditer(text):
        a, b, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
        # Accept DMY (Indian standard) and MDY safely.
        if 1 <= b <= 12 and 1 <= a <= 31:
            found.append((m.group(0), b, a, yr))
        elif 1 <= a <= 12 and 1 <= b <= 31:
            found.append((m.group(0), a, b, yr))
    for m in _DATE_MDY_RE.finditer(text):
        mo = _MONTH_MAP[m.group(1).casefold()]
        dy = int(m.group(2))
        yr = int(m.group(3)) if m.group(3) else None
        if 1 <= dy <= 31:
            found.append((m.group(0), mo, dy, yr))
    for m in _DATE_DMY_RE.finditer(text):
        dy = int(m.group(1))
        mo = _MONTH_MAP[m.group(2).casefold()]
        yr = int(m.group(3)) if m.group(3) else None
        if 1 <= dy <= 31:
            found.append((m.group(0), mo, dy, yr))
    return found


def invented_dates(memory_text: str, user_text: str) -> list[str]:
    """Explicit calendar dates appearing in a memory that were never stated (nor implied by a relative
    time cue like 'today'/'yesterday') in the user's own message. Flag-only: never silently alters text."""
    if not memory_text or not user_text:
        return []
    mem_dates = _extract_dates(memory_text)
    if not mem_dates:
        return []
    if _REL_DATE_CUE_RE.search(user_text):
        return []
    user_dates = _extract_dates(user_text)
    grounded_md = {(mo, dy) for _, mo, dy, _ in user_dates}
    grounded_full = {(yr, mo, dy) for _, mo, dy, yr in user_dates if yr is not None}
    flagged: list[str] = []
    for raw, mo, dy, yr in mem_dates:
        if yr is not None and (yr, mo, dy) in grounded_full:
            continue
        if yr is None and (mo, dy) in grounded_md:
            continue
        if (mo, dy) in grounded_md and all(u_yr is None for _, u_mo, u_dy, u_yr in user_dates if (u_mo, u_dy) == (mo, dy)):
            continue
        flagged.append(raw)
    return list(dict.fromkeys(flagged))


def _as_written(said: str, word: str) -> str:
    found = re.search(re.escape(word), said, re.IGNORECASE)
    return found.group(0) if found else word
