"""Per-person life facts and contradiction tracking across chat turns. Pure logic, no I/O.

Live chats sometimes contradict themselves within minutes ("when will I marry" -> "my husband" ->
"married 11 years"). Code tracks stated and assumed facts on companion_end_users.chat_facts. A flip is told
once, in code's first bubble, and the answer carries on (AstroTamil 9 Dec, point 5: don't stop to ask).
"""
import copy
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

FACTS = ("marital_status", "children", "earlier_marriage_ended", "work")
VALUES = {
    "marital_status": ("unmarried", "married"),
    "children": ("none", "has_children"),
    "earlier_marriage_ended": ("yes",),
    "work": ("job", "business"),
}
MAX_QUOTE = 120


@dataclass(frozen=True)
class Fact:
    name: str        # one of FACTS
    value: str       # one of VALUES[name]
    quote: str       # the person's own words, max 120 chars
    how: str         # "stated" ("I'm married 11 years") or "assumed" ("when will I marry")


@dataclass(frozen=True)
class Clash:
    """A fact that flipped against what the person said before, told to them once (clash_line)."""
    fact: str        # marital_status, children or work
    old: str
    new: str
    old_at: str      # when the old value was said (ISO time)
    new_how: str     # "stated" ("I'm married") or "assumed" (from a question: "kuzhandhai eppo?")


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
        value = item.get("value")
        if name not in FACTS or not isinstance(value, str) or value not in VALUES[name]:
            continue
        quote = " ".join(str(item.get("quote") or "").split())[:MAX_QUOTE]
        how = item.get("how") if item.get("how") in ("stated", "assumed") else "assumed"
        out.append(Fact(name=name, value=value, quote=quote, how=how))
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
        if not isinstance(existing, dict) or not existing.get("value"):
            out[fact.name] = entry
            continue
        if existing["value"] == fact.value:
            continue   # same value keeps the older quote ("first child then second child" is no clash)
        if (clash is None and fact.name != "earlier_marriage_ended"
                and _pair(fact.name, existing["value"], fact.value) not in (out.get("told") or [])):
            clash = Clash(fact=fact.name, old=existing["value"], new=fact.value,
                          old_at=str(existing.get("at") or ""), new_how=fact.how)
        if not (existing.get("how") == "stated" and fact.how == "assumed"):
            out[fact.name] = entry
    return out, clash


def mark_told(record: dict, clash: Clash) -> dict:
    """A copy of `record` that remembers this clash was shown, so the pair is never told again. Called only when
    code's bubble really went out (review 9 Dec: a fixed code line or a crisis turn must not use the one telling up)."""
    told = list(record.get("told") or [])
    pair = _pair(clash.fact, clash.old, clash.new)
    return {**record, "told": told if pair in told else [*told, pair]}


_FENCE = str.maketrans("[]", "()")

# The client's own four endings (AstroTamil 9 Dec, point 5), first one not yet used in this chat. ta-en and en: ours.
CLASH_ENDINGS = {
    "ta": ("ரெண்டும் கொஞ்சம் மாறுபடுது, ஒரு தடவை சரிபாருங்க.",
           "இதுல ஏதாவது மாறியிருந்தா ஒரு தடவை பாத்துக்கோங்க.",
           "ஏதோ மாறுபாடு தெரியுது, ஒரு தடவை செக் பண்ணிக்கோங்க.",
           "முன்னாடி சொன்னதும் இப்போ கேக்கறதும் கொஞ்சம் வேற மாதிரி இருக்கு, ஒரு தடவை பாருங்க."),
    "ta-en": ("Rendum konjam maarupaduthu, oru thadava sari paarunga.",
              "Idhula edhavadhu maariyirundha oru thadava paathukonga.",
              "Edho maarupaadu theriyudhu, oru thadava check pannikonga.",
              "Munnaadi sonnadhum ippo kekkuradhum konjam vera maadhiri irukku, oru thadava paarunga."),
    "en": ("The two differ a little, please check once.",
           "If something here has changed, please take a look once.",
           "I see a small difference, please check it once.",
           "What you said earlier and what you ask now look a little different, please take a look."),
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


def about(fact: str, message: str | None) -> bool:
    """The message talks about this fact's subject: about("work", "Veedu vaanga?") -> False."""
    pattern = _ABOUT.get(fact)
    return bool(pattern and pattern.search(message or ""))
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


def clash_line(language: str | None, clash: Clash, used_endings: list[str], today: date, message: str,
               zone: ZoneInfo | None = None) -> tuple[str, str]:
    """Code's first bubble for a clash, and the ending it used (kept so the next clash in the chat gets another).
    No time of day, no moral comment. Unknown language -> 'en'.
    clash_line("ta", Clash("marital_status", "unmarried", "married", "2026-12-03T10:00", "assumed"), [], 9 Dec,
    "Kuzhandhai eppo?") -> ("டிசம்பர் 3 அன்னைக்கு கல்யாணம் ஆகலைன்னு சொல்லியிருந்தீங்க, இப்போ குழந்தை பத்தி
    கேக்கறீங்க. ரெண்டும் கொஞ்சம் மாறுபடுது, ஒரு தடவை சரிபாருங்க.", "ரெண்டும் …")."""
    lang = language if language in CLASH_ENDINGS else "en"
    endings = CLASH_ENDINGS[lang]

    def last_use(ending: str) -> int:
        return max((n for n, used in enumerate(used_endings or ()) if used == ending), default=-1)
    ending = min(endings, key=lambda e: (last_use(e), endings.index(e)))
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
    return line, ending


def record_block(facts: dict, *, charts: str | None, safety: str,
                 bot_said: list[str], code: str | None, clash: bool = False) -> str:
    """Format the per-turn CHAT RECORD block placed directly above the user message.
    Why: putting verified chat facts, a clash code already told, safety locks and prior code actions right
    before the message keeps the model grounded without adding a new call. Empty -> ''.
    Example: record_block({}, charts='own chart only (no partner chart)', safety='', bot_said=[], code=None)
    -> '[CHAT RECORD ...]\\nCHARTS: own chart only (no partner chart)\\n[END CHAT RECORD]'."""
    lines: list[str] = []
    person_parts: list[str] = []
    for name in FACTS:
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
