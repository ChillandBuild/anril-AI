"""What Anril tells the owner on WhatsApp, at the lowest cost.

    an alert rings the bell ──> enqueue() ──> waiting ──(every minute)──> send_due()
      the owner wrote in the last 24 hours: the alert itself, free-form ............ shown
      not in 24 hours: one paid template "Show me", the alerts are kept ............ nudged
      the owner taps it or writes anything: those alerts follow, free-form ......... shown

One customer makes one message a day, and a customer somebody already answered makes none."""
import asyncio
import logging
import os
import re
import uuid
from datetime import datetime, time, timedelta

from app.db.supabase import get_supabase
from app.owner_wa import links, send, templates
from app.owner_wa.actions import chats
from app.owner_wa.actions.base import Owner, Refused, acting_user
from app.owner_wa.send import Say
from app.services.reports_common import IST

logger = logging.getLogger(__name__)

ALERTS = "owner_wa_alerts"
# alert type -> which template may carry it. Anything not here stays in the bell.
KINDS = {
    "handover_new": "customer", "hot_lead_waiting": "customer",
    "order_new": "order", "shop_order": "order", "order_request": "order",
    "booking_new": "update", "booking_cancelled": "update", "booking_moved": "update", "quote_accepted": "update", "intake_paid": "update",
    "deal_double_payment": "update", "intake_double_payment": "update", "course_seat_free": "update",
    "stock_low": "update", "number_disconnected": "update", "feedback_unhappy": "update",
    "agent_replies_failing": "update",
}
# What a person must be allowed to see in the dashboard to get it here. Not listed: conversations.view.
ALERT_NEEDS = {"order_new": "deals.view", "shop_order": "deals.view", "order_request": "deals.view", "quote_accepted": "deals.view",
               "intake_paid": "deals.view", "deal_double_payment": "deals.view", "intake_double_payment": "deals.view",
               "booking_new": "bookings.view", "booking_cancelled": "bookings.view", "booking_moved": "bookings.view", "course_seat_free": "catalog.view",
               "stock_low": "catalog.view", "number_disconnected": "numbers.view"}
# Orders, money and a dead number go at once, day or night. Everything else waits for the morning.
URGENT = {"order_new", "shop_order", "order_request", "quote_accepted", "intake_paid", "deal_double_payment", "intake_double_payment",
          "number_disconnected", "agent_replies_failing"}
NIGHT_FROM, MORNING = 21, 8                     # Indian time
NUDGE_GAP = timedelta(hours=3)                  # between two paid messages, unless it is urgent
NUDGES_A_DAY = 8
KEEP = timedelta(hours=24)                      # older than this it is old news: the bell still has it
TRIES = 6                                       # WhatsApp refused it this often: give up, the bell still has it
STUCK = timedelta(minutes=5)                    # a restart in the middle of sending left it behind
HELD = "waiting for a free moment"              # ready, but a paid message now would be too much
TIDY_DAYS = 90
_TAG = re.compile(r"\s*\[(?:lead_id|handover_id|[a-z_]+_id):[^\]]*\]")
_HANDOVER = re.compile(r"\[handover_id:([0-9a-zA-Z-]+)\]")
_IDS = (("lead", re.compile(r"[?&]lead=([0-9a-f-]{36})")), ("deal", re.compile(r"/orders/([0-9a-f-]{36})")),
        ("booking", re.compile(r"[?&]booking=([0-9a-f-]{36})")), ("request", re.compile(r"[?&]request=([0-9a-f-]{36})")))


def _subject(alert_type: str, message: str, url: str | None) -> str:
    """What the alert is about: the same subject is told once a day. A customer who asks for a person a second
    time is a new handover, so that is told again."""
    for kind, pattern in _IDS:
        found = pattern.search(url or "")
        if found:
            if kind != "lead":
                return f"{kind}:{found.group(1)}:{alert_type}"
            handover = _HANDOVER.search(message or "") if alert_type == "handover_new" else None
            return f"lead:{found.group(1)}" + (f":{handover.group(1)}" if handover else "")
    return f"{alert_type}:{uuid.uuid4().hex}"       # nothing to tell two of these apart: never drop one


def _send_after(alert_type: str, now: datetime) -> datetime:
    local = now.astimezone(IST)
    if alert_type in URGENT or MORNING <= local.hour < NIGHT_FROM:
        return now
    day = local.date() + timedelta(days=1 if local.hour >= NIGHT_FROM else 0)
    return datetime.combine(day, time(MORNING), tzinfo=IST)


def enqueue(tenant_id: str, user_id: str, alert_type: str, title: str, message: str, url: str | None, *, db=None,
            now: datetime | None = None) -> bool:
    """Called right after a bell alert is saved for this person. Never raises, and costs nothing while off."""
    try:
        if alert_type not in KINDS or acting_user.get() == str(user_id):
            return False                            # they don't need telling what they just did here themselves
        link = links.active_for_user(tenant_id, user_id, db)
        if not link:
            return False
        db, now = db or get_supabase(), now or links.now_utc()
        if not Owner(db, tenant_id, user_id).can(ALERT_NEEDS.get(alert_type, "conversations.view")):
            return False                            # the bell may still show it; WhatsApp follows their role
        text, day = _TAG.sub("", message or "").strip(), now.astimezone(IST).date().isoformat()
        subject = _subject(alert_type, message, url)
        if alert_type == "hot_lead_waiting" and subject.startswith("lead:") and (
                db.table(ALERTS).select("id").eq("link_id", link["id"]).eq("day", day).like("subject", f"{subject}%")
                .limit(1).execute().data):
            return False                            # they already know this customer is waiting
        made = db.table(ALERTS).upsert({
            "tenant_id": tenant_id, "link_id": link["id"], "alert_type": alert_type, "url": url,
            "subject": subject, "day": day,
            "title": title[:200], "body": text[:600], "status": "waiting",
            "send_after": _send_after(alert_type, now).isoformat(),
        }, on_conflict="link_id,subject,day", ignore_duplicates=True).execute()
        return bool(made.data)
    except Exception as e:
        logger.warning("owner_wa: alert %s not queued for %s: %s", alert_type, tenant_id, type(e).__name__)
        return False


def reopen(db, link_id: str) -> None:
    """The owner wrote, so what one template announced, or was held back to save one, can now go for free."""
    now = links.now_utc().isoformat()
    db.table(ALERTS).update({"status": "waiting", "send_after": now}).eq("link_id", link_id).eq("status", "nudged").execute()
    db.table(ALERTS).update({"why": None, "send_after": now}).eq("link_id", link_id).eq("status", "waiting").eq("why", HELD).execute()


def _take(db, rows: list[dict], to: str) -> list[dict]:
    """Claimed in one step, so the every-minute job and a tap on "Show me" never both send the same alert."""
    if not rows:
        return []
    got = (db.table(ALERTS).update({"status": to, "sent_at": links.now_utc().isoformat()})
           .in_("id", [r["id"] for r in rows]).eq("status", "waiting").execute().data or [])
    return sorted(got, key=lambda r: str(r["created_at"]))


def _mark(db, rows: list[dict], status: str, why: str | None = None, **more) -> None:
    if rows:
        db.table(ALERTS).update({"status": status, "why": why, **more}).in_("id", [r["id"] for r in rows]).execute()


def _refused(db, rows: list[dict], now: datetime, minutes: int) -> None:
    """Not delivered: try again a little later, but not for ever."""
    for tries in {int(r.get("tries") or 0) + 1 for r in rows}:
        same = [r for r in rows if int(r.get("tries") or 0) + 1 == tries]
        if tries >= TRIES:
            _mark(db, same, "skipped", "WhatsApp refused it", tries=tries)
        else:
            _mark(db, same, "waiting", "WhatsApp refused it, trying again", tries=tries,
                  send_after=(now + timedelta(minutes=minutes)).isoformat())


def _hold(db, rows: list[dict], until: datetime) -> None:
    """Ready, but not now. Set aside, so they are not read again every minute ahead of other owners' alerts."""
    _mark(db, rows, "waiting", HELD, send_after=until.isoformat())


def _lead_id(row: dict) -> str | None:
    return row["subject"].split(":")[1] if row["subject"].startswith("lead:") else None


def _still_needed(o: Owner, row: dict) -> bool:
    lead_id = _lead_id(row)
    if not lead_id:
        return True
    if row["alert_type"] == "handover_new" and not chats.pending(o, lead_id):
        return False
    answered = (o.db.table("messages").select("id").eq("tenant_id", o.tenant_id).eq("lead_id", lead_id)
                .eq("direction", "outbound").eq("is_ai_generated", False).gt("created_at", row["created_at"])
                .limit(1).execute().data)
    return not answered


# ── the words ─────────────────────────────────────────────────────────────────

def _open_link(url: str | None) -> str:
    base = (os.environ.get("FRONTEND_URL") or "https://www.anrilaitech.com").rstrip("/")
    return f"\n{base}{url}" if url and url.startswith("/") else ""


def _says(o: Owner, rows: list[dict]) -> list[Say]:
    """One message for the customers and one for the rest, however many there are."""
    people = list({_lead_id(r): r for r in rows if _lead_id(r)}.values())      # one row each: WhatsApp refuses a repeat
    rest, says = [r for r in rows if not _lead_id(r)], []
    if len(people) == 1:
        try:
            says.append(chats.chat_card(o, _lead_id(people[0])))
            says[0].text = f"🔔 {'A hot customer is waiting' if people[0]['alert_type'] == 'hot_lead_waiting' else 'A customer needs you'}\n{says[0].text}"
        except Refused:
            pass                                    # deleted since
    elif people:
        shown = []
        for row in people[-10:]:
            try:
                lead = chats.get_lead(o, _lead_id(row))
            except Refused:
                continue
            shown.append((f"ow:chat:{lead['id']}", chats.lead_label(lead), f"waiting since {chats.ago(row['created_at'])}"))
        if shown:
            says.append(Say(f"🔔 {len(people)} customers need you.", rows=shown, rows_button="See who"))
    if len(rest) == 1:
        row = rest[0]
        deal = re.match(r"deal:([0-9a-f-]{36}):order_new$", row["subject"])
        request = re.match(r"request:([0-9a-f-]{36}):order_request$", row["subject"])
        if not o.can("deals.manage"):
            deal = request = None                   # they may see it, not act on it: no buttons
        told = ("\n*Mark ready* also tells the customer." if deal
                else "\n*Accept* lets the customer pay; *Decline* tells them." if request else "")
        buttons = ([(f"ow:go:order_ready:{deal.group(1)}", "Mark ready")] if deal
                   else [(f"ow:go:accept_request:{request.group(1)}", "Accept"),
                         (f"ow:go:decline_request:{request.group(1)}", "Decline")] if request else [])
        says.append(Say(f"🔔 {row['title']}\n{row.get('body') or ''}{told}{_open_link(row.get('url'))}".strip(),
                        buttons=buttons))
    elif rest:
        lines = [f"• {r['title']}" + (f": {send.cut(r['body'], 120)}" if r.get("body") else "") for r in rest[-15:]]
        more = f"\n…and {len(rest) - 15} more in Anril." if len(rest) > 15 else ""
        says.append(Say(f"🔔 {len(rest)} updates\n" + "\n".join(lines) + more))
    return says


# ── sending ───────────────────────────────────────────────────────────────────

async def show_now(db, link: dict) -> list[Say]:
    """They tapped "Show me": everything kept for them, now."""
    def read() -> list[Say]:
        since = (links.now_utc() - KEEP).isoformat()
        rows = (db.table(ALERTS).select("*").eq("link_id", link["id"]).eq("status", "waiting").gte("created_at", since)
                .limit(200).execute().data or [])
        o = Owner(db, link["tenant_id"], link["user_id"])
        says = _says(o, [r for r in _take(db, rows, "shown") if _still_needed(o, r)])
        for what in says:
            what.kind = "alert"                         # may hold a customer's own words: the AI never reads it
        return says
    return await asyncio.to_thread(read)


async def send_due(db=None, now: datetime | None = None) -> dict:
    """The every-minute job."""
    db, now = db or get_supabase(), now or links.now_utc()

    def due() -> tuple[list[dict], dict[str, dict]]:
        db.table(ALERTS).update({"status": "waiting"}).eq("status", "sending").lt("sent_at", (now - STUCK).isoformat()).execute()
        rows = (db.table(ALERTS).select("*").eq("status", "waiting").lte("send_after", now.isoformat())
                .order("created_at").limit(300).execute().data or [])
        ids = list({r["link_id"] for r in rows})
        found = db.table(links.LINKS).select("*").in_("id", ids).eq("status", "active").execute().data or [] if ids else []
        return rows, {link["id"]: link for link in found}
    rows, by_id = await asyncio.to_thread(due)
    sent = 0
    for link_id in dict.fromkeys(r["link_id"] for r in rows):
        mine = [r for r in rows if r["link_id"] == link_id]
        try:
            sent += await _send_for(db, by_id.get(link_id), mine, now)
        except Exception:
            logger.exception("owner_wa: alerts for one owner failed")
    return {"sent": sent}


async def _send_for(db, link: dict | None, rows: list[dict], now: datetime) -> int:
    if not link or not await asyncio.to_thread(links.still_allowed, db, link):
        await asyncio.to_thread(_mark, db, rows, "skipped", "not connected")
        return 0
    o = Owner(db, link["tenant_id"], link["user_id"])
    needed = [r for r in rows if await asyncio.to_thread(_still_needed, o, r)]
    fresh = [r for r in needed if now - links.parse(r["created_at"]) < KEEP]
    kept = {r["id"] for r in fresh}
    await asyncio.to_thread(_mark, db, [r for r in rows if r["id"] not in kept], "skipped", "answered or too old")
    if not fresh:
        return 0
    if not await asyncio.to_thread(send.window_open, db, link):
        return await _nudge(db, link, fresh, now)
    count = 0
    for group in ([r for r in fresh if _lead_id(r)], [r for r in fresh if not _lead_id(r)]):
        # Customers and the rest are two messages, each with its own outcome: one refused never repeats the other.
        taken = await asyncio.to_thread(_take, db, group, "sending")
        ok = False
        try:
            says = await asyncio.to_thread(_says, o, taken)
            for what in says:
                ok = await send.say(db, link["wa_id"], what, tenant_id=link["tenant_id"], link_id=link["id"], kind="alert")
            ok = ok or not says                         # nothing left to say: the customer was deleted
        except Exception:
            logger.exception("owner_wa: alerts for one owner failed")
        if ok:
            await asyncio.to_thread(_mark, db, taken, "shown")
            count += len(says)
        else:
            await asyncio.to_thread(_refused, db, taken, now, 10)
    return count


async def _nudge(db, link: dict, rows: list[dict], now: datetime) -> int:
    """Outside the free 24 hours: one paid message for all of them, or none when one went a little while ago."""
    def recent() -> list[str]:
        midnight = datetime.combine(now.astimezone(IST).date(), time(0), tzinfo=IST)
        since = min(midnight, now - NUDGE_GAP).isoformat()
        got = (db.table(send.MESSAGES).select("created_at").eq("link_id", link["id"]).eq("kind", "template")
               .gte("created_at", since).order("created_at", desc=True).limit(NUDGES_A_DAY).execute().data or [])
        return [r["created_at"] for r in got]
    gone = await asyncio.to_thread(recent)
    urgent = [r for r in rows if r["alert_type"] in URGENT]
    today = datetime.combine(now.astimezone(IST).date(), time(0), tzinfo=IST)
    if len([g for g in gone if links.parse(g) >= today]) >= NUDGES_A_DAY:
        await asyncio.to_thread(_hold, db, rows, today + timedelta(days=1))
        return 0                                    # the owner's next message still brings them
    if gone and not urgent and now - links.parse(gone[0]) < NUDGE_GAP:
        await asyncio.to_thread(_hold, db, rows, links.parse(gone[0]) + NUDGE_GAP)
        return 0
    lead_row = (urgent or rows)[0]
    kind = KINDS[lead_row["alert_type"]]
    detail = lead_row["title"]
    if len(rows) > 1:
        detail, kind = f"{len(rows)} updates are waiting", "update" if len({KINDS[r['alert_type']] for r in rows}) > 1 else kind
    elif kind == "customer":
        o = Owner(db, link["tenant_id"], link["user_id"])
        detail = await asyncio.to_thread(lambda: chats.lead_label(chats.get_lead(o, _lead_id(lead_row)))) if _lead_id(lead_row) else detail
    if not await asyncio.to_thread(templates.approved, db, link["tenant_id"], kind):
        await asyncio.to_thread(_hold, db, rows, now + timedelta(minutes=30))
        return 0                                    # WhatsApp hasn't approved it: they wait for the owner to write
    taken = await asyncio.to_thread(_take, db, rows, "sending")
    if not taken:
        return 0
    try:
        from app.owner_wa.inbound import business_name
        name = await asyncio.to_thread(business_name, db, link["tenant_id"])
        ok = await templates.nudge(db, link, kind, name, detail)
    except Exception:
        logger.exception("owner_wa: a paid message failed")
        ok = False
    if ok:
        await asyncio.to_thread(_mark, db, taken, "nudged")
        return 1
    await asyncio.to_thread(_refused, db, taken, now, 30)
    return 0


def tidy(db=None) -> None:
    """Nightly: these tables hold customers' names and words, so they are not kept for ever. What was changed
    stays in the activity log."""
    db, now = db or get_supabase(), links.now_utc()
    old = (now - timedelta(days=TIDY_DAYS)).isoformat()
    for table in (send.MESSAGES, ALERTS, "owner_wa_actions"):
        db.table(table).delete().lt("created_at", old).execute()
    db.table(links.CODES).delete().lt("expires_at", (now - timedelta(days=1)).isoformat()).execute()
