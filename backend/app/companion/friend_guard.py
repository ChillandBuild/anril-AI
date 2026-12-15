"""Friend guard (Anbu V4.1 review, 15 Dec 2026): code checks a non-astrology character's draft for two things
the rules alone did not hold across 90 tests: claiming its own tastes or trips (M3 "Enakku coffee-oda smell-e
romba pidikkum", M4 "Romba naal aachu Salem pakkam pona") and sending the same reply again (P9).
A flagged draft gets one redo with a short note (engine._friend_guard). Pure functions, no I/O."""
import re
from difflib import SequenceMatcher

# Its own taste: "enakku(m) ... pidikkum", unless the sentence is about the person ("unga", "pesa": talking to them).
_TASTE_TA = re.compile(r"\benakk?u(?:m)?\b[^.?!\n]{0,40}?\b(?:pidikkum|pidikum|pudikkum|pudikum|pidichirukku|"
                       r"pidikkume|pidichadhu)\b|எனக்கு(?:ம்)?[^.?!\n]{0,40}?பிடிக்கும்", re.IGNORECASE)
_ABOUT_THEM = re.compile(r"\bung(?:a|al|alukku|ala|alai)\b|\bpesa\b|\bpesuradhu\b|உங்க",
                         re.IGNORECASE)
# Its own trip or meal: "naan(um) ... ponen", "romba naal aachu ... pona".
_TRIP_TA = re.compile(r"\bnaan(?:um)?\b[^.?!\n]{0,40}?\b(?:ponen|poitten|poyirukken|poirukken|saapten|saapitten|"
                      r"kudichen|paathen|vandhen)\b|\bromba naal aachu\b[^.?!\n]{0,30}?\b(?:pona|saapta|paatha)\b",
                      re.IGNORECASE)
_HUMAN_EN = re.compile(
    r"\bmy (?:favou?rite|fav)\b|\bwhen I was (?:a )?(?:kid|child|young|little)\b|"
    r"\bI (?:went|travelled|traveled|visited|ate|grew up)\b|"
    r"\bI (?:really |also |too |just )?(?:love|like|enjoy|adore) (?:eating|drinking|watching|going|travelling|"
    r"traveling|cooking|coffee|tea|food|biryani|dosa|music|movies|songs|cricket|rain|beaches)\b",
    re.IGNORECASE)
_SENTENCE = re.compile(r"[^.?!\n]+[.?!]*")
_WORDS = re.compile(r"\w+", re.UNICODE)

REPEAT_RATIO = 0.9   # this close to an earlier reply (letters and spaces only) = the same reply again
REPEAT_MIN_WORDS = 4  # "Ok!" or "Semma!" may repeat
EARLIER_REPLIES = 3   # compared with this many of its last replies


def human_claim(text: str | None) -> bool:
    """True when the reply claims its own taste, meal or trip.
    Example: 'Enakku coffee romba pidikkum.' -> True; 'Ungalukku coffee pidikkum nu sonneenga' -> False."""
    for sentence in _SENTENCE.findall(text or ""):
        if _TASTE_TA.search(sentence) and not _ABOUT_THEM.search(sentence):
            return True
        if _TRIP_TA.search(sentence) or _HUMAN_EN.search(sentence):
            return True
    return False


def _plain(text: str) -> str:
    return " ".join(_WORDS.findall((text or "").lower()))


def repeats(text: str | None, earlier: list[str]) -> bool:
    """True when the reply is (almost) word for word one of its last EARLIER_REPLIES replies.
    Example: 'Ayyo adhu kashtam dhaan, enna aachu' after 'Ayyo, adhu kashtam dhaan. Enna aachu?' -> True."""
    now = _plain(text or "")
    if len(now.split()) < REPEAT_MIN_WORDS:
        return False
    return any(SequenceMatcher(None, now, _plain(e)).ratio() >= REPEAT_RATIO for e in earlier[-EARLIER_REPLIES:] if e)


def problems(text: str | None, earlier: list[str]) -> list[str]:
    """The redo note's lines for this draft; [] when it is fine."""
    out = []
    if human_claim(text):
        out.append("Do not claim your own tastes, food, trips or past: you have none. Talk about theirs instead.")
    if repeats(text, earlier):
        out.append("This is the same as one of your last replies. Say something new: a new angle, or something "
                   "they told you before. Do not end with a question this time.")
    return out


def redo_note(found: list[str]) -> str:
    return ("Your last draft broke these reply rules:\n" + "\n".join(f"- {p}" for p in found) +
            "\nWrite the reply again, fixing only these. Keep the same language and friendly tone.\n"
            "The person never saw that draft: no sorry, no mention of a correction.")
