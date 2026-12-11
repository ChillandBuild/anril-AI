"""v9.2 #157 "Nobody has replied": tell the owner when a chat was handed to a person and 15 minutes later
no teammate has written back.

Runs every 5 minutes (queue task handover-stale-alert). One alert per handover: stale_alerted_at is set first,
with a condition ("still null"), and only the run that wins that update sends the alert, so an overlap or a
re-run can never alert twice. A handover that gets a reply or is resolved is left alone. Old never-alerted ones are
caught up too, but one sweep sends at most one alert per business (the rest are counted in it).
send_daily_handover_reminders adds one grouped reminder per business per day at 10:00 IST. The alert goes through the normal alerts system
(app_notifications + web push), so the owner's alert on/off choices apply."""
import json
import logging
from datetime import datetime, timedelta, timezone

from app.db.supabase import get_supabase
from app.services.deal_engine import parse_time
from app.services.notification_config import DEFAULT_REMINDER_HOUR, reminder_hour
from app.services.reports_common import chunks, paged

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=15)
# Only a chat handed over recently moves to the backup ("nobody replied in 15 minutes"). An old one caught up
# after an outage or a deploy stays where it is and is only counted in the owner's alert.
BACKUP_WITHIN = timedelta(hours=2)
_query_failed_logged = False
ALERT_TYPE = "handover_unanswered"
_BATCH = 200


def _team_replied(db, tenant_id: str, lead_id: str, since: str) -> bool:
    """A teammate (not the AI, not an automatic message) wrote in this chat after the handover opened."""
    rows = (db.table("messages").select("id").eq("tenant_id", tenant_id).eq("lead_id", lead_id)
            .eq("direction", "outbound").not_.is_("sent_by_user_id", "null").gte("created_at", since)
            .limit(1).execute().data) or []
    return bool(rows)


def _owner_ids(db, tenant_id: str) -> list[str]:
    rows = (db.table("tenant_users").select("user_id").eq("tenant_id", tenant_id).eq("role", "owner").execute().data) or []
    return [r["user_id"] for r in rows if r.get("user_id")]


def _plural(n: int, unit: str) -> str:
    return f"{n} {unit}{'s' if n != 1 else ''}"


def _age_text(opened_at: str | None, now: datetime, days_from_hours: int = 48) -> str:
    """"12 minutes", "5 hours", "3 days": whole days once `days_from_hours` have passed."""
    opened = parse_time(opened_at)
    if opened is None:
        return "a while"
    minutes = max(0, int((now - opened).total_seconds() // 60))
    if minutes < 60:
        return _plural(minutes, "minute")
    hours = minutes // 60
    return _plural(hours, "hour") if hours < days_from_hours else _plural(hours // 24, "day")


def _notify_owners(db, tenant_id: str, title: str, message: str, push_url: str, ignore_quiet: bool = False) -> bool:
    """Tell every owner of the business; True when there was at least one to tell."""
    from app.services.notify import notify_user
    owners = _owner_ids(db, tenant_id)
    for uid in owners:
        notify_user(tenant_id, uid, ALERT_TYPE, title, message, db=db, push_url=push_url, ignore_quiet=ignore_quiet)
    return bool(owners)


def _lead_name(db, tenant_id: str, lead_id: str) -> str:
    try:
        lead = (db.table("leads").select("name").eq("id", lead_id).eq("tenant_id", tenant_id).limit(1).execute().data) or []
        return ((lead[0].get("name") or "").strip() if lead else "") or "A customer"
    except Exception:  # noqa: BLE001
        return "A customer"


def sweep_stale_handovers(now: datetime | None = None, db=None) -> int:
    """Returns how many owner alerts were sent this run (at most one per business)."""
    db = db or get_supabase()
    now = now or datetime.now(timezone.utc)
    newest_open = (now - STALE_AFTER).isoformat()
    global _query_failed_logged
    try:
        rows = (db.table("chat_handovers").select("id,tenant_id,lead_id,opened_at,assigned_to")
                .eq("status", "pending").is_("stale_alerted_at", "null")
                .lte("opened_at", newest_open)
                .order("opened_at").limit(_BATCH).execute().data) or []
    except Exception as e:  # noqa: BLE001  most likely migration 332 (stale_alerted_at) is not applied yet
        if not _query_failed_logged:
            _query_failed_logged = True
            logger.warning("handover stale sweep skipped: query failed (%s). Is migration 332 applied?", type(e).__name__)
        return 0
    _query_failed_logged = False
    won_by_tenant: dict[str, list[dict]] = {}
    for h in rows:  # oldest first, so each list starts with the longest-waiting chat
        try:
            if _team_replied(db, h["tenant_id"], h["lead_id"], h["opened_at"]):
                continue  # answered: no alert
            won = (db.table("chat_handovers").update({"stale_alerted_at": now.isoformat()})
                   .eq("id", h["id"]).eq("status", "pending").is_("stale_alerted_at", "null").execute().data) or []
            if not won:
                continue  # another run took it, or it was resolved a moment ago
            opened = parse_time(h.get("opened_at"))
            if opened and now - opened <= BACKUP_WITHIN:
                _pass_to_backup(db, h)
            won_by_tenant.setdefault(h["tenant_id"], []).append(h)
        except Exception as e:  # noqa: BLE001  one bad row must not stop the rest
            logger.warning("handover stale alert failed for %s: %s", h.get("id"), e)
    alerted = 0
    for tenant_id, claimed in won_by_tenant.items():
        try:
            alerted += _alert_owner(db, tenant_id, claimed, now)
        except Exception as e:  # noqa: BLE001
            logger.warning("handover stale alert failed for tenant %s: %s", tenant_id, e)
    return alerted


def _alert_owner(db, tenant_id: str, claimed: list[dict], now: datetime) -> int:
    """One notification per business per sweep: the oldest chat is named, any others are counted."""
    oldest = claimed[0]
    who = _lead_name(db, tenant_id, oldest["lead_id"])
    age = _age_text(oldest["opened_at"], now)
    if len(claimed) == 1:
        message = f"{who} was handed to your team {age} ago and nobody has replied."
    else:
        message = (f"{len(claimed)} chats were handed to your team and nobody has replied. "
                   f"The oldest is {who}, waiting {age}.")
    return int(_notify_owners(db, tenant_id, "Nobody has replied yet", message,
                              f"/dashboard/conversations?lead={oldest['lead_id']}"))


# Each business picks its reminder hour (Settings > Notifications, notification_config.handover_reminder_hour;
# default 10, or Off). The 5-minute task tries in the first quarter of every hour only (3 runs: one worker
# missing a run still sends), so the reads don't repeat all hour.
REMINDER_TRY_MINUTES = 15
REMINDER_URL = "/dashboard/conversations?view=needs_you"


def _reminder_hours(db) -> dict[str, int | None]:
    """Each business's saved reminder hour (None = Off), from every saved notification_config, page by page."""
    out: dict[str, int | None] = {}
    for row in paged(lambda: db.table("app_settings").select("tenant_id,value").eq("key", "notification_config"),
                     "tenant_id"):
        try:
            cfg = json.loads(row.get("value") or "{}")
        except (TypeError, ValueError):
            cfg = {}
        out[row["tenant_id"]] = reminder_hour(cfg)
    return out


def _pending_handovers(db, tenant_ids: list[str] | None) -> list[dict]:
    """Waiting chats, oldest first: the whole fleet page by page (tenant_ids None), or only these businesses."""
    def query():
        return db.table("chat_handovers").select("id,tenant_id,lead_id,opened_at").eq("status", "pending")
    if tenant_ids is None:
        return paged(query, ("opened_at", "id"))
    out: list[dict] = []
    for ids in chunks(tenant_ids):
        out += paged(lambda: query().in_("tenant_id", ids), ("opened_at", "id"))
    return out


def send_daily_handover_reminders(now: datetime | None = None, db=None) -> int:
    """One grouped reminder per business per India day while chats still wait for a person, in the hour the
    business picked. The claim is the insert into handover_reminders (on conflict do nothing): only the worker whose
    insert returned a row sends. Handovers are never closed here. Returns how many businesses were told."""
    from app.services.after_hours import IST
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(IST)
    if local.minute >= REMINDER_TRY_MINUTES:
        return 0
    db = db or get_supabase()
    today = local.date().isoformat()
    try:
        hours = _reminder_hours(db)  # only businesses that saved alert settings; the rest use the default
        due_by_choice = [t for t, h in hours.items() if h == local.hour]
        if local.hour != DEFAULT_REMINDER_HOUR and not due_by_choice:
            return 0  # nobody's hour: read no chats
        done = {r["tenant_id"] for r in (db.table("handover_reminders").select("tenant_id")
                                         .eq("sent_on", today).execute().data or [])}
        pending = [h for h in _pending_handovers(db, None if local.hour == DEFAULT_REMINDER_HOUR else due_by_choice)
                   if h["tenant_id"] not in done and hours.get(h["tenant_id"], DEFAULT_REMINDER_HOUR) == local.hour]
        if not pending:
            return 0
        leads: dict[str, dict] = {}
        for ids in chunks(list({h["lead_id"] for h in pending})):
            for l in (db.table("leads").select("id,name,deleted_at,blocked_at").in_("id", ids).execute().data or []):
                leads[l["id"]] = l
    except Exception as e:  # noqa: BLE001
        logger.warning("daily handover reminder skipped: query failed (%s)", type(e).__name__)
        return 0
    waiting: dict[str, list[dict]] = {}
    for h in pending:  # oldest first
        lead = leads.get(h["lead_id"])
        if lead and not lead.get("deleted_at") and not lead.get("blocked_at"):
            waiting.setdefault(h["tenant_id"], []).append({**h, "name": (lead.get("name") or "").strip()})
    told = 0
    for tenant_id, items in waiting.items():
        try:
            claimed = (db.table("handover_reminders")
                       .upsert({"tenant_id": tenant_id, "sent_on": today, "waiting": len(items)},
                               on_conflict="tenant_id,sent_on", ignore_duplicates=True).execute().data) or []
            if not claimed:
                continue  # another worker took today's reminder
            n, oldest = len(items), items[0]
            head = "1 chat is still waiting for a person." if n == 1 else f"{n} chats are still waiting for a person."
            age = _age_text(oldest["opened_at"], now, days_from_hours=24)
            message = f"{head} The oldest is {oldest['name'] or 'A customer'}, waiting {age}."
            # The owner picked this hour, so it comes through even in quiet hours.
            told += _notify_owners(db, tenant_id, "Chats are waiting for a person", message, REMINDER_URL,
                                   ignore_quiet=True)
        except Exception as e:  # noqa: BLE001  one business must not stop the rest
            logger.warning("daily handover reminder failed for %s: %s", tenant_id, e)
    return told


def _pass_to_backup(db, h: dict) -> bool:
    """Replies & handover "then <backup> if no reply in 15 min": a handover still with the named person
    moves to the backup, who gets told. Runs once per handover (inside the stale claim). Never raises."""
    try:
        from app.services.assignment import get_inbox_config
        cfg = get_inbox_config(h["tenant_id"])
        first, backup = cfg.get("handover_to"), cfg.get("backup_to")
        if not backup or backup == first or not h.get("assigned_to") or h.get("assigned_to") != first:
            return False
        db.table("chat_handovers").update({"assigned_to": backup}).eq("id", h["id"])             .eq("tenant_id", h["tenant_id"]).eq("status", "pending").execute()
        from app.services.notify import _caller_user_ids_by_ids, notify_user
        for uid in _caller_user_ids_by_ids(db, h["tenant_id"], [backup]):
            notify_user(h["tenant_id"], uid, "handover_new", "A chat passed to you",
                        "Nobody replied in 15 minutes, so this chat is now yours.",
                        db=db, push_url=f"/dashboard/conversations?lead={h['lead_id']}")
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("handover backup failed for %s: %s", h.get("id"), e)
        return False
