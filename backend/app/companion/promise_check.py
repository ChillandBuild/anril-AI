"""Platform check for over-promising language (words like "guarantee" or "100%") before a reply goes out.

Each business kind supplies its own promise-word list; general characters fall back to DEFAULT_PROMISE_WORDS."""
from functools import lru_cache
import re

DEFAULT_PROMISE_WORDS = ("guarantee", "100%")

_SENTENCE = re.compile(r"[^.!?\n।]+[.!?।]*")


@lru_cache(maxsize=64)
def _ascii_pattern(word: str) -> re.Pattern[str]:
    left = r"(?<!\w)" if word[0].isalnum() else ""
    right = r"(?!\w)" if word[-1].isalnum() else ""
    return re.compile(f"{left}{re.escape(word)}{right}", re.IGNORECASE)


def first_promise_word(text: str | None, words: list[str] | tuple[str, ...]) -> str | None:
    """Return the first promise word found in text, or None (why: redo hints tell the model which word triggered).
    ASCII words match as whole tokens case-insensitively; non-ASCII words match as plain substrings.
    Example: first_promise_word('I Guarantee it.', ('guarantee', '100%')) -> 'guarantee'."""
    if not text or not words:
        return None
    for word in words:
        if not word:
            continue
        if word.isascii():
            if _ascii_pattern(word).search(text):
                return word
        elif word in text:
            return word
    return None


def promise_sentences(text: str | None, words: list[str] | tuple[str, ...]) -> list[str]:
    """Return sentences from text that contain any banned promise word, preserving order.
    Example: promise_sentences('Ships tomorrow. 100% safe.', DEFAULT_PROMISE_WORDS) -> ['100% safe.']."""
    if not text or not words:
        return []
    return [
        sent
        for chunk in _SENTENCE.findall(text)
        if (sent := chunk.strip()) and (word := first_promise_word(sent, words)) is not None
        and not _negated(sent, word)
    ]


# "உறுதியா சொல்ல முடியாது" (can't say for sure) and "can't guarantee" are the opposite of a promise (review 7 Dec 2026).
# Advice words make it advice, not a promise ("கடின உழைப்பு கண்டிப்பா தேவை"): same lists as scripts/eval_companion.py.
_NEGATION_AFTER = re.compile(r"தேவை|பண்ணுங்க|செய்யுங்க|பண்ணனும்|செய்யணும்|இயலாது|முடியாது|இல்லை|இல்ல(?![ா-ௌ])|mudiyadh?u|mudiyathu|\billa\b|can'?t|cannot", re.I)
_NEGATION_BEFORE = re.compile(r"(?:can'?t|cannot|not|never|no\s+one\s+can)\s+$", re.I)


def _negated(sentence: str, word: str) -> bool:
    """True when the promise word is denied: a negation right before it, or later in the same sentence.
    Example: 'உறுதியா சொல்ல முடியாது' -> True; 'I can't guarantee that' -> True; 'நிச்சயம் நடக்கும்' -> False."""
    at = sentence.lower().find(word.lower())
    if at < 0:
        return False
    return bool(_NEGATION_BEFORE.search(sentence[:at]) or _NEGATION_AFTER.search(sentence[at + len(word):]))



def word_sentences(text: str | None, words: list[str] | tuple[str, ...]) -> list[str]:
    """Sentences holding any of `words`, with no advice or negation exceptions (the sheet's order-word check).
    Example: word_sentences('பெரிய ரிஸ்க் வேண்டாம். நல்ல காலம்.', ('வேண்டாம்',)) -> ['பெரிய ரிஸ்க் வேண்டாம்.']."""
    if not text or not words:
        return []
    return [sent for chunk in _SENTENCE.findall(text)
            if (sent := chunk.strip()) and first_promise_word(sent, words) is not None]
