"""One journey message per customer per India day (docs/plans/group6-journey-safety.md, B; migration 414).

journey_runs claims the customer's day just before a step is sent and gives it back when the message never left.
The claim is a row whose primary key is (business, customer, India date), so of two workers at the same moment
only one gets it. First come keeps the day: a message is never held back because a better journey might be due
later; priority only decides between runs found due in the same sweep (process_due sorts them).
"""
import logging
from datetime import datetime, timedelta

from app.services import followup_clock as fc
from app.services.message_hours import IST

logger = logging.getLogger(__name__)

TABLE = "journey_days"
LEASE = timedelta(minutes=15)   # the same step's own claim this old with no History row: its worker died, take it over

BUSY = "busy"                   # this very step is being sent by another worker right now
SAME_JOURNEY, OTHER_JOURNEY = "journey_day_same", "journey_day"


def _day(now: datetime) -> str:
    return now.astimezone(IST).date().isoformat()


def _mine(db, run: dict, k: int, now: datetime, q):
    return (q.eq("tenant_id", str(run["tenant_id"])).eq("lead_id", str(run["lead_id"])).eq("day", _day(now))
            .eq("run_id", str(run["id"])).eq("step_index", k))


def claim(db, run: dict, k: int, now: datetime) -> str | None:
    """None = the day is this step's, send it. Else BUSY, or why it has to wait for tomorrow."""
    row = {"tenant_id": str(run["tenant_id"]), "lead_id": str(run["lead_id"]), "day": _day(now),
           "run_id": str(run["id"]), "step_index": k, "claimed_at": now.isoformat()}
    try:
        db.table(TABLE).insert(row).execute()
        return None
    except Exception as e:  # noqa: BLE001
        if not fc._is_duplicate(e):
            raise
    rows = (db.table(TABLE).select("run_id, step_index, claimed_at").eq("tenant_id", row["tenant_id"])
            .eq("lead_id", row["lead_id"]).eq("day", row["day"]).limit(1).execute().data or [])
    if not rows:                 # given back just now: the next sweep tries again
        return BUSY
    has = rows[0]
    if str(has["run_id"]) != row["run_id"]:
        return OTHER_JOURNEY
    if int(has["step_index"]) != k:
        return SAME_JOURNEY
    since = fc._ts(has.get("claimed_at"))
    if since and now - since < LEASE:
        return BUSY
    taken = (_mine(db, run, k, now, db.table(TABLE).update({"claimed_at": row["claimed_at"]}))
             .eq("claimed_at", has.get("claimed_at")).execute().data)
    return None if taken else BUSY


def taken_by(db, run: dict, now: datetime) -> str | None:
    """Whose message has the customer's day already (OTHER_JOURNEY / SAME_JOURNEY), or None. Takes nothing."""
    rows = (db.table(TABLE).select("run_id").eq("tenant_id", str(run["tenant_id"])).eq("lead_id", str(run["lead_id"]))
            .eq("day", _day(now)).limit(1).execute().data or [])
    if not rows:
        return None
    return SAME_JOURNEY if str(rows[0]["run_id"]) == str(run["id"]) else OTHER_JOURNEY


def give_back(db, run: dict, k: int, now: datetime) -> None:
    """The message never left. Never raises: at worst the customer's other journeys wait until tomorrow."""
    try:
        _mine(db, run, k, now, db.table(TABLE).delete()).execute()
    except Exception:  # noqa: BLE001
        logger.exception("journeys: could not give back the day of run %s", run.get("id"))
