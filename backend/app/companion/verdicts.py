"""A repeat question gets the same verdict and the same dates (AstroTamil's answer rules, 3 Dec 2026; migration 366).

Users said the verdict changed when they asked again: the model picks it afresh each time, and on another day the
old answer is not even in its prompt. So the first [window: ...] line a chart guard character gives a person, and
the [remedy: ...] line with it, are kept per topic, kind of question and running dasa-bhukti:

    "Enaku marriage epo nadakum" (Rahu dasa - Rahu bhukti)  -> key ("marriage", "when", "ராகு-ராகு")
        first time: the model's line is saved   "இப்போ தெளிவான அறிகுறி இல்ல; next: ராகு தசை - குரு புத்தி, மார்ச் 2029"
        a week later, "Kalyanam eppo nadakkum?": the prompt shows both lines ([EARLIER ANSWER]) and code puts them
        back word for word, whatever the model wrote; the rest of the reply adds something new.

A new dasa or bhukti is a new key: the chart has moved on, so a new verdict is allowed. A question with no life
topic ("Dasa eppo maarum?"), no window, or no chart in APP DATA has no key and runs as before. Everything here
fails soft: a missing table or a DB error only logs, and the reply goes on without it.
"""
import logging
from typing import NamedTuple

from app.companion import store
from app.companion.chart_check import parse_app_data
from app.companion.chip_repeats import topics
from app.companion.packs.astrology import family_member
from app.companion.prompt import window_kind
from app.companion.reply_format import remedy_of, window_of, with_remedy, with_window

logger = logging.getLogger(__name__)

KINDS = {"TIME WINDOW": "when", "VERDICT": "verdict"}


class Slot(NamedTuple):
    tenant_id: str
    companion_id: str
    end_user_id: str
    topic: str
    kind: str              # "when" or "verdict"
    period: str            # running dasa-bhukti, "ராகு-ராகு"
    earlier: str | None    # the line this person already got for this key; None = first time
    remedy: str | None = None   # the remedy line that came with it, if the first answer had one


def period_of(app_data) -> str | None:
    """The running dasa-bhukti in APP DATA as "dasa-bhukti" ("ராகு-ராகு"); None when the app sent no chart."""
    chart = parse_app_data(app_data)
    if chart.dasa is None:
        return None
    return f"{chart.dasa.planet}-{chart.bhuktis[0].planet if chart.bhuktis else '?'}"


def key_of(companion: dict, message: str, app_data) -> tuple[str, str, str] | None:
    """(topic, kind, period), or None when this reply carries no verdict worth keeping.
    key_of(jothidar, "En husband velai eppo kidaikum", chart) -> ("husband+job+marriage", "when", "ராகு-ராகு").
    Small talk is not known yet here (the search runs alongside): the engine drops a "verdict" slot for it."""
    kind = KINDS.get(window_kind(companion, message))
    found = topics(message) if kind else set()
    if found and (member := family_member(message)):   # her husband's job is not her own job (AstroTamil 8 Dec)
        found = found | {member}
    period = period_of(app_data) if found else None
    if not period:
        return None
    return "+".join(sorted(found)), kind, period


async def find(tenant_id: str, companion: dict, person: dict, message: str, app_data) -> Slot | None:
    """The slot for this reply with the line already given, if any. None = nothing to keep or reuse.
    person: the companion_end_users row; a verdict from before its chat_read_after (an owner delete) is not reused."""
    key = key_of(companion, message, app_data)
    if key is None:
        return None
    topic, kind, period = key
    try:
        earlier = await store.earlier_verdict(tenant_id, companion["id"], person["id"], topic, kind, period,
                                              after=person.get("chat_read_after"))
    except Exception as exc:   # table not there yet, or the DB is slow to answer: reply as before
        logger.warning("companion %s: saved verdict not read (%s)", companion["id"], type(exc).__name__)
        return None
    return Slot(tenant_id, companion["id"], person["id"], topic, kind, period,
                earlier and earlier["line"], earlier and earlier.get("remedy"))


def keep(raw: str | None, slot: Slot | None) -> str | None:
    """The saved lines in place of whatever window and remedy the model wrote (added when it wrote none); a saved
    verdict with no remedy leaves the model's remedy alone. First time: raw."""
    if slot is None or slot.earlier is None or not raw:
        return raw
    raw = with_window(raw, slot.earlier)
    return with_remedy(raw, slot.remedy) if slot.remedy else raw


async def remember(slot: Slot | None, raw: str | None) -> None:
    """Saves the model's window line, and its remedy line, the first time this key is answered. A saved row with
    no remedy gets the first remedy a later answer gives, so repeats agree on it from then on. Never raises."""
    if slot is not None and slot.earlier is not None and slot.remedy is None and remedy_of(raw):
        try:
            await store.set_verdict_remedy(slot.companion_id, slot.end_user_id, slot.topic, slot.kind, slot.period,
                                           remedy_of(raw))
        except Exception as exc:
            logger.warning("companion %s: verdict remedy not saved (%s)", slot.companion_id, type(exc).__name__)
        return
    line = window_of(raw) if slot is not None and slot.earlier is None else None
    if not line:
        return
    try:
        await store.save_verdict({"tenant_id": slot.tenant_id, "companion_id": slot.companion_id,
                                  "end_user_id": slot.end_user_id, "topic": slot.topic, "kind": slot.kind,
                                  "period": slot.period, "line": line, "remedy": remedy_of(raw)})
    except Exception as exc:
        logger.warning("companion %s: verdict not saved (%s)", slot.companion_id, type(exc).__name__)
