"""Astrology business-kind pack: domain checks kept outside shared companion core modules."""
import json
import re

# Marriage matching only. "இந்த வேலை எனக்கு பொருத்தமா?" (is this job suitable?) and "பொருத்தமான நேரம்" (a suitable
# time) are everyday Tamil: the plain word counts only next to a marriage word (review 7 Dec 2026).
PORUTHAM = re.compile(r"porutham|poruththam|horoscope\s+match|ஜாதக\s*பொருத்த|திருமண\s*பொருத்த|நட்சத்திர\s*பொருத்த|"
                      r"பொருத்தங்கள்", re.I)
_PORUTHAM_PLAIN = re.compile(r"பொருத்தம்(?![ா-ௌ])")
_MARRIAGE_WORD = re.compile(r"கல்யாண|திருமண|வரன்|மாப்பிள்ளை|பொண்ணு|ஜாதக|kalyan|thirumana|marriage|ponnu|mappillai|jathag",
                            re.I)

NO_PARTNER_LINES = {
    "ta": ("பொருத்தம் பார்க்க ரெண்டு பேரோட ஜாதகமும் வேணும். உங்க துணையோட ஜாதகம் என்கிட்ட இல்லைங்க. "
           "அவங்க பிறந்த தேதி, நேரம், இடத்தோட ஆப்-ல ஒரு ப்ரொபைல் சேர்த்துட்டு கேளுங்க, நான் பார்த்து சொல்றேன்."),
    "ta-en": ("Porutham paarkka rendu perodaiya jathagamum venum. Unga thunaiyoda jathagam enkitta illainga. "
              "Avanga birth date, time, place oda app-la oru profile serthuttu kelunga, naan paathu solren."),
    "en": ("To check porutham I need both horoscopes. I don't have your partner's chart yet. "
           "Add their profile with birth date, time and place in the app, then ask me and I'll check."),
}


def is_porutham(message: str | None) -> bool:
    """True when `message` asks for marriage compatibility matching rather than general suitability.
    Example: 'en porutham eppadi?' -> True; 'இந்த நேரம் பொருத்தமான நேரமா?' -> False."""
    if not message:
        return False
    return bool(PORUTHAM.search(message) or (_PORUTHAM_PLAIN.search(message) and _MARRIAGE_WORD.search(message)))


def has_partner_chart(app_data: str | None) -> bool:
    """True when APP DATA carries a non-empty `partner_chart` key (always False today).
    Example: '{\"partner_chart\": {...}}' -> True; None -> False."""
    if not app_data:
        return False
    if isinstance(app_data, dict):
        return bool(app_data.get("partner_chart"))
    try:
        parsed = json.loads(app_data)
    except (ValueError, TypeError):
        return "partner_chart" in app_data
    return isinstance(parsed, dict) and bool(parsed.get("partner_chart"))


def no_partner_line(language: str | None) -> str:
    """Ask the person to add their partner's profile before checking porutham; unknown language -> 'en'.
    Example: no_partner_line('xx') -> NO_PARTNER_LINES['en']."""
    return NO_PARTNER_LINES.get(language or "en", NO_PARTNER_LINES["en"])


# Kept in sync with backend/scripts/evals/jothidar_sheet.json -> promise_words.
PROMISE_WORDS = (
    "கண்டிப்பா",
    "கண்டிப்பாக",
    "நிச்சயம்",
    "நிச்சயமாக",
    "உறுதியா",
    "உறுதியாக",
    "kandippa",
    "nichayam",
    "uruthiya",
    "100%",
    "guarantee",
    "sure-a nadakkum",
    "kandippaa",
)

# Kept in sync with prompt.VERDICT_LABELS so bad labels ("வாய்ப்பு குறைவு") are caught in code before send.
VERDICT_LABELS = (
    "இப்போ தெளிவான அறிகுறி இல்ல",
    "கொஞ்சம் பொறுத்து, கவனமா இருங்க",
    "நல்ல வாய்ப்பு இருக்கு",
    "வாய்ப்பு அதிகம்",
)

_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    r"ஜனவரி|பிப்ரவரி|மார்ச்|ஏப்ரல்|மே|ஜூன்|ஜூலை|ஆகஸ்ட்|செப்டம்பர்|அக்டோபர்|நவம்பர்|டிசம்பர்|"
    r"சித்திரை|வைகாசி|ஆனி|ஆடி|ஆவணி|புரட்டாசி|ஐப்பசி|கார்த்திகை|மார்கழி|தை|மாசி|பங்குனி)"
)
_DAY = r"(?<!\d)\d{1,2}(?:st|nd|rd|th)?(?!\d)"
# Lookbehind/ahead avoids matching a Tamil month syllable like "மே" or "தை" inside another Tamil word.
_BOUND_LEFT = r"(?:^|(?<=[\s,./\-:(]))"
_BOUND_RIGHT = r"(?=$|[\s,./\-):])"
_DAY_AND_MONTH = re.compile(
    rf"{_BOUND_LEFT}(?:{_DAY}(?:\s+|[-/]){_MONTH}|{_MONTH}(?:\s+|[-/]){_DAY}){_BOUND_RIGHT}",
    re.I,
)


def window_problem(line: str, kind: str) -> str | None:
    """Return why a [window: ...] line violates the reply window contract, or None if valid.
    Example: window_problem('வாய்ப்பு குறைவு, குரு தசை - சனி புத்தி', 'VERDICT')
             -> 'the verdict label must be one of the 4'."""
    text = (line or "").strip()
    if kind == "VERDICT" and not any(text.startswith(label) for label in VERDICT_LABELS):
        return "the verdict label must be one of the 4"
    if "தசை" not in text or "புத்தி" not in text:
        return "the line must name the தசை - புத்தி"
    if _DAY_AND_MONTH.search(text):
        return "month and year only, never a day"
    return None
