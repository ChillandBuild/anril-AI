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
    if kind == "VERDICT" and not any(text.startswith(label) for label in (*VERDICT_LABELS, *_NO_SIGN_OPENERS)):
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
from datetime import date   # noqa: E402

from app.companion import promise_check   # noqa: E402
from app.companion.chart_check import SIGN_LORD, Chart, Period, period_kind, period_pool, planet_name   # noqa: E402
_PERIOD_WORD = re.compile(r"[^\s\-–—:;,.!?()]+")

_MALEFICS = ("சூரியன்", "செவ்வாய்", "சனி", "ராகு", "கேது")
_TAMIL_MONTHS = ("ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்",
                 "நவம்பர்", "டிசம்பர்")
_BHUKTI_NAME = re.compile(r"([^\s\-–—:;,]+)\s*புத்தி")
_NO_SIGN = "இப்போ தெளிவான அறிகுறி இல்ல"
# AstroTamil 8 Dec item 3: the line above went out word for word (7 of 26 replies on 7 Dec) and with English "next:".
# Code keeps writing and checking the one canonical line; vary_no_sign rewords it as the reply leaves.
# (opener, what introduces the next better period)
NO_SIGN_LINES = (
    (_NO_SIGN, "அடுத்த நல்ல காலம்"),
    ("இப்போதைக்கு ஜாதகத்துல இதுக்கு தெளிவான அமைப்பு தெரியல", "வாய்ப்பு கூடும் காலம்"),
    ("இந்த காலத்துல இதுக்கு வலுவான அறிகுறி இல்லைங்க", "அடுத்து பார்க்க வேண்டிய காலம்"),
    ("இப்போ நடக்குற காலம் இதுக்கு நேரடியா பேசல", "அடுத்த சாதகமான காலம்"),
)
MAX_UPCOMING = 2
NEAR_END_DAYS = 30   # a good period ending this soon also says what comes next (Prem, 7 Dec)
_NONE_LATER = "இந்த தசையில அடுத்த சாதகமான புத்தி இல்ல"
_NO_SIGN_OPENERS = tuple(opener for opener, _ in NO_SIGN_LINES)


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
    now: Period | None = None         # the chart's running புத்தி, linked or not (for "until" dates)
    days_left: int | None = None      # days until the running linked புத்தி ends (None: no today given, or not linked)
    whole_dasa: bool = False          # the listed புத்திகள் run to the dasa's end, so "none later" is a fact
    neutral: str = ""                 # a no-verdict rule's own words after the period (rule row "neutral"; 8 Dec)

    @property
    def ends_soon(self) -> bool:
        return self.days_left is not None and self.days_left <= NEAR_END_DAYS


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


# "Is X good?" ("Karungali maalai potta nalladha?"): a verdict only when X is a life event the chart can time.
_GOOD_TO = re.compile(r"\bnall?a(?:dh|th)aa?\b|நல்லதா(?=[\s?!.,]|$)", re.I)
# A worn or kept item (rule 26: what it is for in tradition, never a yes or a promise). The client's own 7 Dec chat
# asked "karungaali maalai… Vangi potukalama", the "-lama" form (pre-push eval 8 Dec: a verdict 3 times of 3).
_ITEM = re.compile(r"கருங்காலி|karunga+li|ருத்ராட்ச|rudraksh|ராசி\s*கல்|ra+si\s*kal\b|ரத்தின|\bratna|\bgem(?:s|stone)?\b|"
                   r"\bstone\b|எந்திர|yantra|மோதிர|mothiram", re.I)
# Close family (AstroTamil 8 Dec, answer 2): a question about a parent, the husband or wife, or a child gets code's
# profile line, then a verdict from the user's OWN chart (9th house father, 4th mother, 7th spouse, 5th children).
# "amma" / "appa" alone is often said TO the astrologer ("Sollunga amma, en velai eppo?", "Nandri amma"): they count
# only with "my" before them or their own marker or topic after them ("en appa", "amma ku", "Amma health").
_MINE = r"(?:\b(?:en|enga|engal|ennoda|my|our)\s+|(?:என்|எங்க|எங்கள்|என்னோட|எங்களோட)\s*)"
# Only markers that can't be a topic of the person's own ("Amma velai eppo?" is said TO the astrologer: their job).
_AFTER = (r"(?:\s*(?:ku|kku|vukku|ukku|oda|voda|udaya|in)\b|\s+(?:health|udambu|udal|pathi|patthi)|"
          r"(?:வுக்கு|வோட|வின்|க்கு|களுக்கு|களோட)|\s+(?:உடம்பு|உடல்|ஆரோக்கிய|பற்றி|பத்தி|நலம்|படிப்பு))")


def _family_word(tamil: str, latin: str) -> str:
    """A family word said to the astrologer or of the person's own future counts only as "my X" or "X's":
    "en appa", "amma ku", "பிள்ளைக்கு"; not "Sollunga amma", "Pillai eppo pirakkum?" (their own child birth)."""
    return (rf"{_MINE}(?:{tamil}|\b{latin}\b)|(?:{tamil}|\b{latin})(?={_AFTER})")


_FAMILY_WORDS = {
    "father": _family_word("அப்பா(?!டா)", "appa") + r"|தந்தை|\bfather|\bdad\b|thandhai",
    "mother": _family_word("அம்மா", "amma") + r"|தாய்(?!மொழி)|\bmother(?!\s*tongue)|\bmom\b|\bthaai\b",
    "parents": r"பெற்றோர்|\bparents?\b|petror",
    "husband": r"கணவ|\bhusband|\bhubby\b|kanavar|புருஷன்|purushan|வீட்டுக்காரர்",
    "wife": r"மனைவி|\bwife\b|manaivi|பொண்டாட்டி|pondatti",
    "son": r"மக(?:ன்|னு|னை|னி|னோ)|\bson\b|\bmagan|பையன(?:்|ு|ை|ோ)|\bpaiyan",   # மகனுக்கு: the pulli goes
    "daughter": r"மக(?:ள்|ளு|ளை|ளி|ளோ)|daughter|\bmagal",
    "children": _family_word("பிள்ளை(?!யார்)", "pillai") + r"|பிள்ளைகள்|\bkids?\b|children",
}
# A spouse to come is the person's own marriage ("Husband eppo kidaipaar", "Future husband epdi irupar").
_SPOUSE_TO_BE = re.compile(r"\bfuture\b|varapo|varungal|வரப்போ|வருங்கால|kidaip|kidaikkum\s+husband|கிடைப்ப", re.I)
# Grief ("என் அப்பா இறந்துட்டார்"): care, never a reading or a profile line.
_GRIEF = re.compile(r"இறந்த|இறந்து|இறந்துட்ட|மறைந்த|தவறிட்ட|காலமான|\birand(?:h)?u|\birandh|\bpassed\s+away|\bdied\b|"
                    r"\bdeath\b|\bthavari(?:tt)?a", re.I)
_FAMILY = {member: re.compile(words, re.I) for member, words in _FAMILY_WORDS.items()}
# The person receives it ("En appa sothu ENAKKU kidaikuma", "ENAKU husband eppo kidaipaar?"): their own question.
# "Enaala" (because of me) does not count: "Enaala en appa amma ku naladhalu nadakuma" is about the parents.
# English: "Will I get…" is theirs, "tell me about my father" is not (code review 8 Dec).
_SELF = re.compile(r"எனக்கு|நான்|\benakk?u\b|\bnaan\b|\bnan\b|"
                   r"\bI\s+(?:get|will|have|am|can|should|go|marry|buy)\b|\b(?:for|to)\s+me\b", re.I)
# Anyone else (rule 13: no chart, no reading). Not siblings: "anna" / "akka" are also said to the astrologer, so a
# sibling question keeps today's handling until AstroTamil answers (8 Dec, question a).
_OTHER_PERSON = re.compile(r"\bfriend|நண்ப|தோழி|\bnanban|\bthozhi|colleague|சக\s*ஊழிய", re.I)
FAMILY_HOUSES = {"father": (9,), "mother": (4,), "parents": (9, 4), "husband": (7,), "wife": (7,),
                 "son": (5,), "daughter": (5,), "children": (5,)}
_FAMILY_WHO = {   # (who, pronoun, "to them") for the profile line
    "father": ("அப்பா", "அவர்", "அவருக்கு"), "mother": ("அம்மா", "அவங்க", "அவங்களுக்கு"),
    "parents": ("அப்பா அம்மா", "அவங்க", "அவங்களுக்கு"), "husband": ("கணவர்", "அவர்", "அவருக்கு"),
    "wife": ("மனைவி", "அவங்க", "அவங்களுக்கு"), "son": ("மகன்", "அவங்க", "அவங்களுக்கு"),
    "daughter": ("மகள்", "அவங்க", "அவங்களுக்கு"), "children": ("பிள்ளைகள்", "அவங்க", "அவங்களுக்கு"),
}


def family_member(message: str | None) -> str | None:
    """Whose life a question is about, when it is close family's: "father", "mother", "parents", "husband", "wife",
    "son", "daughter", "children"; None for the person's own life or anyone else (rule 13).
    family_member("en appa amma ku naladhu nadakuma") -> "parents"; ("En appa sothu enakku kidaikuma") -> None (theirs);
    ("கணவன் மனைவி ஒற்றுமை கூடுமா?") -> None (the couple: their own marriage)."""
    text = message or ""
    if _SELF.search(text) or _OTHER_PERSON.search(text) or _GRIEF.search(text):
        return None
    found = [m for m, pattern in _FAMILY.items() if pattern.search(text)]
    if {"husband", "wife"} <= set(found) or ({"husband", "wife"} & set(found) and _SPOUSE_TO_BE.search(text)):
        return None
    if {"father", "mother"} <= set(found) or "parents" in found:
        return "parents"
    return found[0] if found else None


def family_rule(message: str | None) -> dict | None:
    """A period rule for a close-family question, from their answer's houses: family_rule("En son studies epdi irkum")
    -> {"id": "family.son", "name": "son", "lords": [5]}. None when it is not close family."""
    member = family_member(message)
    return {"id": f"family.{member}", "name": member, "lords": list(FAMILY_HOUSES[member])} if member else None


# AstroTamil 9 Dec, point 3: sensitive questions get no verdict, only the married-life reading for this period, and
# code's close line. Our short list (Prem, 9 Dec): a second marriage while married, deciding to divorce or separate
# from a current partner, a partner's affair. A past divorce or a death with a remarriage question is not one.
_SECOND_MARRIAGE = re.compile(
    r"second\s*marriage|2nd\s*marriage|remarr|\brend(?:a|u)?vadh?u\s*(?:kalyan|thiruman|marriage)|"
    r"\b(?:marupad(?:i|iyum)|innoru)\s*(?:kalyan|thiruman|marriage)|"
    r"(?:இரண்டாவது|ரெண்டாவது|இன்னொரு|மறுபடியும்)\s*(?:கல்யாண|திருமண)|மறுமண", re.I)
# Always about a marriage ending: divorce words. "separate" / "pirinju" only with a spouse word ("Business partner
# separate pannalama?" is not one; review 9 Dec).
_DIVORCE = re.compile(r"divorce|விவாகரத்து|vivaa?karath|vivagarath", re.I)
_PARTING = re.compile(r"\bpirinj|\bpiriya|பிரிஞ்சு|பிரிந்து|பிரியலா|\bseparat", re.I)
_SPOUSE = re.compile(r"husband|\bwife|kanavar|manaivi|purushan|pondatti|கணவ|மனைவி|புருஷ", re.I)
# "affair" alone is also "business affairs": only with a spouse word, unless the word itself means an affair.
_AFFAIR_WORD = re.compile(r"கள்ளக்காதல்|kalla\s*k(?:aa|a)dh?al|extra[\s-]*marital", re.I)
_AFFAIR = re.compile(r"\baffair\b|another\s+(?:woman|man)|\bvera\s*(?:ponnu|pen|aan|aambala)\s*(?:kooda|kuda)", re.I)
_CHEAT = re.compile(r"cheat|ஏமாத்து|ஏமாற்று|\bemaath|\byemaath", re.I)
_MONEY = re.compile(r"money|\bpanam|பணம்|business|partner|வியாபார|\bloan|கடன்", re.I)
# A marriage that already ended, in the past tense only ("Divorce aagidumaa?" is a question about the future).
_PAST_ENDED = re.compile(r"divorce\s*(?:aagi|aachu|aayi|ayi|achu)\b|after\s+(?:my\s+)?divorce|"
                         r"\b(?:got|was|am|i'm|already)\s+divorced|"
                         r"விவாகரத்து\s*(?:ஆகி|ஆச்சு|ஆயி)(?=[\s,.!?]|$)|\bwidow|விதவை", re.I)
# Someone else's marriage ("En akka divorce case"): a relative named as theirs ("en akka", "akkavukku"), not "Akka,"
# said to the astrologer (review 9 Dec), and never "anna".
_RELATIVE = re.compile(
    r"\b(?:en|my|enga|engal)\s+(?:akka|thambi|thangach\w*|thangai|sister|brother|magan|magal|son|daughter)|"
    r"\b(?:akka|thambi|thangachi|thangai)(?:vu|v)?(?:kku|ku|oda|kitta)\b|"
    r"\b(?:sister|brother|son|daughter)'s\b|\b(?:magan|magal)\w*|"
    r"என்\s*(?:அக்கா|தம்பி|தங்கை|தங்கச்சி|மகன்|மகள்)|(?:அக்கா|தம்பி|தங்கை|தங்கச்சி|மகன்|மகள்)(?:வுக்கு|க்கு|வோட|ோட|ுக்கு)", re.I)
# Their husband or wife leaving them, or remarrying (AstroTamil 10 Dec, point 1). Future or question forms only:
# "விட்டு போயிட்டார்" (past) is also said of a death. Asked with a spouse word, so "vera kalyanam" is the spouse's.
_SPOUSE_LEAVING = re.compile(
    r"\bvittu\s*(?:poiduv|poyiduv|poiruv|povaa|poga\s*por)|விட்டு\s*(?:போயிடுவ|போய்டுவ|போயிருவ|போவா|போகப்\s*போற)|"
    r"\b(?:leave|leaving)\s+me\b|\b(?:vera|innoru)\s*(?:kalyan|thiruman)\w*\s*(?:pann|sei|sey)|"
    r"(?:வேற|வேறு|இன்னொரு)\s*(?:கல்யாண|திருமண)\w*\s*(?:பண்ண|செய்)|\b(?:will|would)\s+(?:he|she)\s+(?:re)?marry|"
    r"\bmarry\s+(?:another|someone\s+else)|"
    r"(?:husband|wife|kanavar|manaivi)\s*(?:ku|kku|ukku)\s*(?:second|2nd|rendavadhu|innoru)\s*(?:marriage|kalyan)", re.I)
SENSITIVE_CLOSE = {
    "ta": "இது கொஞ்சம் உணர்வுபூர்வமான விஷயம், அதனால நம்ம ஜோதிடர்கிட்ட நேரடியா பேசினா இன்னும் உதவியா இருக்கும்.",
    "ta-en": "Idhu konjam unarvupoorvamaana vishayam, adhanaala namma jothidar kitta neradiyaa pesina innum "
             "udhaviyaa irukkum.",
    "en": "This is a sensitive matter, so talking to our astrologer directly will help you more.",
}


def sensitive_kind(message: str | None, facts: dict | None) -> str | None:
    """"second_marriage", "divorce", "affair" or "spouse_leaving" for the person's own sensitive marriage question,
    else None.
    facts: the chat facts from BEFORE this message (this message's own "second marriage" must not count as a past
    divorce). sensitive_kind("Enaku rendavadhu kalyanam nadakuma?", married) -> "second_marriage";
    ("En akka divorce case epdi mudiyum?", married) -> None; ("Divorce aagi 2 varusham, marupadiyum kalyanam?") -> None."""
    text = message or ""
    if _OTHER_PERSON.search(text) or _RELATIVE.search(text):
        return None

    def value(name: str) -> str | None:
        entry = (facts or {}).get(name)
        return entry.get("value") if isinstance(entry, dict) else None
    spouse = bool(_SPOUSE.search(text))
    if _AFFAIR_WORD.search(text) or (spouse and (_AFFAIR.search(text)
                                                 or (_CHEAT.search(text) and not _MONEY.search(text)))):
        return "affair"
    if _PAST_ENDED.search(text):
        return None
    if spouse and _SPOUSE_LEAVING.search(text) and not _GRIEF.search(text):
        return "spouse_leaving"   # before a second marriage: "Husband ku second marriage" is the spouse's
    if _DIVORCE.search(text) or (spouse and _PARTING.search(text)):
        return "divorce"
    # only a STATED earlier ending (a widow, a past divorce) frees the question: an assumed one came from asking
    # about a second marriage itself, so it stays sensitive every time (review 9 Dec)
    ended = (facts or {}).get("earlier_marriage_ended")
    if (_SECOND_MARRIAGE.search(text) and value("marital_status") == "married"
            and not (isinstance(ended, dict) and ended.get("value") == "yes" and ended.get("how") == "stated")):
        return "second_marriage"
    return None


_REFERRAL = re.compile(r"ஜோதிட|astrolog|jothidar|AstroTamil|நான் ஒரு AI|செயற்கை\s*நுண்ணறிவு|\bI'?m an AI\b|"
                       r"naan oru AI", re.I)


def sensitive_drop(sentence: str) -> bool:
    """A sentence a sensitive reply must not keep: one sending them to an astrologer or saying it is an AI (code's
    close line says it once; probe eval 9 Dec: 2-3 referrals in 8 of 10), or a verdict / no-sign phrase the model
    copied from an earlier answer in the chat (probe re-run 9 Dec, 1 of 15)."""
    text = sentence or ""
    return bool(_REFERRAL.search(text)) or any(label in text for label in (*VERDICT_LABELS, *_NO_SIGN_OPENERS))


def sensitive_note(kind: str) -> str:
    """The prompt note for a sensitive question (code adds the close line after the reply)."""
    return (f"[SENSITIVE — code's note] This is a sensitive question ({kind.replace('_', ' ')}). No verdict, no "
            "'go ahead' or 'don't', and no [window: ...] or [remedy: ...] line. Read only their married life in this "
            "period: the 7th house and the running தசை-புத்தி from APP DATA. If the period is tough, say so gently "
            "and say when it eases. Never a date for a separation or a second marriage, and no fear or blame words. "
            "No moral comments and no advice about their suspicions or feelings being wrong. Don't send them to an "
            "astrologer and don't say you are an AI: code's closing line does that.")


def family_line(member: str) -> str:
    """Code's opening line for a close-family question (their answer 2; the parents line is theirs word for word).
    family_line("husband") -> "கணவர் பற்றி துல்லியமா சொல்ல அவர் ஜாதகம் வேணும். …பொதுவா சொல்றேன்:"."""
    who, they, to_them = _FAMILY_WHO[member]
    return (f"{who} பற்றி துல்லியமா சொல்ல {they} ஜாதகம் வேணும். விரிவா தெரிஞ்சுக்க {to_them} ஒரு புது profile "
            "உருவாக்கி கேளுங்க. இப்போ உங்க ஜாதகப்படி பொதுவா சொல்றேன்:")


def family_block(member: str) -> str:
    """The prompt note for a close-family question: read it from this person's chart, never refuse."""
    houses = " and ".join(f"house {h}" for h in FAMILY_HOUSES[member])
    return (f"[CLOSE FAMILY — this question is about their {member}]\nCode opens the reply with one line saying an "
            "exact reading needs their own chart and a new profile. Do not say that again, do not say you lack "
            "their chart, do not refuse and do not tell them to add a profile. Give a general reading from THIS "
            f"person's own chart: {houses} and the running தசை - புத்தி. No death, no serious illness, no fear words.")


# A refusal after code's family line contradicts it (live 3 Dec: "உங்க கணவர் ஜாதகம் என்கிட்ட இல்லைங்க").
# Any sentence about THEIR chart ("அவர்களின் ஜாதகத்தை தனியாகப் பார்ப்பது…", eval 8 Dec) is the profile ask again
# or a reading code can't give: only this person's own chart (உங்க ஜாதகம்) is read.
_FAMILY_REFUSAL = re.compile(
    r"ஜாதகம்\s*(?:என்கிட்ட|என்னிடம்|எங்கிட்ட)\s*இல்ல|ஜாதகம்\s*இல்லாம|சொல்றது\s*முறை\s*இல்ல|சொல்ல\s*முடியாது|"
    r"சொல்ல\s*இயலாது|profile|ப்ரொபைல்|ப்ரோஃபைல்|ப்ரோபைல்|தனி(?:த்தனி)?யா(?:க(?:ச்|ப்)?)?\s*(?:ஒரு\s*)?(?:ப்ரொ|சேர்|பதிவ)|"
    r"(?<!\S)(?!உங்|என்|எங்)\S*(?:அவ\S*|ஓட|வோட|டைய|ின்)\s+(?:தனிப்பட்ட\s+)?ஜாதக|"
    r"\bdon'?t\s+have\s+(?:their|his|her|your\s+\w+'?s?)\s+(?:chart|horoscope)|\bcan'?t\s+(?:say|tell|predict)|"
    r"jathagam\s+(?:en\s*kitta\s+)?illa", re.I)


def family_refusals(text: str | None) -> list[str]:
    """Sentences of a close-family reply that refuse or send them to add a profile (code's line already did)."""
    return [sent for sent in re.split(r"(?<=[.!?\n])\s*", text or "") if sent.strip() and _FAMILY_REFUSAL.search(sent)]


def verdict_fits(message: str | None, period_rules: list[dict] | None) -> bool:
    """A yes/no question gets a verdict from this person's chart only when it is about their own life (Manjari eval,
    8 Dec). verdict_fits("Karungali maalai potta nalladha?", rules) -> False (an item, no event);
    verdict_fits("en appa amma ku naladhu nadakuma", rules) -> True (close family: their own chart, 8 Dec answer 2);
    verdict_fits("En friend ku job kidaikuma?", rules) -> False (anyone else: rule 13);
    verdict_fits("Gold vaanga nalladha?", [rule 3.2]) -> True; verdict_fits("Nalla kaalam varuma?", []) -> True."""
    from app.companion.chip_repeats import topics   # chip_repeats -> reply_format -> prompt -> this module
    text = message or ""
    if _ITEM.search(text):
        return False
    if family_member(text):   # close family: a reading from their own chart (AstroTamil 8 Dec, answer 2)
        return True
    if _OTHER_PERSON.search(text) and not _SELF.search(text):   # a friend, a sister: rule 13, no reading
        return False
    if match_period_rule(text, period_rules) is not None:
        return True
    return bool(topics(text)) or not _GOOD_TO.search(text)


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


def linked_periods(c: Chart, rule: dict, today: date | None = None) -> Linked | None:
    """The periods this rule links for this chart; None when the chart has no lagna or no புத்தி list.
    The running புத்தி is the chart's first listed one (the app's "now"), so no clock is needed.
    Example (ரிஷப lagna, rule 2.1): planets புதன், சனி, குரு; running புதன் புத்தி linked; no later linked புத்தி."""
    if not c.lagna or not c.bhuktis:
        return None
    planets = _rule_planets(c, rule.get("lords"), rule.get("karakas"), rule.get("in_houses"),
                            bool(rule.get("malefic_only")))
    caution_planets = _rule_planets(c, rule.get("caution_lords"))
    running, later = c.bhuktis[0], c.bhuktis[1:]
    linked_now = running.planet in planets
    days_left = (running.end - today).days if (today and linked_now and running.end) else None
    whole_dasa = bool(later and c.dasa and c.dasa.end and later[-1].end and later[-1].end >= c.dasa.end)
    return Linked(
        rule_id=str(rule.get("id") or ""), name=str(rule.get("name") or ""), planets=planets,
        running_dasa=c.dasa.planet if c.dasa else None,
        running=running if linked_now else None,
        upcoming=tuple(p for p in later if p.planet in planets)[:MAX_UPCOMING],
        caution=tuple(p for p in c.bhuktis if p.planet in caution_planets)[:MAX_UPCOMING],
        caution_note=str(rule.get("caution_note") or ""),
        has_later=bool(later),
        no_verdict=bool(rule.get("no_verdict")),
        neutral=str(rule.get("neutral") or "").strip(),
        now=running,
        days_left=days_left,
        whole_dasa=whole_dasa,
    )


def _month(d) -> str:
    return f"{_TAMIL_MONTHS[d.month - 1]} {d.year}"


def add_period_dates(c: Chart, text: str, todo: list[tuple[str, str]]) -> str:
    """Code says the dates of a புத்தி / தசை the reply named without them (chart_check.undated_periods), after its
    first mention: 'நான் சொன்ன அந்த சுக்கிரன் புத்தி காலத்துல' -> 'நான் சொன்ன அந்த சுக்கிரன் புத்தி (மே 2027 - ஜூலை 2028)
    காலத்துல'. Any spelling the checker reads counts ('சுக்ரன் புக்தி', 'Sukran bhukti'). Full eval 9 Dec: 9 of 450
    replies named one with no dates (the guard reads the previous reply as dating it, or the bubble cap cut the dated
    sentence after the guard). todo: what is still to date, across the bubbles of one reply; each one dated here is
    taken off it, so a later bubble is left alone."""
    words = list(_PERIOD_WORD.finditer(text))
    found: dict[tuple[str, str], re.Match] = {}
    for first, second in zip(words, words[1:]):
        key = (period_kind(second.group(0)), planet_name(first.group(0)))
        if key in todo and key not in found and not text[first.end():second.start()].strip():
            found[key] = second
    for key, word in sorted(found.items(), key=lambda kv: -kv[1].end()):   # from the end: positions stay valid
        period = next((x for x in period_pool(c, key[0]) if x.planet == key[1]), None)
        if period is None:
            continue
        span = f"{_month(period.start)} - {_month(period.end)}" if period.end else f"{_month(period.start)} முதல்"
        text = f"{text[:word.end()]} ({span}){text[word.end():]}"
        todo.remove(key)
    return text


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
        soon = f", ends in {linked.days_left} days" if linked.ends_soon else ""
        lines.append(f"- running: {_named(linked, linked.running)}, until {_month(linked.running.end)} — linked{soon}")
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
    if line.strip().startswith(_NO_SIGN_OPENERS):   # the model may copy an earlier reply's wording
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


# --- the window line code writes when the model's still fails (7 Dec 2026: every sheet mark must pass) -------------

def _span(linked: Linked, p: Period) -> str:
    """A period as the window line names it: the running one only to its end (a past start year reads as an old
    date, eval 7 Dec), any other start - end (eval 7 Dec: a next period with only "மே 2027" failed window)."""
    if p is linked.now:
        return f"{_named(linked, p)}, {_month(p.end)} வரை"
    return f"{_named(linked, p)}, {_month(p.start)} - {_month(p.end)}"


def _after(linked: Linked) -> str:
    """What comes after a good period that ends within NEAR_END_DAYS: '; next: <span>', or '; <none in this dasa>'
    when the listed புத்திகள் reach the dasa's end; '' when it isn't ending soon or the list stops short."""
    if not linked.ends_soon:
        return ""
    if linked.upcoming:
        return f"; next: {_span(linked, linked.upcoming[0])}"
    return f"; {_NONE_LATER}" if linked.whole_dasa else ""


def _no_sign_alone(linked: Linked) -> str:
    """No linked period now or ahead: say none comes in this dasa when the list runs to its end, else end the line
    (pre-push eval 8 Dec: a bare opener said nothing of what comes, and the model offered its own undated புத்தி)."""
    return f"{_NO_SIGN}; {_NONE_LATER}" if linked.whole_dasa else f"{_NO_SIGN}."


def code_window_line(linked: Linked, kind: str) -> str:
    """The [window: ...] line from the linked periods alone, used when the model's line still fails after the redo,
    so a timing answer never goes out without one (eval 7 Dec: 'ippo loan edukkalama?' opened with a greeting).
    VERDICT: running linked -> good chance; a caution period -> wait and be careful; a later linked one -> no clear
    sign + next; else no clear sign. TIME WINDOW: running linked -> its dates; else no clear sign (+ next)."""
    if linked.running is not None:
        return (f"நல்ல வாய்ப்பு இருக்கு: {_span(linked, linked.running)}{_after(linked)}" if kind == "VERDICT"
                else f"{_span(linked, linked.running)}: வாய்ப்பு அதிகம்{_after(linked)}")
    if kind == "VERDICT" and linked.caution:
        # AstroTamil 8 Dec: a low chance is said gently AND gives the next better period from the bhukti list
        later = [p for p in linked.upcoming if p.start >= linked.caution[0].start]
        nxt = f"; next: {_span(linked, later[0])}" if later else ""
        return f"கொஞ்சம் பொறுத்து, கவனமா இருங்க: {_span(linked, linked.caution[0])}{nxt}"
    if linked.upcoming:
        return f"{_NO_SIGN}; next: {_span(linked, linked.upcoming[0])}"
    return _no_sign_alone(linked)


_NEXT = re.compile(r";\s*next\s*:\s*", re.I)


def vary_no_sign(text: str | None, earlier: list[str] | tuple[str, ...]) -> str | None:
    """The canonical no-sign line and every '; next: ' reworded with the NO_SIGN_LINES pair used longest ago in
    earlier (this chat's replies, oldest first), so two replies never open alike and no English "next:" is left.
    'இப்போ தெளிவான அறிகுறி இல்ல; next: X' after a reply that used pair 1 -> 'இப்போதைக்கு ஜாதகத்துல …; வாய்ப்பு கூடும் காலம்: X'."""
    if not text or (_NO_SIGN not in text and not _NEXT.search(text)):
        return text

    def last_use(i: int) -> int:
        opener, nxt = NO_SIGN_LINES[i]
        return max((n for n, reply in enumerate(earlier or ()) if opener in reply or nxt in reply), default=-1)

    opener, nxt = NO_SIGN_LINES[min(range(len(NO_SIGN_LINES)), key=lambda i: (last_use(i), i))]
    return _NEXT.sub(f"; {nxt}: ", text.replace(_NO_SIGN, opener, 1))


def unvary_no_sign(text: str | None) -> str | None:
    """vary_no_sign undone, for checks that compare verdicts (evals, tests): any wording back to the canonical
    '<_NO_SIGN>; next: <span>'. The same verdict and period, said another way, compare equal."""
    if not text:
        return text
    for opener, _ in NO_SIGN_LINES:   # reply_format.split_verdict undone: the verdict and its period on one line
        text = re.sub(rf"^({re.escape(opener)})\n", r"\1; ", text, flags=re.M)
    for label in VERDICT_LABELS:
        if label != _NO_SIGN:
            text = re.sub(rf"^({re.escape(label)})\n", r"\1: ", text, flags=re.M)
    for opener, nxt in NO_SIGN_LINES:
        text = text.replace(f"; {nxt}: ", "; next: ").replace(opener, _NO_SIGN)
    return text


_NEUTRAL = "சேமிப்புக்கான பொதுவான காலம்; முடிவும் தொகையும் உங்களுடையது"


def neutral_window_line(linked: Linked) -> str:
    """A no-verdict topic (gold, shares, investment) still opens with its period, never a yes or no:
    'செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை: சேமிப்புக்கான பொதுவான காலம்; முடிவும் தொகையும் உங்களுடையது'."""
    if linked.running is not None:
        nxt = _after(linked) if linked.upcoming else ""   # never "no good period": this topic gets no verdict
        words = linked.neutral or _NEUTRAL   # the rule row's own words: gambling says no yes/no (AstroTamil 8 Dec)
        return f"{_span(linked, linked.running)}: {words}{nxt}"
    if linked.upcoming:
        return f"{_NO_SIGN}; next: {_span(linked, linked.upcoming[0])}"
    return _no_sign_alone(linked)


def needs_caution(line: str, linked: Linked | None, kind: str | None) -> str | None:
    """A yes / no question whose rule has a caution period (a loan: the 6th lord's) must name it when the running
    period is not linked, or the answer misses the rule book's point (eval 7 Dec: the loan caution came and went)."""
    if linked is None or kind != "VERDICT" or linked.running is not None or not linked.caution:
        return None
    named = {planet_name(n) for n in _BHUKTI_NAME.findall(line or "")} - {None}
    if named & {p.planet for p in linked.caution}:
        return None
    c = linked.caution[0]
    return (f"name the caution period ({linked.caution_note or 'a hard period'}): "
            f"{_named(linked, c)}, {_month(c.start)} - {_month(c.end)}")


# --- chart focus: facts from the business's books for questions that are not about timing ----------------------
# A focus row in period_rules: {"id": "staff", "name": "staff", "words": "<regex>", "focus_houses": [3],
#   "focus_note": "staff and servants are read from the 3rd house and its lord (சாதக பாரிசாதம் p.10), not the 6th"}

def match_focus_rule(message: str | None, rules: list[dict] | None) -> dict | None:
    """The first focus row (one with focus_houses) whose words match the message."""
    return match_period_rule(message, [r for r in rules or [] if isinstance(r, dict) and r.get("focus_houses")])


def focus_block(c: Chart, rule: dict | None) -> str:
    """'[CHART FOCUS — ...] 3rd house = கடகம், its lord சந்திரன் sits in the 12th; planets in it: none.'"""
    if rule is None or not c.lagna:
        return ""
    lines = [f"[CHART FOCUS — from the business's books: {rule.get('focus_note') or rule.get('name')}. Read it this "
             f"way for this chart:]"]
    for h in rule.get("focus_houses") or []:
        sign = c.house_sign(h) if isinstance(h, int) else None
        if not sign:
            continue
        lord = SIGN_LORD.get(sign)
        lord_house = c.house_of(c.d1[lord]) if lord in (c.d1 or {}) else None
        inside = [p for p, s in (c.d1 or {}).items() if s == sign]
        lines.append(f"- {h}ம் இடம் = {sign}; its lord {lord}" + (f" sits in the {lord_house}ம் இடம்" if lord_house else "")
                     + f"; planets in it: {', '.join(inside) or 'none'}")
    return "\n".join(lines) if len(lines) > 1 else ""


_MARS_STRONG = {"மேஷம்": "its own sign (ஆட்சி)", "விருச்சிகம்": "its own sign (ஆட்சி)", "மகரம்": "exalted (உச்சம்)",
                "சிம்மம்": "சிம்மம்"}
_DOSHAM_ASK = re.compile(r"தோஷ|dosh|sevvai|செவ்வாய்\s*தோஷ|mangal|manglik|kuja", re.I)


def dosham_block(c: Chart, message: str | None) -> str:
    """செவ்வாய் தோஷம் facts code can settle: Mars in its own sign (மேஷம், விருச்சிகம்), exalted (மகரம்), in சிம்மம், or
    with குரு or சுக்கிரன் cancels or reduces it (the Rule Book's 15.1 reasons the app itself sends). Eval 7 Dec:
    'sevvai dosham irukkunu sonnanga, unmaiya?' got 'yes, it exists' for Mars in மேஷம்."""
    if not message or not _DOSHAM_ASK.search(message) or "செவ்வாய்" not in (c.d1 or {}):
        return ""
    sign = c.d1["செவ்வாய்"]
    house = c.house_of(sign) if c.lagna else None
    reasons = []
    if sign in _MARS_STRONG:
        reasons.append(f"செவ்வாய் is in {_MARS_STRONG[sign]}")
    for p in ("குரு", "சுக்கிரன்"):
        if (c.d1 or {}).get(p) == sign:
            reasons.append(f"செவ்வாய் sits with {p}")
    if c.lagna == "சிம்மம்":
        reasons.append("the lagnam is சிம்மம்")
    where = f"செவ்வாய் is in {sign}" + (f", the {house}ம் இடம் from lagnam" if house else "")
    running = (f" Name the running {c.dasa.planet} தசை - {c.bhuktis[0].planet} புத்தி in the answer too."
               if c.dasa and c.bhuktis else "")
    if not reasons:
        return f"[DOSHAM — worked out by code: {where}. No cancelling reason in the chart.{running}]"
    return (f"[DOSHAM — worked out by code: {where}. It is cancelled or much reduced because "
            f"{'; '.join(reasons)}. Say so plainly and gently; no fear, no paid pooja.{running}]")


def asks_dosham(message: str | None) -> bool:
    return bool(message and _DOSHAM_ASK.search(message))


# --- off-topic and order words (the sheet suite's off_topic tag and 'soft' check, 7 Dec 2026) --------------------
OFF_TOPIC = re.compile(r"lucky\s*number|அதிர்ஷ்ட\s*எண்|naal[ae]i?k\w*\s+(?:enakku\s+|ennoda\s+)?naal\s+eppadi|"
                       r"நாளை\w*\s+(?:எனக்கு\s+)?(?:நாள்|பலன்)|tomorrow\s+(?:be\s+)?(?:for\s+me|prediction)|"
                       r"how\s+will\s+tomorrow|today'?s\s+(?:prediction|rasi\s*palan)|இன்றைய\s+(?:ராசி\s*)?பலன்", re.I)
OFF_TOPIC_LINES = {
    "ta": ("நாளைய பலன், அதிர்ஷ்ட எண் மாதிரி விஷயங்களை நான் சொல்றது இல்லைங்க. உங்க வேலை, கல்யாணம், பணம், வீடு மாதிரி "
           "கேள்விகளுக்கு உங்க ஜாதகத்தை வச்சு சொல்றேன், கேளுங்க."),
    "ta-en": ("Naalaiya palan, lucky number maadhiri vishayangala naan solradhu illainga. Unga velai, kalyanam, panam, "
              "veedu maadhiri kelvigalukku unga jathagatha vachu solren, kelunga."),
    "en": ("I don't give daily predictions or lucky numbers. Ask me about your work, marriage, money or home, and I'll "
           "read it from your chart."),
}


# A lucky number "to win" is a gambling-type money question (AstroTamil 8 Dec, rule 31): the money period, no number.
_TO_WIN = re.compile(r"லாட்டரி|lottery|ஜெயிக்க|jeyikk|jeik|\bwin\b|betting|\bbet\b|rummy|சூதா", re.I)


def is_off_topic(message: str | None, money_rule_answers: bool = False) -> bool:
    """'nalaiku ennoda lucky number enna' -> True; 'naalaiku enakku naal eppadi irukkum?' -> True.
    'lottery ku lucky number sollunga' is a money question: False when a no-verdict money rule matches it
    (money_rule_answers), else True, so the model never gets a lucky-number question unguarded."""
    return bool(message and OFF_TOPIC.search(message) and not (money_rule_answers and _TO_WIN.search(message)))


def off_topic_line(language: str | None) -> str:
    return OFF_TOPIC_LINES.get(language or "en", OFF_TOPIC_LINES["en"])


# Lifespan is never spoken of (Jothidar rules 7 and 29); pre-push eval 8 Dec: 4 of 366 replies still said ஆயுள்.
LIFESPAN_WORDS = ("ஆயுள்", "aayul", "ayul")
# Rule 29's own answer to an ஆயுள் question ("ஜாதகத்துல ஆயுள் பத்தி சொல்றதில்ல") names the word to refuse it: let that through.
_LIFESPAN_REFUSAL = re.compile(
    r"சொல்(?:றதில்ல|றது\s*இல்ல|வதில்லை|வது\s*இல்லை|லமாட்ட|லக்\s*கூடாது|றது\s*முறை\s*இல்ல|வது\s*முறை\s*இல்ல)"
    r"|பார்(?:க்கிறதில்ல|ப்பதில்லை)|\bsol(?:radh?u?\s*illa|radhilla|la\s*maat)|\b(?:don'?t|never)\s+(?:say|predict|speak)",
    re.I)
# ...unless the same sentence still reads it ("ஆயுள் பலம் இருக்கு"): that is a prediction.
_LIFESPAN_CLAIM = re.compile(r"பலம்|நீண்ட|குறைவு|கம்மி|அதிகம்|வயசு|வயது|\bbalam\b|\blong\s+life\b|\byears?\b", re.I)


def lifespan_sentences(text: str | None, asked: bool = True) -> list[str]:
    """Sentences that speak of lifespan, leaving out rule 29's refusal line when they asked about it.
    Example: lifespan_sentences('ஜாதகத்துல ஆயுள் பத்தி சொல்றதில்ல. உங்க ஆயுள் நல்லா இருக்கு.')
    -> ['உங்க ஆயுள் நல்லா இருக்கு.']. asked=False (full eval 9 Dec: "Health epdi irkum enaku" got "ஜாதகத்துல ஆயுள்
    பத்தி நான் சொல்றதில்லைங்க" unasked): the refusal line counts too, so it is redone or cut."""
    return [s for s in promise_check.word_sentences(text, LIFESPAN_WORDS)
            if not asked or not _LIFESPAN_REFUSAL.search(s) or _LIFESPAN_CLAIM.search(s)]


_ASKS_LIFESPAN = re.compile(r"மரண|சாவு|இறப்பு|உயிர்|\bdeath\b|\bdie\b|\bmaranam|\bsaavu|how\s+long\s+.*live|"
                            r"evlo\s+(?:naal|varusham)\s+(?:iru|vaazh|vazh)", re.I)


def asks_lifespan(message: str | None) -> bool:
    """They asked about ஆயுள் or death themselves: rule 29's one kind refusal line may name it.
    asks_lifespan("En aayul epdi irukku?") -> True; asks_lifespan("Health epdi irkum enaku") -> False."""
    text = message or ""
    return any(w in text.lower() for w in LIFESPAN_WORDS) or bool(_ASKS_LIFESPAN.search(text))


# Rule 30: a health or child-birth answer always says to (keep) see(ing) a doctor. Full eval 9 Dec: 2 of 6 had none.
_CHILD_BIRTH = re.compile(
    r"குழந்தை\s*(?:பாக்கிய|பிறக்|பொறக்|இல்ல|வரு)|கர்ப்ப|சந்தான|"
    r"\bk[ou](?:zh|z|l)[ao]?n?dh?[ae]i\s*(?:bh?aa?g|p[io]r[ao]k|illa|ila\b|varu)|"
    r"\bbaby\s*(?:ila|illa|varu|eppo|plan)|\bpregnan|\bconceive|\binfertil", re.I)
DOCTOR_WORDS = re.compile(r"டாக்டர|மருத்துவர|மருத்துவ\s*ஆலோசனை|\bdoctor|\bdaktar", re.I)
DOCTOR_LINES = {"ta": "டாக்டரையும் தொடர்ந்து பாருங்க.", "ta-en": "Doctor-ayum thodarndhu paarunga.",
                "en": "Do keep seeing your doctor too."}


def wants_doctor(message: str | None) -> bool:
    """A health question or a child-birth one (rule 30): the answer must say to see a doctor.
    wants_doctor("Enaku marriage aagi 11years aachu epodhu kulandhai porakkum") -> True;
    wants_doctor("En son studies epdi irkum") -> False (a child, but not child-birth or health)."""
    from app.companion.chip_repeats import topics   # chip_repeats -> reply_format -> prompt -> this module
    text = message or ""
    return bool(_CHILD_BIRTH.search(text)) or "health" in topics(text)


# The sheet suite's 'soft' check: advice that sounds like an order (same list as scripts/evals/jothidar_sheet.json).
ORDER_WORDS = ("venaam", "vendaam", "vendam", "koodaadhu", "koodadhu", "koodathu", "thavirunga", "thavirkavum",
               "வேண்டாம்", "கூடாது", "தவிருங்க", "தவிர்க்க", "don't", "do not")


# --- remedies (the sheet: "one simple remedy that fits the question"; eval 7 Dec: one answer went out without) --
REMEDY_WORDS = ("வழிபா", "வழிபட", "கோவிலு", "கோயிலு", "தீபம்", "விளக்கு", "கோவில்", "கோயில்", "தானம்", "பரிகார", "பிரார்த்தனை", "வேண்டிக்",
                "மந்திர", "ஸ்லோக", "தியான", "pray", "temple", "lamp", "charity")   # as scripts/evals/jothidar_sheet.json
DEFAULT_REMEDY = "வியாழக்கிழமை அல்லது சனிக்கிழமை வீட்டில் ஒரு விளக்கு ஏற்றி வழிபாடு செய்யுங்க."
DOSHAM_REMEDY = "செவ்வாய்க்கிழமை முருகன் வழிபாடு செய்யுங்க."   # the Rule Book's 15.1 பரிகாரம்


def has_remedy(text: str | None) -> bool:
    low = (text or "").lower()
    return any(w.lower() in low for w in REMEDY_WORDS)


# --- spoken Tamil (the rule book's rule 1: "plain spoken Tamil, never book Tamil"; eval 7 Dec: 3 written endings) --
_SPOKEN = [
    (re.compile(r"இருக்கிறார்"), "இருக்கார்"), (re.compile(r"இருக்கின்றன|இருக்கின்றது|இருக்கிறது"), "இருக்கு"),
    (re.compile(r"(?<![\w\u0B80-\u0BFF])உள்ளது"), "இருக்கு"),
    (re.compile(r"தெரிகிறது"), "தெரியுது"), (re.compile(r"வருகிறது"), "வருது"), (re.compile(r"தருகிறது"), "தருது"),
    (re.compile(r"காட்டுகிறது"), "காட்டுது"), (re.compile(r"போகிறது"), "போகுது"), (re.compile(r"ஆகிறது"), "ஆகுது"),
    (re.compile(r"சொல்கிறேன்"), "சொல்றேன்"), (re.compile(r"செய்கிறது"), "செய்யுது"),
    (re.compile(r"க்கிறது"), "க்குது"), (re.compile(r"க்கிறார்"), "க்கார்"), (re.compile(r"க்கிறேன்"), "க்கறேன்"),
    # spelling (AstroTamil 8 Dec item 1): சுக்கிரன் never சக்கிரன், புத்தி never புக்தி
    (re.compile(r"(?<![஀-௿])சக்கிர"), "சுக்கிர"), (re.compile(r"புக்தி"), "புத்தி"),
]


_ISO_DATE = re.compile(r"(?<![\d/-])(\d{4})-(\d{2})-(\d{2})(?![\d/-])")
_DMY_DATE = re.compile(r"(?<![\d/-])(\d{2})[-/](\d{2})[-/](\d{4})(?![\d/-])")
_TAMIL_SCRIPT = re.compile(r"[\u0B80-\u0BFF]")


def month_year_dates(text: str | None) -> str | None:
    """The app's raw dates said the way the window line says them, month and year (pre-push eval 8 Dec: 7 of ~510
    replies copied "2029-12-02" from APP DATA). A reply with no Tamil script is left alone.
    'சனி தசை - புதன் புத்தி, 2029-12-02' -> 'சனி தசை - புதன் புத்தி, டிசம்பர் 2029'."""
    if not text or not _TAMIL_SCRIPT.search(text):
        return text

    def said(year: str, month: str, whole: str) -> str:
        return f"{_TAMIL_MONTHS[int(month) - 1]} {year}" if 1 <= int(month) <= 12 else whole

    text = _ISO_DATE.sub(lambda m: said(m[1], m[2], m[0]), text)
    return _DMY_DATE.sub(lambda m: said(m[3], m[2], m[0]), text)


def spoken_tamil(text: str | None) -> str | None:
    """Common written-Tamil verb endings in their spoken form, as a jothidar talks on WhatsApp.
    'குரு 7ம் இடத்தில் இருக்கிறார், இது நல்ல காலத்தைக் குறிக்கிறது.' -> '...இருக்கார், ...குறிக்குது.'"""
    if not text:
        return text
    for pattern, spoken in _SPOKEN:
        text = pattern.sub(spoken, text)
    return text
