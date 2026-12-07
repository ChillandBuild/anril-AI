"""Astrology business-kind pack: domain checks kept outside shared companion core modules."""
import json
import re

PORUTHAM = re.compile(r"பொருத்த(?!மான)|porutham|poruththam|jathaga\s*porutham|horoscope\s+match", re.I)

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
    return bool(message and PORUTHAM.search(message))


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
