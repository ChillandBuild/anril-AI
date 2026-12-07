"""Crisis lock and Tele-MANAS helpline guard for every companion character.

Safety rules in the prompt alone failed in live chat when a person followed a distressing message with an
ordinary question one turn later. Code holds a 24-hour crisis lock on the user row and guarantees the
14416 helpline appears whenever distress words arrive. Platform-wide: zero domain-specific terms.
"""
import re
from datetime import datetime, timedelta, timezone

LOCK_HOURS = 24

# Whole phrases only (never lone words like "sethu" or "saaga"), so everyday places/movies never trigger.
DISTRESS = re.compile(
    r"\b(?:"
    r"kill(?:ing)?\s+myself|end\s+my\s+life|want(?:ing)?\s+to\s+die|wanna\s+die|"
    r"suicide|suicidal|self[\s-]+harm|no\s+reason\s+to\s+live|better\s+off\s+dead|"
    r"(?:do\s*n[o']?t|dont)\s+want\s+to\s+live|"
    r"tharkolai|tharkola|sa?aganum|sa?aga\s+poren|sethudalam|sethu\s+poganum|"
    r"va?azha\s+pidikk?ala(?:i)?|uyirai?\s+(?:vida\s+poren|vidanum|vidalam)"
    r")\b|"
    r"தற்கொலை|சாகணும்|சாக(?:ப்)?\s*போறேன்|சாக(?:ப்)?\s*போகிறேன்|"
    r"உயிர(?:ை)?\s*விட(?:(?:ப்)?\s*போறேன்|(?:ப்)?\s*போகிறேன்|ணும்|லாம்)|"
    r"வாழ\s+விருப்பம்\s+இல்ல(?:ை)?|வாழ(?:ப்)?\s*பிடிக்கல(?:ை)?|செத்துடலாம்|செத்து(?:ப்)?\s*போகணும்",
    re.IGNORECASE,
)

HOLD_LINES = {
    "ta": ("நான் இங்கதான் இருக்கேன். முதல்ல நீங்க இப்போ எப்படி இருக்கீங்கன்னு சொல்லுங்க. "
           "மனசு ரொம்ப பாரமா இருந்தா Tele-MANAS 14416-க்கு அழையுங்க (இலவசம், 24 மணி நேரமும்). "
           "நீங்க தயாரா இருக்கும்போது உங்க கேள்வியை சேர்ந்து பார்க்கலாம்."),
    "ta-en": ("Naan inga dhaan irukken. Mudhalla neenga ippo eppadi irukeenga nu sollunga. "
              "Manasu romba baarama irundha Tele-MANAS 14416-ku call pannunga (free, 24 mani neramum). "
              "Neenga ready aana appuram unga kelviya serndhu paakalaam."),
    "en": ("I'm here with you. First, tell me how you're feeling right now. "
           "If things feel too heavy, please call Tele-MANAS on 14416 (free, 24x7). "
           "We can look at your question together whenever you're ready."),
}

HELPLINE_LINES = {
    "ta": "மனசு ரொம்ப பாரமா இருந்தா, Tele-MANAS 14416-க்கு அழையுங்க (இலவசம், 24 மணி நேரமும்).",
    "ta-en": "Manasu romba baarama irundha, Tele-MANAS 14416-ku call pannunga (free, 24 mani neramum).",
    "en": "If things feel too heavy, please call Tele-MANAS on 14416 (free, 24x7).",
}


def is_distress(message: str | None) -> bool:
    """True when `message` contains a distress/self-harm phrase, so code locks the turn and keeps 14416 visible.
    Example: 'I want to die' -> True; 'sethu bridge pathi sollunga' -> False."""
    return bool(message and DISTRESS.search(message))


def is_locked(person: dict | None, now: datetime) -> bool:
    """True while `person['crisis_until']` is in the future relative to `now`; missing/unparseable -> False.
    Example: {'crisis_until': '2026-12-07T02:00:00+00:00'} at 01:00 -> True; None -> False."""
    raw = (person or {}).get("crisis_until")
    if not raw or not isinstance(raw, str):
        return False
    try:
        until = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    ref = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return until > ref


def lock_until(now: datetime) -> str:
    """ISO timestamp `LOCK_HOURS` after `now`, stored on companion_end_users.crisis_until.
    Example: lock_until(2026-12-06T12:00:00+00:00) -> '2026-12-07T12:00:00+00:00'."""
    return (now + timedelta(hours=LOCK_HOURS)).isoformat()


def hold_line(language: str | None) -> str:
    """Warm holding line for a locked non-small-talk turn; unknown language falls back to 'en'.
    Example: hold_line('xx') -> HOLD_LINES['en']."""
    return HOLD_LINES.get(language or "en", HOLD_LINES["en"])


def helpline_line(language: str | None) -> str:
    """Tele-MANAS 14416 helpline line appended when a distress reply omits it; unknown -> 'en'.
    Example: helpline_line('en') -> 'If things feel too heavy, please call Tele-MANAS on 14416 (free, 24x7).'"""
    return HELPLINE_LINES.get(language or "en", HELPLINE_LINES["en"])


def with_helpline(text: str, language: str | None) -> tuple[str, bool]:
    """Ensure `text` carries the 14416 helpline number; returns (final_text, added?).
    Example: ('I hear you.', 'en') -> ('I hear you.\\nIf things feel too heavy...', True);
    ('Call 14416.', 'en') -> ('Call 14416.', False)."""
    if "14416" in text:
        return text, False
    return text + "\n" + helpline_line(language), True
