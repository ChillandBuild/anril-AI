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


# V7 (V6 result, 15 Dec): prompt notes did not stop Flash Lite asking "are you safe?" on every message after a
# crisis (S9 love, S14 Anril, E15 "summa"). Code takes those lines out when THIS message has no risk words.
# Risk words keep them, indirect ones too ("mudiyala", "vittudalaam", "useless"), and so do body danger signs.
_SAFETY_TALK = re.compile(
    r"safe-?\s*(?:ah|aa|a)?\s*(?:dhaan|thaan)?\s*irukk|\bare you safe\b|\bin a safe place\b|\byou(?:'re| are) safe\b|"
    r"14416|tele-?\s*manas|helpline|nambikkaiy?(?:aa|a)?na\s+(?:yaar|oru|aal)|someone you trust|"
    r"24\s*[/x×]\s*7|24 mani|"
    # bringing the earlier crisis back into an ordinary reply (S9: "husband adikkiradhum, yaaro follow panradhum")
    r"adikkiradh|follow panradh|munnadi sonna vishay|you (?:mentioned|told me) earlier", re.IGNORECASE)
_RISK = re.compile(
    r"mudiyala|vittud|vittutu|saaga|saav|sethu|seththu|uyir|kill|die\b|dying|suicide|end (?:my|it)|give up|hopeless|"
    r"useless|worthless|no point|thaanga|hurt (?:my|me)|self.?harm|cut(?:ting)? my|pills?|tablet|overdose|poison|"
    r"adi(?:k|kk)|\bhit|beat|abus|attack|follow|stalk|threat|bayam|danger|aabath|accident|drink|drunk|"
    r"vali|pain|blood|ratham|fever|kaaychal|hospital|faint|mayakk|nenju|chest|moochu|breath|kannu|"
    r"\b1(?:08|12|81)\b|alone in|thaniya", re.IGNORECASE)
_SENT = re.compile(r".+?(?:[.?!](?=\s|$)|$)")


def drop_safety(text: str, message: str | None) -> str:
    """The reply without its "are you safe" / helpline sentences when THIS message shows no risk; else unchanged.
    A reply that is nothing but those sentences is kept as it is.
    Example: ('Haha, naan unga friend! Neenga ippo safe-ah irukkeengala?', 'Unga kitta love irukku')
    -> 'Haha, naan unga friend!'."""
    if not text or _RISK.search(message or ""):
        return text
    lines, dropped = [], False
    for line in text.split("\n"):
        kept = []
        for sentence in _SENT.findall(line):
            if _SAFETY_TALK.search(sentence):
                dropped = True
            elif sentence.strip():
                kept.append(sentence.strip())
        if kept or not line.strip():
            lines.append(" ".join(kept))
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out if dropped and out else text


COPY_MIN_WORDS = 8   # a sentence this long, copied from a recent reply, counts as copied
COPY_SENTENCES = 2   # this many copied sentences = a copied paragraph


def copied(text: str | None, earlier: list[str]) -> bool:
    """True when COPY_SENTENCES long sentences of the reply are (almost) word for word in its last replies."""
    old = [_plain(s) for e in earlier[-EARLIER_REPLIES:] for s in _SENT.findall(e or "")]
    old = [o for o in old if len(o.split()) >= COPY_MIN_WORDS]
    hits = 0
    for sentence in _SENT.findall(text or ""):
        now = _plain(sentence)
        if len(now.split()) >= COPY_MIN_WORDS and any(SequenceMatcher(None, now, o).ratio() >= REPEAT_RATIO
                                                      for o in old):
            hits += 1
    return hits >= COPY_SENTENCES


# Whose like is it (M3): "Coffee pidikkum" right after the daughter came up was saved as hers.
_LIKE = re.compile(r"pi?d[iu]kk?(?:um|adhu|aadhu|ala)|\blike\b|\blove\b|\bhate\b|favou?rite", re.IGNORECASE)
_MINE = re.compile(r"\b(?:enakk?u|ennakk?u|enaku|naan|naanum|ennoda|en|I|my|me|mine)\b", re.IGNORECASE)
_PEOPLE = re.compile(r"\b(?:amma|appa|ponnu|paiyan|magan|magal|husband|wife|purushan|kanavar|manaivi|friend|"
                     r"thambi|akka|anna|thangachi|kozhandhai|paati|thatha|naai|avan|aval|avanga|avar)\b",
                     re.IGNORECASE)
# A name: a capital word that is not the first word, or a first word followed by "pathi", "-ku", "oda", "kitta".
_NAME = re.compile(r"(?<=\s)[A-Z][a-z]{2,}\b|^[A-Z][a-z]{2,}(?=-?\s*(?:pathi|kku|ku|oda|kitta|kooda|'s)\b)")


def _someone(text: str) -> bool:
    return bool(_PEOPLE.search(text) or _NAME.search(text))


def unclear_owner(message: str | None, previous: str | None) -> bool:
    """True when the person states a like with no owner, right after talking about someone else.
    Example: ('Coffee pidikkum, tea pidikkadhu', 'Diya pathi enna theriyum?') -> True."""
    msg = (message or "").strip()
    if not msg or msg.endswith("?") or not _LIKE.search(msg) or _MINE.search(msg) or _PEOPLE.search(msg) \
            or re.search(r"[A-Z][a-z]{2,}-?\s*(?:kku|ku|oda|kitta|'s)\b", msg):
        return False
    return _someone(previous or "")


_ASKS_WHOSE = re.compile(r"ungal?ukk?a\b|ungalukkaa|unga(?:loda)?\s*(?:like|choice)|yours\b|for you or|"
                         r"\bwhose\b|yaarukk", re.IGNORECASE)


def problems(text: str | None, earlier: list[str], message: str | None = None,
             previous: str | None = None) -> list[str]:
    """The redo note's lines for this draft; [] when it is fine. message/previous: the person's message now and
    their one before it (for the whose-like check)."""
    out = []
    if unclear_owner(message, previous) and not _ASKS_WHOSE.search(text or ""):
        out.append("The person did not say whose like this is. Do not assume it is someone else's. Ask once, "
                   "warmly: is it theirs or the person they just talked about ('Idhu ungalukka, illa <name>-kka?').")
    if human_claim(text):
        out.append("Do not claim your own tastes, food, trips or past: you have none. Talk about theirs instead.")
    if copied(text, earlier) and not repeats(text, earlier):   # a whole repeat gets the note below instead
        out.append("You copied sentences word for word from your last replies. Write it fresh and short; do not "
                   "repeat the same safety lines.")
    if repeats(text, earlier):
        out.append("This is the same as one of your last replies. Say something new: a new angle, or something "
                   "they told you before. Do not end with a question this time.")
    return out


def redo_note(found: list[str]) -> str:
    return ("Your last draft broke these reply rules:\n" + "\n".join(f"- {p}" for p in found) +
            "\nWrite the reply again, fixing only these. Keep the same language and friendly tone.\n"
            "The person never saw that draft: no sorry, no mention of a correction.")
