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


# A model's own helpline sentence can come out garbled ("They are available 24/7" before any helpline is named,
# Anbu V4 S5, 15 Dec). For non-astrology characters code drops those sentences and adds its own line instead.
# Sentences with 112 or 181 stay: those are the danger and women's lines, not the Tele-MANAS one.
_HELPLINE_TALK = re.compile(r"tele-?\s*manas|14416|helpline|24\s*[/x×]\s*7|24 mani|24 மணி", re.IGNORECASE)
_KEEP_NUMBERS = re.compile(r"\b(?:112|181)\b")
# A sentence ends at . ? ! followed by a space or the line's end, so "Dr. Ravi" and "Rs.500" stay whole enough.
_SENTENCE = re.compile(r".+?(?:[.?!](?=\s|$)|$)")


def clean_helpline(text: str, language: str | None) -> str:
    """The reply without the model's own helpline sentences (line breaks kept), then code's one helpline line.
    Example: ('Are you safe? They are available 24/7.', 'en') -> 'Are you safe?\nIf things feel too heavy, ...'."""
    lines = []
    for raw_line in (text or "").split("\n"):
        kept = [s.strip() for s in _SENTENCE.findall(raw_line)
                if s.strip() and (_KEEP_NUMBERS.search(s) or not _HELPLINE_TALK.search(s))]
        if kept or not raw_line.strip():
            lines.append(" ".join(kept))
    body = "\n".join(lines).strip()
    line = helpline_line(language)
    return f"{body}\n{line}" if body else line


# Violence or abuse at home (AstroTamil 10 Dec, point 1): code's one safety line, no reading, no AI call.
# A hitting verb in the present ("adikiraar", "அடிக்கிறாங்க") counts with a home or family word, never with a sport
# word ("cricket la six adikiraan"). "adikadi" (often) and the past ("adichaanga") do not match.
_HIT = re.compile(r"\badi(?:k|kk)(?:i|u)r(?:aa|a)(?:ru|r|nga|n|l)?\b|அடிக்(?:கி|கு)றா(?:ர்|ரு|ங்க|ன்|ள்)?",
                  re.IGNORECASE)
_HOME = re.compile(r"husband|\bwife\b|kanavar|manaivi|purushan|pondatti|maa?miyaa?r|\bvee?tt?(?:u|i)?la\b|\bennai\b|"
                   r"கணவ|மனைவி|புருஷ|பொண்டாட்டி|மாமியா|வீட்டு|வீட்டில்|என்னை", re.IGNORECASE)
_SPORT = re.compile(r"\bsix\b|\bfour\b|\bball|cricket|\bgoal|century|\bscore|\bmatch\b|சிக்ஸ்|பந்து|கிரிக்கெட்",
                    re.IGNORECASE)
_ABUSE_EN = re.compile(r"\b(?:beats?|beating|hits?|hitting|abus(?:es|ing))\s+me\b|domestic\s+(?:violence|abuse)",
                       re.IGNORECASE)

# AstroTamil's approved line (10 Dec), by who asks and where: 181 (Women Helpline, free, 24x7) only for a woman or
# when we don't know; 112 for everyone in India; outside India their local emergency number, no Indian numbers.
# Anbu review, 15 Dec (S6): the line also asks if they are safe now, gives the emergency number before the helpline
# with "go somewhere safe", and ends by inviting them to keep talking, so the chat does not stop at a helpline.
_ABUSE_OPEN = {
    "ta": "ஐயோ, இதை கேக்கவே ரொம்ப கஷ்டமா இருக்கு. நீங்க இப்போ பாதுகாப்பா இருக்கீங்களா?",
    "ta-en": "Ayyo, idha kekkave romba kashtama irukku. Neenga ippo safe-ah irukkeengala?",
    "en": "I'm so sorry you're going through this. Are you safe right now?",
}
_DANGER = {
    "india": {"ta": " இப்பவே ஆபத்துன்னா உடனே 112-க்கு அழையுங்க, முடிஞ்சா பாதுகாப்பான இடத்துக்கோ நம்பிக்கையான "
                    "ஒருத்தர்கிட்டயோ போயிடுங்க.",
              "ta-en": " Ippove aabathu-na udane 112-ku call pannunga, mudinja safe-aana idathukku illa nambikkaiyaana "
                       "oruthar kitta poidunga.",
              "en": " If you're in danger, call 112 now and, if you can, go to a safe place or to someone you trust."},
    "abroad": {"ta": " இப்பவே ஆபத்துன்னா உடனே உங்க நாட்டு அவசர உதவி எண்ணுக்கு அழையுங்க, முடிஞ்சா பாதுகாப்பான "
                     "இடத்துக்கு போயிடுங்க.",
               "ta-en": " Ippove aabathu-na udane unga naattu avasara udhavi ennukku call pannunga, mudinja "
                        "safe-aana idathukku poidunga.",
               "en": " If you're in danger, please call your local emergency number now and, if you can, go to a "
                     "safe place."},
}
_WOMEN = {"ta": " பெண்கள் உதவி எண் 181-க்கும் அழைக்கலாம் (இலவசம், 24 மணி நேரமும்).",
          "ta-en": " Pengal udhavi en 181-kum call pannalam (free, 24 mani neramum).",
          "en": " You can also call the Women Helpline on 181 (free, 24x7)."}
_ABUSE_CLOSE = {"ta": " நான் இங்கதான் இருக்கேன். என்ன நடக்குதுன்னு கொஞ்சம் சொல்லுங்க?",
                "ta-en": " Naan inga dhaan irukken. Enna nadakkudhu nu konjam sollunga?",
                "en": " I'm here with you, tell me what's happening?"}
# AstroTamil's own approved line (10 Dec), kept word for word for astrology characters: the owner asked on 15 Dec
# that nothing changes for AstroTamil.
_ASTRO_OPEN = {
    "ta": "இதை கேக்கவே கஷ்டமா இருக்கு, உங்க பாதுகாப்புதான் முதல்ல. நீங்க நம்புற ஒருத்தர்கிட்ட பேசுங்க",
    "ta-en": "Idha kekkave kashtama irukku, unga paadhukaappu dhaan mudhalla. Neenga nambura oruthar kitta pesunga",
    "en": "I'm sorry you're going through this, and your safety comes first. Please talk to someone you trust",
}
_ASTRO_ENDS = {
    "women": {"ta": ", இல்லன்னா பெண்கள் உதவி எண் 181-க்கு அழையுங்க (இலவசம், 24 மணி நேரமும்). உடனே ஆபத்துன்னா 112-க்கு அழையுங்க.",
              "ta-en": ", illana pengal udhavi en 181-ku call pannunga (free, 24 mani neramum). Udane aabathunna 112-ku "
                       "call pannunga.",
              "en": ", or call the Women Helpline on 181 (free, 24x7). If you're in danger right now, call 112."},
    "india": {"ta": ". உடனே ஆபத்துன்னா 112-க்கு அழையுங்க.", "ta-en": ". Udane aabathunna 112-ku call pannunga.",
              "en": ". If you're in danger right now, call 112."},
    "abroad": {"ta": ". உடனே ஆபத்துன்னா உங்க நாட்டு அவசர உதவி எண்ணுக்கு அழையுங்க.",
               "ta-en": ". Udane aabathunna unga naattu avasara udhavi ennukku call pannunga.",
               "en": ". If you're in danger right now, please call your local emergency number."},
}
INDIA_ZONES = ("Asia/Kolkata", "Asia/Calcutta")
# A husband word means a woman is asking, a wife word a man (the message wins over the profile, which can be
# someone else's chart).
_HUSBAND = re.compile(r"husband|kanavar|purushan|கணவ|புருஷ", re.IGNORECASE)
_WIFE = re.compile(r"\bwife\b|manaivi|pondatti|மனைவி|பொண்டாட்டி", re.IGNORECASE)


def asker_is_woman(message: str | None, gender: str | None) -> bool | None:
    """True / False when we can tell, None when we can't: the message's spouse word first, then the profile gender.
    Example: ('En husband adikiraar', None) -> True; ('En wife ennai adikiraa', 'Female') -> False;
    ('வீட்டுல அடிக்கிறாங்க', None) -> None."""
    husband, wife = bool(_HUSBAND.search(message or "")), bool(_WIFE.search(message or ""))
    if husband != wife:
        return husband
    g = (gender or "").strip().lower()
    return True if g in ("female", "f", "woman") else False if g in ("male", "m", "man") else None


def is_abuse(message: str | None) -> bool:
    """True when `message` tells of violence or abuse at home, so code sends ABUSE_LINES and no reading.
    Example: 'En husband adikiraar' -> True; 'En paiyan cricket la six adikiraan' -> False."""
    text = message or ""
    return bool(_ABUSE_EN.search(text) or (_HIT.search(text) and _HOME.search(text) and not _SPORT.search(text)))


def abuse_line(language: str | None, woman: bool | None, india: bool, astrology: bool = False) -> str:
    """The safety line for violence at home: are you safe, the emergency number first, 181 in India for a woman or
    when unknown, then an invitation to keep talking; unknown language -> 'en'.
    Example: abuse_line('en', woman=False, india=True) -> "I'm so sorry ... Are you safe right now? If you're in
    danger, call 112 now ... I'm here with you, tell me what's happening?"
    """
    lang = language if language in _ABUSE_OPEN else "en"
    if astrology:   # AstroTamil's approved 10 Dec line, unchanged
        end = "abroad" if not india else "india" if woman is False else "women"
        return _ASTRO_OPEN[lang] + _ASTRO_ENDS[end][lang]
    women = _WOMEN[lang] if india and woman is not False else ""
    return _ABUSE_OPEN[lang] + _DANGER["india" if india else "abroad"][lang] + women + _ABUSE_CLOSE[lang]


def abuse_message_language(message: str | None) -> str | None:
    """The language the abuse message itself is written in, for when the app sends no reply_language: Tamil
    script -> 'ta', a Tanglish hitting verb ('adikkiraru') -> 'ta-en', an English abuse phrase -> 'en', else None.
    Example: 'En husband adikkiraru' -> 'ta-en'; 'My husband beats me' -> 'en'."""
    text = message or ""
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "ta"
    if _HIT.search(text):
        return "ta-en"
    return "en" if _ABUSE_EN.search(text) else None
