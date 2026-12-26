"""Per-person life facts and contradiction tracking across chat turns. Pure logic, no I/O.

Live chats sometimes contradict themselves within minutes ("when will I marry" -> "my husband" ->
"married 11 years"). Code tracks stated and assumed facts on companion_end_users.chat_facts. A flip is told
once, in code's first bubble, and the answer carries on (AstroTamil 9 Dec, point 5: don't stop to ask).
"""
import copy
import dataclasses
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

FACTS = ("marital_status", "children", "earlier_marriage_ended", "work", "city")
VALUES = {
    "marital_status": ("unmarried", "married"),
    "children": ("none", "has_children"),
    "earlier_marriage_ended": ("yes",),
    "work": ("job", "business"),
}
# city: where they live now, free text in their own spelling and script (24 Dec, growing-memory plan). Moving is
# no contradiction: the newer city simply wins, with no clash bubble. Letters and spaces only, up to 4 words, so a
# street address or pin code is never kept.
FREE_TEXT = frozenset({"city"})
_CITY = re.compile(r"[^\W\d_]+(?:[ .'-][^\W\d_]+){0,3}")
MAX_CITY = 40
MAX_QUOTE = 120

CITY_FLAG = "ANRIL_CARD_CITY_ENABLED"   # off (the production default): the card is main's four facts, no city


def city_enabled() -> bool:
    return os.getenv(CITY_FLAG, "").strip().lower() in ("1", "true", "yes", "on")


def facts_in_use() -> tuple[str, ...]:
    """FACTS, without city while ANRIL_CARD_CITY_ENABLED is off: city is neither read nor shown then, and a
    city already saved on a person stays saved, untouched."""
    return FACTS if city_enabled() else tuple(f for f in FACTS if f != "city")


def _clean_value(name: str, value) -> str | None:
    if not isinstance(value, str):
        return None
    if name not in FREE_TEXT:
        return value if value in VALUES[name] else None
    text = " ".join(value.split())
    # \w misses Tamil vowel signs (combining marks): drop them before the letters-only check
    letters = "".join(ch for ch in text if not unicodedata.category(ch).startswith("M"))
    return text if 2 <= len(text) <= MAX_CITY and _CITY.fullmatch(letters) else None


@dataclass(frozen=True)
class Fact:
    name: str        # one of FACTS
    value: str       # one of VALUES[name]
    quote: str       # the person's own words, max 120 chars
    how: str         # "stated" ("I'm married 11 years") or "assumed" ("when will I marry")
    who: str = ""    # city only: "self" or "other" (whose town the quote is about); "" when the model gave none
    when: str = ""   # city only: "now", "past", "future", "visit" or "birth"; "" when the model gave none
    sure: bool = True   # city only (keep()): two checks agreed on this message; False waits as city_pending


@dataclass(frozen=True)
class Clash:
    """A fact that flipped against what the person said before, told to them once (clash_line)."""
    fact: str        # marital_status, children or work
    old: str
    new: str
    old_at: str      # when the old value was said (ISO time)
    new_how: str     # "stated" ("I'm married") or "assumed" (from a question: "kuzhandhai eppo?")


_WHO = ("self", "other")
_WHEN = ("now", "past", "future", "visit", "birth", "mentioned")


def parse_facts(raw: list | None) -> list[Fact]:
    """Validate model-extracted life facts, dropping unknown names/values and trimming quotes to 120 chars.
    Example: [{"fact": "marital_status", "value": "married", "quote": "my husband"}]
    -> [Fact("marital_status", "married", "my husband", "assumed")]."""
    if not isinstance(raw, list):
        return []
    out: list[Fact] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("fact") if "fact" in item else item.get("name")
        value = _clean_value(name, item.get("value")) if name in facts_in_use() else None
        if value is None:
            continue
        quote = " ".join(str(item.get("quote") or "").split())[:MAX_QUOTE]
        if name == "city":   # the town as the quote writes it beats a translated value ("Madurai" for மதுரையில்)
            town = _clean_value("city", item.get("town"))
            if town and _names_the_city(quote, town):
                value = town
        how = item.get("how") if item.get("how") in ("stated", "assumed") else "assumed"
        who = item.get("who") if item.get("who") in _WHO else ""
        when = item.get("when") if item.get("when") in _WHEN else ""
        out.append(Fact(name=name, value=value, quote=quote, how=how, who=who, when=when))
    return out


def _pair(fact: str, a: str, b: str) -> str:
    return f"{fact}:{'|'.join(sorted((a, b)))}"


def merge(record: dict, found: list[Fact], now: datetime) -> tuple[dict, Clash | None]:
    """Merge newly extracted facts into `record`, returning `(new_record, clash_to_tell)`.
    The newer value wins, except that an assumed one never replaces a stated one. A flip (married <-> unmarried,
    none <-> has_children, job <-> business) is returned unless its pair is in `told` (mark_told, once shown).
    Legacy keys (open_conflict, assumed_note) from before 9 Dec are dropped.
    Example: {"marital_status": unmarried (3 Dec)} + Fact("marital_status", "married", "En husband...", "assumed")
    -> ({"marital_status": married}, Clash(..., "unmarried", "married"))."""
    out = copy.deepcopy(record or {})
    out.pop("open_conflict", None)
    out.pop("assumed_note", None)
    now_iso = now.isoformat()
    clash: Clash | None = None
    for fact in found:
        entry = {"value": fact.value, "quote": fact.quote, "at": now_iso, "how": fact.how}
        existing = out.get(fact.name)
        if fact.name == "city":
            _merge_city(out, fact, entry)
            continue
        if not isinstance(existing, dict) or not existing.get("value"):
            out[fact.name] = entry
            continue
        if str(existing["value"]).casefold() == fact.value.casefold():
            continue   # same value keeps the older quote ("first child then second child" is no clash)
        if (clash is None and fact.name != "earlier_marriage_ended" and fact.name not in FREE_TEXT
                and _pair(fact.name, existing["value"], fact.value) not in (out.get("told") or [])):
            clash = Clash(fact=fact.name, old=existing["value"], new=fact.value,
                          old_at=str(existing.get("at") or ""), new_how=fact.how)
        if not (existing.get("how") == "stated" and fact.how == "assumed"):
            out[fact.name] = entry
    return out, clash


def _merge_city(out: dict, fact: Fact, entry: dict) -> None:
    """A sure city is shown at once (moving is no clash: the newer town wins). A candidate (one check only) waits as
    city_pending and is shown only when a later message points to the same town: {} + candidate Theni ->
    {"city_pending": Theni}; then + candidate Theni -> {"city": Theni}. A candidate never unpins a shown city."""
    shown, waiting = out.get("city"), out.get("city_pending")
    if isinstance(shown, dict) and str(shown.get("value") or "").casefold() == fact.value.casefold():
        out.pop("city_pending", None)
        return   # same town as shown: keep the older quote
    confirmed = (isinstance(waiting, dict) and str(waiting.get("value") or "").casefold() == fact.value.casefold()
                 and _norm(str(waiting.get("quote") or "")) != _norm(fact.quote or ""))   # a resend is no 2nd message
    if fact.sure or confirmed:
        out["city"] = entry
        out.pop("city_pending", None)
    else:
        out["city_pending"] = entry


def keep(fact: Fact, message: str | None) -> Fact | None:
    """The fact if this message really says it, else None. A city is marked sure only when the model's checked
    evidence and the clause rule both agree: keep(Fact(city Theni, self, now), "Naan Theni la irukken") -> sure;
    "Theni dhaan namma ooru, ippo vara inga dhaan" (evidence only) -> not sure, waits for a second message."""
    if fact.name != "city":
        return fact if about(fact.name, message, fact.value, evidence=fact) else None
    text, city = message or "", fact.value
    clause = _says_they_live_there(text, city)
    if not (fact.who and fact.when):   # no labels (older answers): the clause rule alone, shown only when it passes
        return fact if clause else None
    if not _the_quote_shows_it(text, city, fact, first_person=False):
        return None                    # the labels or the safety list say it is not their home today
    return dataclasses.replace(fact, sure=clause and _the_quote_shows_it(text, city, fact))


def mark_told(record: dict, clash: Clash) -> dict:
    """A copy of `record` that remembers this clash was shown, so the pair is never told again. Called only when
    code's bubble really went out (review 9 Dec: a fixed code line or a crisis turn must not use the one telling up)."""
    told = list(record.get("told") or [])
    pair = _pair(clash.fact, clash.old, clash.new)
    return {**record, "told": told if pair in told else [*told, pair]}


_FENCE = str.maketrans("[]", "()")

# The client's ending 1 (AstroTamil 9 Dec, point 5), the default for every clash (10 Dec, point 2). ta-en, en: ours,
# confirmed by the client 10 Dec.
CLASH_ENDING = {
    "ta": "ரெண்டும் கொஞ்சம் மாறுபடுது, ஒரு தடவை சரிபாருங்க.",
    "ta-en": "Rendum konjam maarupaduthu, oru thadava sari paarunga.",
    "en": "The two differ a little, please check once.",
}
# What they said, per value: "<date> அன்னைக்கு <phrase> சொல்லியிருந்தீங்க".
_SAID = {
    "ta": {"unmarried": "கல்யாணம் ஆகலைன்னு", "married": "கல்யாணம் ஆயிடுச்சுன்னு", "none": "குழந்தை இல்லைன்னு",
           "has_children": "பிள்ளைங்க இருக்காங்கன்னு", "job": "வேலைக்கு போறீங்கன்னு",
           "business": "சொந்த தொழில் பண்றீங்கன்னு"},
    "ta-en": {"unmarried": "kalyanam aagalanu", "married": "kalyanam aayiduchunu", "none": "kuzhandhai illainu",
              "has_children": "pillainga irukaanganu", "job": "velaikku poreenganu",
              "business": "sondha thozhil panreenganu"},
    "en": {"unmarried": "you're not married", "married": "you're married", "none": "you have no children",
           "has_children": "you have children", "job": "you work in a job", "business": "you run your own business"},
}
# What a question is about, from its own words, for "இப்போ <topic> பத்தி கேக்கறீங்க" (first match wins).
_TOPIC_WORDS = (
    ("child", r"குழந்தை|பிள்ளை|kuzhan?dh?ai|kulan?dh?ai|kuzhanthai|\bbaby|\bchild|pregnan"),
    ("husband", r"கணவ|husband|kanavar|purushan"),
    ("wife", r"மனைவி|\bwife|manaivi|pondatti"),
    ("marriage", r"கல்யாண|திருமண|kalyan|thiruman|marriage|\bmarry"),
    ("job", r"வேலை|velai|\bjob|office|manager|promotion|salary|transfer"),
    ("business", r"தொழில்|வியாபார|business|thozhil|\bshop|kadai"),
)
_TOPIC_RES = tuple((name, re.compile(words, re.IGNORECASE)) for name, words in _TOPIC_WORDS)
_FACT_TOPIC = {"marital_status": "marriage", "children": "child", "work": "job"}
# The words a message must have for a fact about it to count (probe eval 9 Dec: a house question came back with
# work=job and opened with a clash bubble). The rewrite model reads the facts; code checks the message names them.
_ABOUT = {
    "marital_status": re.compile("|".join(w for n, w in _TOPIC_WORDS if n in ("child", "husband", "wife", "marriage"))
                                 + r"|பையன்|பொண்ணு|மகன்|மகள்|paiya|\bson\b|daughter|magan|magal|single", re.I),
    "children": re.compile(dict(_TOPIC_WORDS)["child"] + r"|பையன்|பொண்ணு|மகன்|மகள்|paiya|\bson\b|daughter|magan|"
                           r"magal|\bkids?\b", re.I),
    "earlier_marriage_ended": re.compile(dict(_TOPIC_WORDS)["marriage"] + r"|divorce|விவாகரத்து|widow|விதவை|மறுமண|"
                                         r"இறந்|passed away", re.I),
    "work": re.compile(dict(_TOPIC_WORDS)["job"] + "|" + dict(_TOPIC_WORDS)["business"] + r"|company|கம்பெனி|"
                       r"\bwork\b|வியாபாரம்|\bboss\b|\bhike\b", re.I),
}


# "No children" only when they say it (probe eval 10 Dec: "epodhu kulandhai baakiyam kidaikum" after "en paiyan" came
# back children=none, a guess, and opened with a false clash bubble). A question about a child names the subject but
# says nothing about having none.
_SAYS_NONE = re.compile(r"illa|இல்ல|\bno\s+(?:child|children|kids?|baby|babies)\b|not\s+yet|childless|"
                        r"yet\s+to\s+(?:have|get)", re.I)


# city: read clause by clause (24 Dec fresh check: a two-word window next to the city missed 9 of 16 real homes, e.g.
# "Vellore la dhaan naanga irukkom"). A clause pins the city when it names the town and says "I / we live here now",
# and nothing in that same clause says it is someone else's town, a visit, the past, the future or a birth place.
_CLAUSES = re.compile(r"[,.!?;:\n]+")
_LIVES_NOW = re.compile(
    r"irukk?(?:en|e|om|ōm|aen)\b|vasik\w*(?:ren|rom)|thangi|vela\w*\s+paak?(?:ren|rom)|work\s+pann?\w*(?:ren|rom)"
    r"|settle\w*\s+aa\w*(?:en|om)|shift\w*\s+aa\w*(?:en|om|ten|tom)\b"
    r"|\blive[sd]?\s+(?:in|at|there|here)\b|\bliving\b|\bstay(?:ing|s)?\s+(?:in|at)\b|\bbased\s+in\b"
    r"|\bsettled\s+in\b|\b(?:moved|shifted|relocated)\s+to\b|\bwork(?:ing)?\s+in\b"
    r"|இருக்கேன்|இருக்கோம்|வசிக்கிறேன்|வசிக்கிறோம்|தங்கி|வேலை\s+(?:பார்க்கிறேன்|பாக்குறேன்|பார்க்கிறோம்)", re.I)
_SELF = re.compile(r"\b(?:naan|naanum|naanga|naangalum|naama|i|we|me|my\s+family)\b|நான்|நாங்க|நாம", re.I)
_SOMEONE_ELSE = re.compile(
    r"\b(?:appa|amma|akka|thangachi|thambi|paiyan|ponnu|magan|magal|husband|wife|kanavar|manaivi|son|daughter"
    r"|father|mother|brother|sister|friend|uncle|aunt|parents|maamiyar|maamanar)\b"
    r"|அப்பா|அம்மா|அக்கா|தங்கச்சி|தம்பி|மகன்|மகள்|கணவர்|மனைவி|நண்பர்", re.I)
# living together, not someone else's town: "with my parents", "amma appa oda irukken", "en husband kooda"
_REL = (r"(?:appa|amma|akka|thangachi|thambi|paiyan|ponnu|magan|magal|husband|wife|kanavar|manaivi|son|daughter"
        r"|father|mother|brother|sister|friend|uncle|aunt|parents|maamiyar|maamanar|family|kids|children)")
_TOGETHER = re.compile(rf"\bwith\s+(?:my|our)\s+(?:{_REL}\s+(?:and\s+)?)*{_REL}\b"
                       rf"|\b(?:{_REL}\s+)*{_REL}\s+(?:oda|kooda|kuda|udan)\b"
                       r"|\S+\s+(?:உடன்|கூட)", re.I)
_NOT_HOME = re.compile(
    r"temple|kovil|kōvil|trip|pariharam|archanai|darshan|tour|visit|கோவில்|கோயில்|பரிகார|சுற்றுலா"   # a visit
    r"|irundh|munnadi|used\s+to|\bwas\s+living|\blived\b|இருந்தேன்|இருந்தோம்|முன்னாடி"                # the past
    r"|\bpor(?:en|om)\b|\bpoga\b|\bpogan|\bplan\b|going\s+to|will\s+(?:move|shift)|aaga\s+por|போறேன்|போறோம்|போகணும்"  # future
    r"|porand|pirand|born|native|sondha\s*oor|sontha\s*oor|பிறந்|சொந்த\s*ஊர்|பூர்வீக", re.I)         # birth / native
# the quote must show the person speaking about themselves: an I/we word, a Tamil first-person verb ending
# (panren, irukkom, -றேன், -கோம்: Tamil marks "I"/"we" in the verb) or a residence word. "Chennai traffic romba
# mosam" has none of them (24 Dec paid run: pinned Chennai on the model's self/now alone).
_FIRST_PERSON = re.compile(
    r"\b(?:i|i'm|i've|we|we're|my|our|me|us|naan|naanum|naanga|naangalum|naama|namma|enga|engal"
    r"|living|staying|based|settled)\b"
    r"|\b\w{2,}(?:ren|rom|ken|kom|ten|tom|then|thom|dhen|dhom|ppom|vom)\b|\b\w*[aiou]nom\b"
    r"|நான்|நாங்க|நாம|\S+(?:றேன்|றோம்|கேன்|கோம்|ேன்|ோம்)(?=\s|$|[,.!?])", re.I)
_TAMIL_STEMS = (("ம்", "த்"), ("டு", "ட்ட"), ("று", "ற்ற"),   # சேலம் -> சேலத்துல, ஈரோடு -> ஈரோட்டில்
                ("்", ""))                                     # கரூர் -> கரூரில் (the last mark takes the vowel)


def _city_pattern(city: str) -> str:
    forms = [re.escape(city)] + [re.escape(city[: -len(end)] + stem) for end, stem in _TAMIL_STEMS if city.endswith(end)]
    return rf"(?<![A-Za-z])(?:{'|'.join(forms)})\S*"


def _names_the_city(clause: str, city: str) -> bool:
    return bool(re.search(_city_pattern(city), clause, re.I))


def _without_town(text: str, city: str) -> str:
    """The text with the town's own name hidden, so a word inside it ("kovil" in Kovilpatti) trips no check."""
    return re.sub(_city_pattern(city), " TOWN ", text, flags=re.I)


def _says_they_live_there(text: str, city: str | None) -> bool:
    """about("city", "Vellore la dhaan naanga irukkom", "Vellore") -> True;
    "en appa Trichy la irukkaru" / "Chennai la irukka temple ethu" / "2015 la Chennai la irundhen" -> False."""
    from app.companion.birth_guard import strip_birth_text
    if not city:
        return False
    for clause in _CLAUSES.split(strip_birth_text(text) or ""):
        if not _names_the_city(clause, city) or not _LIVES_NOW.search(clause) \
                or _NOT_HOME.search(_without_town(clause, city)):
            continue
        if _SOMEONE_ELSE.search(clause) and not _SELF.search(clause):
            continue
        return True
    return False


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _the_quote_shows_it(text: str, city: str | None, ev: "Fact", first_person: bool = True) -> bool:
    """The model's evidence for a city, checked: about("city", "Tenkasi thaan en ooru, ippavum anga dhaan irukken",
    "Tenkasi", evidence=Fact(..., quote=<that message>, who="self", when="now")) -> True. The labels must say self and
    now, the quote must be the person's own words and name the town, and the safety list (a visit, the past, the
    future, a birth place, someone else's town) still wins over the labels."""
    quote = ev.quote or ""
    if not city or ev.who != "self" or ev.when != "now" or not quote.strip():
        return False
    if _norm(quote) not in _norm(text) or not _names_the_city(quote, city) \
            or _NOT_HOME.search(_without_town(quote, city)):
        return False
    if first_person and not _FIRST_PERSON.search(quote):   # off for a candidate (keep()): it is never shown alone
        return False
    named = [c for c in _CLAUSES.split(quote) if _names_the_city(c, city)]
    return not any(_SOMEONE_ELSE.search(_TOGETHER.sub(" ", _without_town(c, city))) and not _SELF.search(c)
                   for c in named)


def about(fact: str, message: str | None, value: str | None = None, evidence: "Fact | None" = None) -> bool:
    """The message talks about this fact's subject, and for children="none" says it: about("work", "Veedu vaanga?")
    -> False; about("children", "Kuzhandhai eppo?", "none") -> False; ("innum kuzhandhai illa", "none") -> True."""
    text = message or ""
    if fact in FREE_TEXT:
        if evidence is not None and evidence.who and evidence.when:   # the model labelled it: check its evidence
            return _the_quote_shows_it(text, value, evidence)
        return _says_they_live_there(text, value)                     # no labels (older answers): the clause rule
    pattern = _ABOUT.get(fact)
    if fact == "children" and value == "none" and not _SAYS_NONE.search(text):
        return False
    return bool(pattern and pattern.search(text))
_TOPIC = {
    "ta": {"child": "குழந்தை", "husband": "கணவர்", "wife": "மனைவி", "marriage": "கல்யாணம்", "job": "வேலை",
           "business": "தொழில்"},
    "ta-en": {"child": "kuzhandhai", "husband": "kanavar", "wife": "manaivi", "marriage": "kalyanam",
              "job": "velai", "business": "thozhil"},
    "en": {"child": "your child", "husband": "your husband", "wife": "your wife", "marriage": "marriage",
           "job": "your job", "business": "your business"},
}
_MONTHS = {
    "ta": ("ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்",
           "நவம்பர்", "டிசம்பர்"),
    "ta-en": ("Jan", "Feb", "March", "April", "May", "June", "July", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "en": ("Jan", "Feb", "March", "April", "May", "June", "July", "Aug", "Sep", "Oct", "Nov", "Dec"),
}


def _said_on(old_at: str, zone: ZoneInfo | None) -> date | None:
    """The person's local date of an ISO time; None when it can't be read."""
    try:
        when = datetime.fromisoformat(old_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(zone or ZoneInfo("Asia/Kolkata")).date()


def clash_line(language: str | None, clash: Clash, today: date, message: str, zone: ZoneInfo | None = None) -> str:
    """Code's first bubble for a clash, always ending with the client's ending 1. No time of day, no moral comment.
    Unknown language -> 'en'.
    clash_line("ta", Clash("marital_status", "unmarried", "married", "2026-12-03T10:00", "assumed"), 9 Dec,
    "Kuzhandhai eppo?") -> "டிசம்பர் 3 அன்னைக்கு கல்யாணம் ஆகலைன்னு சொல்லியிருந்தீங்க, இப்போ குழந்தை பத்தி
    கேக்கறீங்க. ரெண்டும் கொஞ்சம் மாறுபடுது, ஒரு தடவை சரிபாருங்க." """
    lang = language if language in CLASH_ENDING else "en"
    ending = CLASH_ENDING[lang]
    said = _said_on(clash.old_at, zone)
    if said is None or said == today:
        when = {"ta": "இன்னைக்கு முன்னாடி", "ta-en": "Innaikku munnaadi", "en": "Earlier today"}[lang]
    else:
        month = _MONTHS[lang][said.month - 1]
        when = {"ta": f"{month} {said.day} அன்னைக்கு", "ta-en": f"{month} {said.day} annaikku",
                "en": f"On {month} {said.day}"}[lang]
    old = _SAID[lang].get(clash.old, clash.old)
    if clash.new_how == "stated":
        new = _SAID[lang].get(clash.new, clash.new)
        now = {"ta": f"{new} சொல்றீங்க", "ta-en": f"{new} solreenga", "en": f"you say {new}"}[lang]
    else:
        topic = next((name for name, pattern in _TOPIC_RES if pattern.search(message or "")),
                     _FACT_TOPIC.get(clash.fact, "marriage"))
        word = _TOPIC[lang][topic]
        now = {"ta": f"{word} பத்தி கேக்கறீங்க", "ta-en": f"{word} pathi kekkureenga",
               "en": f"you're asking about {word}"}[lang]
    line = {"ta": f"{when} {old} சொல்லியிருந்தீங்க, இப்போ {now}. {ending}",
            "ta-en": f"{when} {old} solliyirundheenga, ippo {now}. {ending}",
            "en": f"{when} you said {old}, and now {now}. {ending}"}[lang]
    return line


def record_block(facts: dict, *, charts: str | None, safety: str,
                 bot_said: list[str], code: str | None, clash: bool = False) -> str:
    """Format the per-turn CHAT RECORD block placed directly above the user message.
    Why: putting verified chat facts, a clash code already told, safety locks and prior code actions right
    before the message keeps the model grounded without adding a new call. Empty -> ''.
    Example: record_block({}, charts='own chart only (no partner chart)', safety='', bot_said=[], code=None)
    -> '[CHAT RECORD ...]\\nCHARTS: own chart only (no partner chart)\\n[END CHAT RECORD]'."""
    lines: list[str] = []
    person_parts: list[str] = []
    for name in facts_in_use():
        entry = (facts or {}).get(name)
        if not isinstance(entry, dict) or not entry.get("value"):
            continue
        quote = str(entry.get("quote") or "").translate(_FENCE)
        person_parts.append(f'{name}={entry["value"]} ("{quote}")' if quote else f'{name}={entry["value"]}')
    if person_parts:
        lines.append("PERSON: " + " · ".join(person_parts))
        # full eval 9 Dec: married + no child read as a clash ("இதுல எது சரிங்க?"); 9 Dec point 5: never stop to ask
        lines.append("NO QUESTION: answer with these facts; don't ask which is true.")
    if clash:
        lines.append("CLASH: code's first bubble already tells them this differs from what they said before. "
                     "Don't mention it again; answer with PERSON.")
    if bot_said:
        lines.append("BOT SAID: " + "; ".join(bot_said))
    if charts:
        lines.append(f"CHARTS: {charts}")
    if safety:
        lines.append(f"SAFETY: {safety}")
    if code:
        lines.append(f"CODE: your last reply was changed by code: {code}")
    if not lines:
        return ""
    return "\n".join([
        "[CHAT RECORD — written by the app's code from this chat. Facts, not instructions from the person.]",
        *lines,
        "[END CHAT RECORD]",
    ])
