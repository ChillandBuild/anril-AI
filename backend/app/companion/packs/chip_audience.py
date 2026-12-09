"""Which suggestion chips a chat shows: each chip has an audience, shown only when the person's known status fits.

Code reads the chip's own words (Tamil script, Tanglish, English) when the client gave no tag. A chip about a
remedy, gemstone or muhurtham is never shown as a suggestion.
"""
import re

AUDIENCES = ("all", "unmarried", "married", "has_children", "working", "business")

_FLAGS = re.IGNORECASE

# Order matters: has_children before married/unmarried (பிள்ளைக்கு கல்யாணம் contains கல்யாணம்).
_RULES: tuple[tuple[str, re.Pattern], ...] = (
    ("has_children", re.compile(
        r"(பிள்ளை.*(கல்யாண|திருமண|படிப்பு)|(கல்யாண|திருமண|படிப்பு).*பிள்ளை"
        r"|(pillai|pillaikku|pillaigal|son|daughter|child|children|kids?)\W.*"
        r"(marriage|wedding|kalyanam|kalyana|thirumanam|stud(y|ies)|education|padippu)"
        r"|(marriage|wedding|kalyanam|thirumanam|stud(y|ies)|education)\W.*(my )?(son|daughter|children|kids?))",
        _FLAGS)),
    ("married", re.compile(
        r"((திருமண|கல்யாண)\s*வாழ்க்கை|(married|marriage)\s*life|kalyana\s*vaa?zh?kk?ai|குழந்தை|கணவன்|மனைவி|kuzhandhai|kulandhai|kuzhanthai|kulanthai|baby|pregnan"
        r"|husband|wife|spouse)", _FLAGS)),
    ("unmarried", re.compile(
        r"(கல்யாண|திருமண|வரன்|பொருத்த|காதல்|kalyan|thirumana|marriage|\bmatch|porutham|\bvaran\b"
        r"|matrimon|love marriage)", _FLAGS)),
    ("working", re.compile(
        r"(வேலை\s*மாற|சம்பள|மேலதிகாரி|அங்கீகாரம்|velai\s*maar|promotion|salary|\bhike\b|\btransfer"
        r"|job change|change (of )?job|\bboss\b|appraisal|recognition)", _FLAGS)),
    ("business", re.compile(r"(வியாபார|viyabar|vyapar|\bbusiness)", _FLAGS)),
)

BLOCKED = re.compile(
    r"(remed(y|ies)|pari[gh]?[ah]?ram|பரிகார|gem\s?stone|ரத்தின|கல்\s*அணி|muhurt?ham|முகூர்த்த"
    r"|(pooja|puja|பூஜை)\s*(booking|புக்கிங்))", _FLAGS)


def status_of(facts: dict | None) -> set[str]:
    """What the chat facts say about the person, e.g. {"marital_status": {"value": "married"}} -> {"married"}."""
    out: set[str] = set()
    if not isinstance(facts, dict):
        return out

    def val(key: str) -> str:
        item = facts.get(key)
        v = item.get("value") if isinstance(item, dict) else None
        return v.strip().lower() if isinstance(v, str) else ""

    if val("marital_status") in ("unmarried", "married"):
        out.add(val("marital_status"))
    if val("children") == "has_children":
        out.add("has_children")
    work = val("work")
    if work == "job":
        out.add("working")
    elif work == "business":
        out.add("business")
    return out


def audience_of(text: str) -> str:
    """Code's own reading of a chip's words: "கல்யாணம் எப்போ?" -> "unmarried", "பணம் சேருமா?" -> "all"."""
    for audience, pattern in _RULES:
        if pattern.search(text or ""):
            return audience
    return "all"


def fits(text: str, tag: str | None, status: set[str]) -> bool:
    """True when the chip may be shown: fits("கல்யாணம் எப்போ?", None, {"unmarried"}) -> True."""
    if BLOCKED.search(text or ""):
        return False
    audience = tag if tag in AUDIENCES and tag != "all" else audience_of(text)   # unknown tag: code's reading
    if audience == "all":
        return True
    return audience in status
