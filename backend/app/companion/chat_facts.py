"""Per-person life facts and contradiction tracking across chat turns. Pure logic, no I/O.

Live chats sometimes contradict themselves within minutes ("when will I marry" -> "my husband" ->
"married 11 years"). Code tracks stated and assumed facts on companion_end_users.chat_facts, holds
an open conflict until the person answers, and surfaces sensitive shifts without guessing.
"""
import copy
from dataclasses import dataclass
from datetime import datetime

FACTS = ("marital_status", "children", "earlier_marriage_ended")
VALUES = {
    "marital_status": ("unmarried", "married"),
    "children": ("none", "has_children"),
    "earlier_marriage_ended": ("yes",),
}
MAX_QUOTE = 120


@dataclass(frozen=True)
class Fact:
    name: str        # one of FACTS
    value: str       # one of VALUES[name]
    quote: str       # the person's own words, max 120 chars
    how: str         # "stated" ("I'm married 11 years") or "assumed" ("when will I marry")


@dataclass(frozen=True)
class Conflict:
    fact: str
    old: str
    new: str
    old_quote: str
    new_quote: str
    sensitive: bool  # True for an earlier_marriage_ended "yes" against marital_status "married"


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


def merge(record: dict, found: list[Fact], now: datetime) -> tuple[dict, Conflict | None]:
    """Merge newly extracted facts into `record`, returning `(new_record, conflict_to_ask)`.
    Why: an unexpected flip (unmarried -> married) pauses predictions until the person clarifies, while
    ignoring one clarify question lets the latest statement win with an assumed_note.
    Example: merge({}, [Fact("marital_status", "unmarried", "when will I marry", "assumed")], now)
    -> ({"marital_status": {"value": "unmarried", ...}}, None)."""
    out = copy.deepcopy(record or {})
    now_iso = now.isoformat()
    oc = out.get("open_conflict")
    remaining = found
    pending: Conflict | None = None

    if isinstance(oc, dict):
        answer = next((f for f in found if f.name == oc.get("fact")), None)
        if answer is not None:
            # Rule 2: person answered the open conflict; record the winning fact and close it.
            out[answer.name] = {"value": answer.value, "quote": answer.quote, "at": now_iso, "how": answer.how}
            out.pop("open_conflict", None)
            remaining = [f for f in found if f.name != oc.get("fact")]
        elif oc.get("asked"):
            # Rule 3: asked already and ignored; adopt the newer value once with an assumed_note.
            fact_name = oc["fact"]
            out[fact_name] = {
                "value": oc["new"],
                "quote": oc.get("new_quote", ""),
                "at": now_iso,
                "how": oc.get("new_how", "assumed"),
            }
            out.pop("open_conflict", None)
            out["assumed_note"] = f"{fact_name}={oc['new']}"
        else:
            # Still open and not asked yet: keep asking about it, but don't lose the message's other facts.
            pending = Conflict(
                fact=oc["fact"],
                old=oc["old"],
                new=oc["new"],
                old_quote=oc.get("old_quote", ""),
                new_quote=oc.get("new_quote", ""),
                sensitive=False,
            )
            remaining = [f for f in found if f.name != oc.get("fact")]

    conflict: Conflict | None = pending
    for fact in remaining:
        # Rule 4: asking about a second marriage while married (without a known ended marriage) is sensitive.
        if (
            fact.name == "earlier_marriage_ended"
            and fact.value == "yes"
            and (out.get("marital_status") or {}).get("value") == "married"
            and (out.get("earlier_marriage_ended") or {}).get("value") != "yes"
        ):
            # Saved, so the care reply comes once: the next message (a widow explaining, say) reaches the model.
            out[fact.name] = {"value": fact.value, "quote": fact.quote, "at": now_iso, "how": fact.how}
            return out, Conflict(
                fact="earlier_marriage_ended",
                old="married",
                new="yes",
                old_quote=(out["marital_status"].get("quote") or ""),
                new_quote=fact.quote,
                sensitive=True,
            )
        existing = out.get(fact.name)
        if not isinstance(existing, dict):
            out[fact.name] = {"value": fact.value, "quote": fact.quote, "at": now_iso, "how": fact.how}
        elif existing.get("value") == fact.value:
            continue   # same value keeps the older quote
        elif "open_conflict" not in out:
            out["open_conflict"] = {
                "fact": fact.name,
                "old": existing["value"],
                "new": fact.value,
                "old_quote": existing.get("quote", ""),
                "new_quote": fact.quote,
                "at": now_iso,
                "asked": False,
                "new_how": fact.how,
            }
            conflict = Conflict(
                fact=fact.name,
                old=existing["value"],
                new=fact.value,
                old_quote=existing.get("quote", ""),
                new_quote=fact.quote,
                sensitive=False,
            )
    return out, conflict


def resolved_from(old_record: dict, new_record: dict) -> tuple[str, str] | None:
    """If an open conflict closed between `old_record` and `new_record`, return `(fact, losing_value)`.
    Why: saved predictions built on the losing assumption must be withdrawn.
    Example: open conflict unmarried->married resolved to married -> ('marital_status', 'unmarried')."""
    oc = (old_record or {}).get("open_conflict")
    if not isinstance(oc, dict) or "open_conflict" in (new_record or {}):
        return None
    fact = oc.get("fact")
    winner = ((new_record or {}).get(fact) or {}).get("value") if fact else None
    if winner == oc.get("new"):
        return (fact, oc["old"])
    if winner == oc.get("old"):
        return (fact, oc["new"])
    return None


def mark_asked(record: dict) -> dict:
    """Return a copy of `record` with `open_conflict.asked = True` after the bot asked to clarify.
    Example: mark_asked({'open_conflict': {'fact': 'marital_status', 'asked': False}}) -> asked=True."""
    out = copy.deepcopy(record or {})
    if isinstance(out.get("open_conflict"), dict):
        out["open_conflict"]["asked"] = True
    return out


_FENCE = str.maketrans("[]", "()")
CLARIFY_QUOTE_MAX = 60

CLARIFY_LINES = {
    "ta": ('நீங்க முன்னாடி "{old}"ன்னு சொன்னீங்க, இப்போ "{new}"ன்னு சொல்றீங்க. '
           "இதுல எது சரி? இல்ல குடும்பத்துல வேற யாருக்காவது கேக்குறீங்களா? சொன்னீங்கன்னா சரியா பார்த்து சொல்றேன்."),
    "ta-en": ('Neenga munnaadi "{old}"nu sonneenga, ippo "{new}"nu solreenga. '
              "Idhula edhu sari? Illa kudumbathula vera yaarukkaavadhu kekkureengala? Sonneengana sariyaa paathu solren."),
    "en": ('Earlier you said "{old}", and now "{new}". Which one is right? '
           "Or are you asking for someone else in the family? Tell me and I'll read it properly."),
}

CARE_LINES = {
    "ta": ("நீங்க கல்யாணம் ஆனவர்னு முன்னாடி சொன்னீங்க. இப்போ இரண்டாவது கல்யாணம் பத்தி கேக்குறீங்க. "
           "ஏதாவது கஷ்டமான சூழல்ல இருக்கீங்களா? உங்களுக்கு விருப்பமிருந்தா சொல்லுங்க, நான் கேட்கிறேன்."),
    "ta-en": ("Neenga kalyanam aanavar nu munnaadi sonneenga. Ippo second marriage pathi kekkureenga. "
              "Edhavadhu kashtamaana soozhal la irukeengala? Virupam irundha sollunga, naan kekkuren."),
    "en": ("You told me earlier that you're married. Now you're asking about a second marriage. "
           "Are you going through something hard? Tell me if you'd like to, I'm listening."),
}


def clarify_line(language: str | None, old_quote: str, new_quote: str) -> str:
    """Clarifying question quoting both conflicting statements (each cut to 60 chars); unknown language -> 'en'.
    Example: clarify_line('en', 'when will I marry', 'my husband')
    -> 'Earlier you said \"when will I marry\", and now \"my husband\"...'"""
    template = CLARIFY_LINES.get(language or "en", CLARIFY_LINES["en"])
    return template.format(old=(old_quote or "")[:CLARIFY_QUOTE_MAX], new=(new_quote or "")[:CLARIFY_QUOTE_MAX])


def care_line(language: str | None) -> str:
    """Empathetic response when a married person asks about a second marriage; unknown language -> 'en'.
    Example: care_line('xx') -> CARE_LINES['en']."""
    return CARE_LINES.get(language or "en", CARE_LINES["en"])


def record_block(facts: dict, *, charts: str | None, safety: str,
                 bot_said: list[str], code: str | None) -> str:
    """Format the per-turn CHAT RECORD block placed directly above the user message.
    Why: putting verified chat facts, open questions, safety locks and prior code actions right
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
    oc = (facts or {}).get("open_conflict")
    if person_parts:
        lines.append("PERSON: " + " · ".join(person_parts))
        if not isinstance(oc, dict):   # full eval 9 Dec: married + no child read as a clash ("இதுல எது சரிங்க?")
            lines.append("NO QUESTION: these facts fit together. Answer with them; don't ask which is true.")
    if isinstance(oc, dict):
        old_q = str(oc.get("old_quote") or "").translate(_FENCE)
        new_q = str(oc.get("new_quote") or "").translate(_FENCE)
        lines.append(
            f'OPEN QUESTION: they said "{old_q}" and later "{new_q}". Ask which is true before any prediction on this.'
        )
    if (facts or {}).get("assumed_note"):
        lines.append(f"ASSUMED: you are going with {facts['assumed_note']}; say so in one short line.")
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
