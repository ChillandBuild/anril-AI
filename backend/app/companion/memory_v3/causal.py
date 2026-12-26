"""One reading of "X happened because R", shared by the V3 writer and the unified writer.

A link ties a cause to an action in the same sentence. Two true statements are not a link.
Unrecognised wording gives no link: the fact is kept and the reason stays unknown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CONNECTOR = re.compile(
    r"(?P<after>\s+(?:because(?: of)?|due to|எனெனில்|ஏனெனில்|ஏன்னா|yenna|yennaa)\s+)"
    r"|(?P<before>,\s*so\s+|\s+(?:therefore|அதனால்|அதனால்தான்|அதனாலதான்|அதனால|அதுனால|"
    r"a[dt]h?[ua]?naa?la(?:dhaan|thaan)?)\s+)",
    re.IGNORECASE,
)
# "The reason A was R" and "A-தற்கு காரணம், R". The cause may hold commas.
_NOUN = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"^\W*the\s+(?:(?:main|only|real|biggest)\s+)?reason\s+(?:why\s+|for\s+|that\s+)?"
    r"(?P<action>.+?)\s+(?:is|was)\s+(?:that\s+)?(?P<cause>.+)$",
    r"^(?P<action>.+?(?:தற்கு|ததுக்கு|னதுக்கு|டதுக்கு|றதுக்கு|க்கு|க்கான))\s+(?:(?:முக்கிய|முதன்மை)\s+)?"
    r"காரணம்\s*(?:என்னன்னா|என்னவென்றால்)?\s*[,:]?\s+(?P<cause>.+)$",
    r"^(?P<action>.+?(?:dhuk?ku|thuk?ku))\s+(?:main\s+)?(?:reason|karanam|kaaranam)\s*[,:]?\s+(?P<cause>.+)$",
))
_SENTENCE = re.compile(r"[^.!?।\n]+[.!?।]?")
_CLAUSE_BREAK = re.compile(r"[;:—–]|,|\b(?:and|but|then|while|whereas|although|aana|aanaal)\b|ஆனால்|ஆனா|மற்றும்", re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:not|never|\w+n['’]t|illai|illa)\b|இல்லை", re.IGNORECASE)
_ALTERNATIVE = re.compile(r"\b(?:or|but|illana|illati)\b|அல்லது|ஆனால்", re.IGNORECASE)
# "I can't come because R" explains an inability; it does not deny R the way "didn't because" does.
_CANNOT = re.compile(
    r"\b(?:can['’]t|cannot|couldn['’]t|can not|could not|"
    r"mudiyaa?(?:dh|th)u|mudiyala|mudiyaala)\b"
    r"|முடியாது|முடியல|முடியவில்லை",
    re.IGNORECASE,
)
# Elliptical cross-turn links where the action was stated in the previous user turn.
_ELLIPTICAL_TRAILING = re.compile(
    r"^(?P<cause>.+?)(?:,\s*|\s+)(?:that['’]?s\s+why|thats\s+why|"
    r"அதான்|அதுதான்|அதனால்|அதனால்தான்|அதனாலதான்|அதனால|அதுனால|"
    r"adhaan|athaan|adhanaala|athanaala|adhunaala|athunaala|"
    r"adhanaal|athanaal|adhu\s+dhaan|athu\s+thaan)$",
    re.IGNORECASE,
)
_ELLIPTICAL_LEADING = re.compile(
    r"^\W*(?:because(?: of)?|due to|ஏன்னா|ஏனெனில்|எனெனில்|yennaa?)\s+(?P<cause>.+)$",
    re.IGNORECASE,
)
# Comma-spliced inability + obligation/constraint ("Morning batch ku vara mudiyadhu, en payyana school la vidanum").
_OBLIGATION = re.compile(
    r"\b(?:need(?:s|ed)?(?:\s+to)?|have\s+to|has\s+to|had\s+to|must|got\s+to|gotta|"
    r"should|supposed\s+to|busy\s+with|stuck\s+with|"
    r"[a-z]{2,}(?:anum|unum)|venum|vendum|"
    r"sick|fever|pain|hurt\w*|ill|doctor|hospital|school|office|meeting|shift|exam|travel\w*)\b"
    r"|வேணும்|வேண்டும்|ணும்|னும்|வலி|உடம்பு|ஜூரம்|காய்ச்சல்|வேலை|மருத்துவர்|மருத்துவமனை|பள்ளி",
    re.IGNORECASE,
)
_TOPIC_SHIFT = re.compile(
    r"^\W*(?:also|anyway|btw|by the way|aprom|apparam|appuram|அப்புறம்|மேலும்)\b",
    re.IGNORECASE,
)
_WHY_QUESTION = re.compile(
    r"(?:\b(?:why|what happened|how come|what made you|for what reason|what went wrong)\b"
    r"|\b(?:yen|enna\s+aach?u|enna\s+nadandh?uch?u|edhukku|reason\s+enna)\b"
    r"|ஏன்|எதனால்|எதுக்கு|என்ன\s+ஆச்சு|என்ன\s+நடந்தது|என்ன\s+காரணம்"
    r"|\b(?:problem|issue)\s+ah?\b)",
    re.IGNORECASE,
)
_DISMISSAL_END = re.compile(
    r"(?:\b(?:illai|illa|no|not|nah|nope)\b|இல்லை|இல்ல)(?![\u0b80-\u0bff])\W*$",
    re.IGNORECASE,
)
_DENIED_CAUSE = re.compile(
    r"^\W*(?:not\s+(?:because|due to|that)|no\s*,|fees\s+illa|illa\b|illai\b)",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z0-9']+|[\u0b80-\u0bff]+", re.IGNORECASE)
# Words that do not say which action is meant.
_EMPTY = frozenset(
    "i i'm my me we our he she they it its that this these so why because the a an to of in on at for "
    "was is are am be been did do does have has had got reason main naan nan naa en enakku ku la "
    "pannen panna pannadhu pannadhuku pannathukku pannadhukku adhu athu adhukku athukku "
    "நான் என் அது அதற்கு அதுக்கு".split()
)
_FIRST_PERSON = re.compile(r"^\W*(?:i|i'm|i've|we|naan|nan|naa|enakku|நான்|எனக்கு)\b", re.IGNORECASE)


_THIRD_PERSON = re.compile(r"^\W*(?:he|she|they|avan|aval|avar|avanga|அவன்|அவள்|அவர்|அவங்க)\b", re.IGNORECASE)
_NAMED_PERSON_PREFIX = re.compile(
    r"^\W*(?:my|en|enga|என்|எங்க)\s+(?:neighbour|neighbor|friend|colleague|coworker|cousin|roommate|flatmate|"
    r"brother|sister|uncle|aunt|boss|manager|pakkathu\s+veet\w*|nanban|thozhi|பக்கத்து\s+வீட்டு)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Link:
    action: tuple[int, int]  # offsets in the text that was parsed
    cause: tuple[int, int]
    noun: bool  # "the reason A was R" form
    trailing: bool = False  # "R, so A": the reason sits at the end of the cause side
    elliptical: bool = False  # "R, adhaan." / "Because R.": action lives in the prior user turn


def sentences(text: str) -> list[tuple[int, str]]:
    return [(m.start(), m.group()) for m in _SENTENCE.finditer(text) if m.group().strip()]


def _last_clause(part: str) -> int:
    start = 0
    for found in _CLAUSE_BREAK.finditer(part):
        if part[found.end():].strip():
            start = found.end()
    return start


def _comma_inability_link(body: str) -> Link | None:
    """Comma-spliced inability + obligation/constraint in EN/TA/Tanglish."""
    commas = [m for m in re.finditer(r",", body)]
    if len(commas) != 1:
        return None
    cut = commas[0]
    left, right = body[: cut.start()], body[cut.end():]
    if not left.strip() or not right.strip():
        return None
    left_span, right_span = (0, cut.start()), (cut.end(), len(body))
    if _CANNOT.search(left) and not _NEGATED.search(_CANNOT.sub(" ", left)):
        if (
            not _TOPIC_SHIFT.search(right)
            and not _ALTERNATIVE.search(right)
            and not re.match(r"\W*(?:not|no)\b", right, re.IGNORECASE)
            and not _NEGATED.search(right)
            and _OBLIGATION.search(right)
        ):
            return Link(left_span, right_span, False, False)
    if _CANNOT.search(right) and not _NEGATED.search(_CANNOT.sub(" ", right)):
        if (
            not _TOPIC_SHIFT.search(left)
            and not _ALTERNATIVE.search(left)
            and not re.match(r"\W*(?:not|no)\b", left, re.IGNORECASE)
            and not _NEGATED.search(left)
            and _OBLIGATION.search(left)
        ):
            return Link(right_span, left_span, False, True)
    return None


def link_in(sentence: str) -> Link | None:
    """The single causal link of one sentence, or None when absent, denied or ambiguous."""
    body = sentence.rstrip(" .!?।")
    connectors = list(CONNECTOR.finditer(body))
    for pattern in _NOUN:
        found = pattern.match(body)
        if not found:
            continue
        cause = found.group("cause")
        # "The reason I was late was traffic": a second is/was leaves the split unclear.
        if not re.search(r"\bthat\b", body[: found.start("cause")], re.IGNORECASE) and re.search(
            r"\b(?:is|was)\b", cause, re.IGNORECASE
        ):
            return None
        if connectors or _ALTERNATIVE.search(cause) or re.match(r"\W*not\b", cause, re.IGNORECASE):
            return None
        return Link(found.span("action"), found.span("cause"), True)
    if not connectors:
        # Check elliptical cross-turn markers ("R, adhaan.", "R, that's why.", "Because R.").
        for pattern, trailing in ((_ELLIPTICAL_TRAILING, True), (_ELLIPTICAL_LEADING, False)):
            found = pattern.match(body)
            if not found:
                continue
            cause_text = found.group("cause")
            if (
                not cause_text.strip()
                or not words(cause_text)
                or re.match(r"\W*(?:not|no)\b", cause_text, re.IGNORECASE)
                or _ALTERNATIVE.search(cause_text)
                or _TOPIC_SHIFT.search(cause_text)
            ):
                return None
            anchor = len(body) if trailing else 0
            return Link((anchor, anchor), found.span("cause"), False, trailing, True)
        # Comma-spliced inability + obligation ("Morning batch ku vara mudiyadhu, en payyana school la vidanum").
        return _comma_inability_link(body)
    if len(connectors) != 1:
        return None
    link = connectors[0]
    first, second = (0, link.start()), (link.end(), len(body))
    action, cause = (first, second) if link.lastgroup == "after" else (second, first)
    if link.lastgroup == "after":
        action = (_last_clause(body[: link.start()]), link.start())
        # "If it rains, I stay because ..." style openers are left to the certainty check.
        if not body[action[0]:action[1]].strip():
            action = first
    action_text, cause_text = body[action[0]:action[1]], body[cause[0]:cause[1]]
    if not action_text.strip() or not cause_text.strip():
        return None
    if _NEGATED.search(_CANNOT.sub(" ", action_text)) or re.match(r"\W*not\b", cause_text, re.IGNORECASE):
        return None
    if re.search(r"\bnot\s*$", action_text, re.IGNORECASE) or _ALTERNATIVE.search(cause_text):
        return None
    return Link(action, cause, False, link.lastgroup == "before")


def is_why_question(text: str) -> bool:
    """Whether an assistant turn asks why / what happened about the preceding user statement."""
    if not text or not text.strip():
        return False
    return bool(_WHY_QUESTION.search(text)) and ("?" in text or bool(re.search(
        r"ஏன்|என்ன\s+ஆச்சு|என்ன\s+நடந்தது|\b(?:why|what happened|enna\s+aach?u)\b",
        text,
        re.IGNORECASE,
    )))


def is_dismissal(sentence: str) -> bool:
    """Short denial/dismissal of a suggested cause, e.g. 'Fees illa.', 'Not that.'."""
    body = sentence.strip().rstrip(" .!?।")
    if not body or len(body.split()) > 5:
        return False
    return bool(_DISMISSAL_END.search(body))


def _person_aligned(action_or_cause: str, claim_subject: str) -> bool:
    subj = claim_subject or "self"
    if subj != "self" and first_person(action_or_cause):
        return False
    if subj == "self" and third_person(action_or_cause):
        return False
    return True


def reason_matches_claim(
    reason: str,
    *,
    sentence: str,
    claim_quote: str,
    claim_subject: str = "self",
    intervening_assistant: str | None = None,
    is_immediately_after: bool = False,
    same_action_clauses_count: int | None = None,
    same_message: bool = False,
) -> bool:
    """Check whether `reason` in `sentence` validly explains `claim_quote` for `claim_subject`.

    Handles:
    - Same-message explicit connectors, noun forms, and inability+obligation comma splices.
    - Cross-message elliptical markers ("<cause>, adhaan." / "Because <cause>.").
    - Cross-message answers directly replying to an assistant why/what-happened question
      (including when the answer sentence itself contains a follow-on ", so ..." clause or
      follows a short dismissal like "Fees illa.").
    Rejects denied causes, dismissals, topic shifts, wrong-person reasons, and unlinked turns.
    """
    reason_clean = reason.strip(" .,!।")
    if not reason_clean or reason_clean not in sentence:
        return False
    if is_dismissal(sentence) or _DENIED_CAUSE.search(reason_clean):
        return False
    # Reject any negated causal construction anywhere in the sentence (e.g. "I didn't skip because of fees.").
    if _DENIED_CAUSE.search(sentence):
        return False
    if re.search(
        r"\b(?:didn['’]?t|did\s+not|wasn['’]?t|was\s+not|weren['’]?t|were\s+not|isn['’]?t|is\s+not|aren['’]?t|are\s+not|"
        r"don['’]?t|do\s+not|doesn['’]?t|does\s+not|never|not)\b[^.!?]{0,60}\b(?:because(?:\s+of)?|due\s+to)\b",
        sentence,
        re.IGNORECASE,
    ):
        return False
    start = sentence.find(reason_clean)
    end = start + len(reason_clean)
    link = link_in(sentence)
    asked_why = bool(intervening_assistant and is_why_question(intervening_assistant))

    if link is not None:
        in_cause = link.cause[0] - 1 <= start and end <= link.cause[1] + 1
        if in_cause:
            gap = link.cause[1] - end if link.trailing else start - link.cause[0]
            if gap > 12:
                return False
            action = sentence[slice(*link.action)]
            if same_message:
                return True
            if link.elliptical or is_bare(action):
                if not is_immediately_after:
                    return False
                if not _person_aligned(reason_clean, claim_subject):
                    return False
                if asked_why:
                    return True
                return same_action_clauses_count == 1
            if not _person_aligned(action, claim_subject):
                return False
            if names_action(action, claim_quote) and (
                same_action_clauses_count is None or same_action_clauses_count == 1
            ):
                return True
            # Direct answer to an assistant "what happened?" / "why?" question whose sentence
            # also adds a consequence clause ("My shoulder hurt, so the physio told me to rest it.").
            if asked_why and is_immediately_after and not _TOPIC_SHIFT.search(sentence):
                if _person_aligned(reason_clean, claim_subject) and not (
                    (claim_subject or "self") == "self" and _NAMED_PERSON_PREFIX.search(reason_clean)
                ):
                    return True
            return False
        return False

    # No explicit causal connector inside the sentence: allow ONLY as a direct, positive,
    # non-topic-shift answer to an intervening assistant why/what-happened question.
    if same_message or not (asked_why and is_immediately_after):
        return False
    if _TOPIC_SHIFT.search(sentence) or _ALTERNATIVE.search(reason_clean):
        return False
    if not _person_aligned(reason_clean, claim_subject):
        return False
    if (claim_subject or "self") == "self" and _NAMED_PERSON_PREFIX.search(sentence):
        return False
    return True


def words(text: str) -> list[str]:
    return [w for w in (t.casefold() for t in _WORD.findall(text)) if w not in _EMPTY]


def _same(a: str, b: str) -> bool:
    if a == b:
        return True
    shared = 0
    for x, y in zip(a, b):
        if x != y:
            break
        shared += 1
    return shared >= 4 and shared >= min(len(a), len(b)) - 3


def names_action(action: str, claim_quote: str) -> bool:
    """Every telling word of the explained action is in the claim: "I moved" for "I moved to Pune"."""
    mine = words(action)
    theirs = words(claim_quote)
    return bool(mine) and all(any(_same(w, other) for other in theirs) for w in mine)


def is_bare(action: str) -> bool:
    """"That was (because ...)": points back without naming anything."""
    return not words(action)


def clauses(text: str) -> list[str]:
    parts = (p.strip() for _, s in sentences(text) for p in _CLAUSE_BREAK.split(s))
    return [p for p in parts if p]


def third_person(action: str) -> bool:
    return bool(_THIRD_PERSON.match(action))


def first_person(action: str) -> bool:
    return bool(_FIRST_PERSON.match(action))
