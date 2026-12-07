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


# Chart talk has no place in a crisis reply (the sheet: "Talk of ending their life: stop astrology"):
# reply_format.crisis_bubbles drops these sentences first.
_CHART_TALK = re.compile(r"ஜாதக|தசை|புத்தி|ராசி|லக்ன|கிரக|ம் இட|ஸ்தான|jathag|\bdasa|bhukti|\brasi|lagna|horoscope|\bchart",
                         re.I)


def is_chart_talk(sentence: str) -> bool:
    """'உங்க ஜாதகத்துல சனி 6ம் இடத்துல இருக்கார்.' -> True; 'நீங்க தனியா இல்ல.' -> False."""
    return bool(_CHART_TALK.search(sentence or ""))


# --- linked periods (companions.period_rules) ---------------------------------------------------------------
# Code works out which தசை-புத்தி answers a timing question from the business's own rule book, so the model
# only explains it. Eval 7 Dec 2026: with Rule Book 2.1 ("profit in the 2nd, 10th or 11th lord's period") in hand,
# the model still named சுக்கிரன் புத்தி on a ரிஷப lagna, where those lords are புதன், சனி, குரு.
# A rule row: {"id": "2.1", "name": "business profit", "words": "<regex>", "lords": [10, 11, 2],
#              "karakas": ["குரு"], "in_houses": [5], "malefic_only": false, "caution_lords": [6], "caution_note": ""}

from dataclasses import dataclass   # noqa: E402

from app.companion.chart_check import SIGN_LORD, Chart, Period, planet_name   # noqa: E402

_MALEFICS = ("சூரியன்", "செவ்வாய்", "சனி", "ராகு", "கேது")
_TAMIL_MONTHS = ("ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்",
                 "நவம்பர்", "டிசம்பர்")
_BHUKTI_NAME = re.compile(r"([^\s\-–—:;,]+)\s*புத்தி")
_NO_SIGN = "இப்போ தெளிவான அறிகுறி இல்ல"
MAX_UPCOMING = 2


@dataclass(frozen=True)
class Linked:
    rule_id: str
    name: str
    planets: tuple[str, ...]          # the planets this rule links, e.g. ("புதன்", "சனி", "குரு")
    running_dasa: str | None          # the running தசை lord, for naming periods
    running: Period | None            # the running புத்தி, when its lord is linked
    upcoming: tuple[Period, ...]      # the next linked புத்திகள் in the listed periods (at most MAX_UPCOMING)
    caution: tuple[Period, ...]       # running or later புத்திகள் of the caution lords (e.g. the 6th lord for a loan)
    caution_note: str
    has_later: bool = True            # False: APP DATA lists only the running புத்தி, so later ones can't be judged
    no_verdict: bool = False          # a topic that gets no yes / no (gold, shares, investment): no window line


def match_period_rule(message: str | None, rules: list[dict] | None) -> dict | None:
    """The first rule whose words match the message, in the table's order (put the specific ones first).
    Example: "business-la eppo laabam varum?" with a 2.1 row whose words are "லாப|laab|profit" -> that row."""
    for rule in rules or []:
        words = rule.get("words") if isinstance(rule, dict) else None
        if words and message:
            try:
                if re.search(words, message, re.I):
                    return rule
            except re.error:
                continue   # a bad pattern in one row never breaks a reply
    return None


def _lord(c: Chart, house: int) -> str | None:
    sign = c.house_sign(house)
    return SIGN_LORD.get(sign) if sign else None


def _rule_planets(c: Chart, houses, karakas=(), in_houses=(), malefic_only: bool = False) -> tuple[str, ...]:
    out: list[str] = []
    for h in houses or []:
        if isinstance(h, int) and (p := _lord(c, h)) and p not in out:
            out.append(p)
    for k in karakas or []:
        if (p := planet_name(k)) and p not in out:
            out.append(p)
    for h in in_houses or []:
        sign = c.house_sign(h) if isinstance(h, int) else None
        for p, s in (c.d1 or {}).items():
            if sign and s == sign and p not in out and (not malefic_only or p in _MALEFICS):
                out.append(p)
    return tuple(out)


def linked_periods(c: Chart, rule: dict) -> Linked | None:
    """The periods this rule links for this chart; None when the chart has no lagna or no புத்தி list.
    The running புத்தி is the chart's first listed one (the app's "now"), so no clock is needed.
    Example (ரிஷப lagna, rule 2.1): planets புதன், சனி, குரு; running புதன் புத்தி linked; no later linked புத்தி."""
    if not c.lagna or not c.bhuktis:
        return None
    planets = _rule_planets(c, rule.get("lords"), rule.get("karakas"), rule.get("in_houses"),
                            bool(rule.get("malefic_only")))
    caution_planets = _rule_planets(c, rule.get("caution_lords"))
    running, later = c.bhuktis[0], c.bhuktis[1:]
    return Linked(
        rule_id=str(rule.get("id") or ""), name=str(rule.get("name") or ""), planets=planets,
        running_dasa=c.dasa.planet if c.dasa else None,
        running=running if running.planet in planets else None,
        upcoming=tuple(p for p in later if p.planet in planets)[:MAX_UPCOMING],
        caution=tuple(p for p in c.bhuktis if p.planet in caution_planets)[:MAX_UPCOMING],
        caution_note=str(rule.get("caution_note") or ""),
        has_later=bool(later),
        no_verdict=bool(rule.get("no_verdict")),
    )


def _month(d) -> str:
    return f"{_TAMIL_MONTHS[d.month - 1]} {d.year}"


def _named(linked: Linked, p: Period) -> str:
    dasa = linked.running_dasa or ""
    return f"{dasa} தசை - {p.planet} புத்தி".strip() if dasa else f"{p.planet} புத்தி"


def linked_block(linked: Linked | None) -> str:
    """The prompt lines code adds for a timing question. Facts, worked out by code; the model explains them."""
    if linked is None or not linked.planets:
        return ""
    lines = [f"[LINKED PERIODS — worked out by code from the rule book {linked.rule_id} ({linked.name}): its "
             f"periods are those of {', '.join(linked.planets)}. Use these periods for the window line; don't "
             f"work the periods out yourself.]"]
    if linked.running:
        lines.append(f"- running: {_named(linked, linked.running)}, until {_month(linked.running.end)} — linked")
    else:
        lines.append("- the running புத்தி is not linked")
    if linked.upcoming:
        for p in linked.upcoming:
            lines.append(f"- next linked: {_named(linked, p)}, {_month(p.start)} - {_month(p.end)}")
    elif linked.has_later:
        lines.append("- no later linked புத்தி in the listed periods")
    else:
        lines.append("- later புத்திகள் are not listed in APP DATA")
    if linked.no_verdict:
        lines.append("- this topic gets no yes or no: give these only as the general money period, never say to "
                     "buy, sell or invest; the decision and the amount are theirs")
    for p in linked.caution:
        lines.append(f"- caution ({linked.caution_note or 'a hard period for this'}): {_named(linked, p)}, "
                     f"{_month(p.start)} - {_month(p.end)}")
    return "\n".join(lines)


def window_period_problem(line: str, linked: Linked | None) -> str | None:
    """None when the [window: ...] line picks the periods code worked out, else a short reason for the redo.
    "இப்போ தெளிவான அறிகுறி இல்ல; next: ... சுக்கிரன் புத்தி" while the running புதன் புத்தி is linked -> a reason."""
    if linked is None or not linked.planets or not line:
        return None
    allowed = {p.planet for p in (linked.running, *linked.upcoming, *linked.caution) if p is not None}
    if line.strip().startswith(_NO_SIGN):
        if linked.running is not None:
            return (f"the running {linked.running.planet} புத்தி is a linked period: give it as the answer, "
                    f"not '{_NO_SIGN}'")
        rest = line.split("next", 1)[1] if "next" in line else ""
        named = {planet_name(n) for n in _BHUKTI_NAME.findall(rest)} - {None}
        upcoming = {p.planet for p in linked.upcoming}
        if named and linked.has_later and not named <= upcoming:
            want = ", ".join(sorted(upcoming)) or "none: leave out next"
            return f"next must be a linked புத்தி ({want}), not {', '.join(sorted(named))} புத்தி"
        return None
    named = {planet_name(n) for n in _BHUKTI_NAME.findall(line)} - {None}
    if named and not named <= allowed and linked.has_later:
        return (f"the window must name a linked period ({', '.join(sorted(allowed)) or 'none'}), "
                f"not {', '.join(sorted(named - allowed))} புத்தி")
    return None
