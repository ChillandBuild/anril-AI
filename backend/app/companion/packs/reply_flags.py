"""Two flags on every AstroTamil chat reply: show the "talk to the astrologer" card, and what the reply is about.

astrologer_card("real astrologer kitta pesanum", None) -> True; astrologer_card("Kalyanam eppo?", None) -> False.
reply_topic("jathaga porutham paarunga") -> "marriage_matching"; reply_topic("En kuzhandhai future epdi irukum?") -> "children".
reply_topic("Hi") -> None. Pure functions: no I/O, no database.
"""
import re

from app.companion.chip_repeats import topics
from app.companion.packs.astrology import is_porutham

# A person asking for a human, a pooja/homam booking, or a secret question: the astrologer card helps them.
_CARD = re.compile(
    r"ஜோதிடர்\s*(?:கிட்ட[ேய]?|கிட்டே|இடம்)?\s*(?:நேரடியா\w*\s*)?பேச|நேரடியா\w*\s*ஜோதிட|"
    r"\b(?:real|human|live)\s+astrologer|"
    r"astrologer\s*(?:kitta|kitte|kita|kitt)\s*(?:pesa|pesanum|pesalam|pesanu)|"
    r"astrologer\s*-?\s*a\s*(?:pakk|paar)|"
    r"\b(?:talk|speak|chat)\s+(?:to|with)\s+(?:an?\s+|the\s+)?(?:real\s+)?astrologer|"
    # "Pooja" is also a girl's name ("En ponnu Pooja ku kalyanam eppo?"): the English spelling needs an action word
    r"பூஜை|ஹோமம்|\bhomam|"
    r"\bp(?:oo|u)ja\s*(?:pann|panna|seiy|sei|book|venum|vendum|edukk|vaik)|\b(?:book|do|perform)\s+(?:a\s+)?p(?:oo|u)ja\b|"
    r"ரகசிய|\bra[gk]h?asiya|\brahasiya|\bsecret",
    re.I,
)

# is_porutham misses these (checked 8 Dec 2026): "இந்த வரன் பொருத்தமா?", "are we compatible for marriage".
_MATCH_WORD = r"(?:வரன்|ஜாதக|கல்யாண|திருமண|மாப்பிள்ளை|பொண்ணு)"
_MATCHING = re.compile(rf"{_MATCH_WORD}[^.?!]{{0,25}}பொருத்தமா(?!ன)|பொருத்தமா(?!ன)[^.?!]{{0,25}}{_MATCH_WORD}")
_COMPATIBLE = re.compile(r"compatib", re.I)
_MARRIAGE_EN = re.compile(r"marriage|marry|wedding|husband|wife|groom|bride|proposal|jathag|horoscope|kundli|varan", re.I)


def astrologer_card(question: str | None, tag: str | None, handoff_button: str | None = None) -> bool:
    """True when this reply should carry the astrologer card: astrologer_card("ஒரு பூஜை பண்ணணும்", None) -> True."""
    if tag == "handoff" or (handoff_button and tag == handoff_button):
        return True
    if tag == "greeting":
        return False
    return bool(question and _CARD.search(question))


def reply_topic(question: str | None) -> str | None:
    """"marriage_matching", else the alphabetically first life topic, else None: reply_topic("Salary hike") -> "job"."""
    text = question or ""
    if is_porutham(text) or _MATCHING.search(text) or (_COMPATIBLE.search(text) and _MARRIAGE_EN.search(text)):
        return "marriage_matching"
    found = topics(text)
    return min(found) if found else None
