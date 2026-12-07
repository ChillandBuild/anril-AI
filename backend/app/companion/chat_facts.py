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
            conflict = Conflict(
                fact=oc["fact"],
                old=oc["old"],
                new=oc["new"],
                old_quote=oc.get("old_quote", ""),
                new_quote=oc.get("new_quote", ""),
                sensitive=False,
            )
            return out, conflict

    conflict: Conflict | None = None
    for fact in remaining:
        # Rule 4: asking about a second marriage while married (without a known ended marriage) is sensitive.
        if (
            fact.name == "earlier_marriage_ended"
            and fact.value == "yes"
            and (out.get("marital_status") or {}).get("value") == "married"
            and (out.get("earlier_marriage_ended") or {}).get("value") != "yes"
        ):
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
