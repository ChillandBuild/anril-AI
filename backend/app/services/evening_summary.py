"""v9.2 #26 Evening summary: one WhatsApp to the owner at 8 PM IST with today's chats, new customers, orders
and money. OFF by default. It goes out only through the approved template `anril_evening_summary`; until
WhatsApp approves it the job skips and the page says "Waiting for WhatsApp to approve".

The planner schedules send_evening_summaries(db) at 20:00 IST. A business gets at most one a day
(last_sent_on in its setting), so a re-run or retry never sends twice."""
import asyncio
import logging
import os

from app.services.number_jobs import sender_for
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from app.services.automation_store import (
    owner_phone, read_setting, settings_rows, template_status_of, write_setting,
)

logger = logging.getLogger(__name__)

SETTING_KEY = "evening_summary"
TEMPLATE_NAME = "anril_evening_summary"
TEMPLATE_BODY = (
    "Your day at {{1}}: {{2}} chats, {{3}} new customers, {{4}} orders. {{5}} Open Anril for the details."
)
TEMPLATE_EXAMPLES = ["Sri Stores", "24", "6", "3", "Money in today: ₹12,450."]
# v2: one line per part (Meta forbids newlines inside a {{n}}, so the line breaks live in the body). Used only for a
# business where v2 is APPROVED (WhatsApp refuses a body that ends on a {{n}}, hence the closing line).
# Every other business keeps the template above, exactly as before.
TEMPLATE_NAME_V2 = "anril_evening_summary_v2"
TEMPLATE_BODY_V2 = "Your day at {{1}}:\nChats: {{2}}\nMoney: {{3}}\nAlso today: {{4}}\nTomorrow: {{5}}\nOpen Anril for the details."
TEMPLATE_EXAMPLES_V2 = [
    "Sri Stores", "24 chats, 6 new customers", "₹12,450 in. Cash drawer matched",
    "3 orders · 2 items low on stock · 14 calls · ₹500 on ads", "3 bookings",
]
V2_BUTTONS = (("Open Home", "/dashboard"), ("See money", "/dashboard/analytics?tab=money"),
              ("Open stock", "/dashboard/catalog"))
V2_MAX_LEN = 200
UNREAD = "not available"   # v2: a chats or money part that could not be read (never printed as 0)
SEND_HOUR_IST = 20
IST = timezone(timedelta(hours=5, minutes=30))
_PAGE = 1000          # PostgREST returns at most 1000 rows a request, whatever .limit() says


def get_settings(db, tenant_id: str) -> dict:
    """The card's view. "sending" and the waiting note follow pick_template, i.e. what 8 PM would actually send:
    "new" (v2), "old", or None (nothing approved yet). With v2 approved it never says "Waiting"."""
    s = read_setting(db, tenant_id, SETTING_KEY)
    status = template_status_of(db, tenant_id, TEMPLATE_NAME)
    v2_status = template_status_of(db, tenant_id, TEMPLATE_NAME_V2)
    picked = pick_template(db, tenant_id)
    sending = None if not picked else ("new" if picked[0] == TEMPLATE_NAME_V2 else "old")
    waiting = sending is None and v2_status != "APPROVED"
    return {
        "on": bool(s.get("on")),
        "template_name": TEMPLATE_NAME,
        "template_status": status,
        "v2_status": v2_status,
        "sending": sending,
        "waiting_for_approval": waiting,
        "note": "Waiting for WhatsApp to approve" if waiting else None,
        "last_sent_on": s.get("last_sent_on"),
        "sends_at": "8 PM",
        "template_body": TEMPLATE_BODY,
    }


def save_on(db, tenant_id: str, on: bool) -> dict:
    s = read_setting(db, tenant_id, SETTING_KEY)
    s["on"] = bool(on)
    write_setting(db, tenant_id, SETTING_KEY, s)
    return get_settings(db, tenant_id)


def rupees_text(paise: int) -> str:
    """12345600 paise -> '1,23,456' (Indian digit grouping). Whole rupees when exact, two decimals when not
    (50 paise -> '0.50'), the same rule as the other money helpers."""
    paise = max(0, int(paise))
    n = paise // 100
    if paise % 100:
        return f"{_group(n)}.{paise % 100:02d}"
    return _group(n)


def _group(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


def _day_bounds(now: datetime) -> tuple[str, str]:
    from app.services.telecaller_performance import ist_day_bounds
    return ist_day_bounds(now)


def _paged(build) -> list[dict]:
    """Every row of a query, past the 1000-row API cap. build() returns a fresh query; pages are ordered by id
    so a page boundary never skips or repeats a row."""
    out: list[dict] = []
    while True:
        rows = build().order("id").range(len(out), len(out) + _PAGE - 1).execute().data or []
        out.extend(rows)
        if len(rows) < _PAGE:
            return out


def _count(query) -> int:
    return int(query.limit(1).execute().count or 0)


def build_summary(db, tenant_id: str, now: datetime | None = None, unread: int | None = 0) -> dict:
    """Today's (IST) numbers. A part that cannot be read is `unread` rather than stopping the message: 0 for the
    old template (as it always was), None for v2, whose lines leave that part out or say "not available"."""
    now = now or datetime.now(timezone.utc)
    start, end = _day_bounds(now)

    def safe(fn, default=unread):
        try:
            return fn()
        except Exception as e:
            logger.warning(f"evening summary: a part could not be read for {tenant_id}: {e}")
            return default

    def chats() -> int:
        rows = _paged(lambda: (
            db.table("messages").select("lead_id").eq("tenant_id", tenant_id).eq("direction", "inbound")
            .gte("created_at", start).lt("created_at", end)
        ))
        return len({r["lead_id"] for r in rows if r.get("lead_id")})

    def new_leads() -> int:
        return _count(db.table("leads").select("id", count="exact").eq("tenant_id", tenant_id)
                      .gte("created_at", start).lt("created_at", end))

    def orders() -> int:
        return _count(db.table("deals").select("id", count="exact").eq("tenant_id", tenant_id).eq("stage", "won")
                      .gte("won_at", start).lt("won_at", end))

    def money() -> int:
        """Payments in today less refunds given today (not failed), the same rule as Home's Money in."""
        paid = _paged(lambda: (
            db.table("deal_payments").select("amount_paise").eq("tenant_id", tenant_id)
            .gte("paid_at", start).lt("paid_at", end)
        ))
        refunded = _paged(lambda: (
            db.table("deal_refunds").select("amount_paise").eq("tenant_id", tenant_id).neq("status", "failed")
            .gte("created_at", start).lt("created_at", end)
        ))
        net = sum(int(r.get("amount_paise") or 0) for r in paid) - sum(int(r.get("amount_paise") or 0) for r in refunded)
        return max(0, net)

    return {"chats": safe(chats), "new_leads": safe(new_leads), "orders": safe(orders), "money_paise": safe(money)}


def template_values(business: str, summary: dict) -> list[str]:
    """The five {{n}} values: business, chats, new customers, orders, the money line (empty day: no payments)."""
    paise = int(summary.get("money_paise") or 0)
    money_line = f"Money in today: ₹{rupees_text(paise)}." if paise > 0 else "No payments today."
    name = " ".join((business or "your business").split())[:60] or "your business"
    return [name, str(summary.get("chats", 0)), str(summary.get("new_leads", 0)),
            str(summary.get("orders", 0)), money_line]


def build_extras(db, tenant_id: str, now: datetime | None = None) -> dict:
    """The v2 'Also today' / 'Tomorrow' numbers. A part that cannot be read is simply left out."""
    now = now or datetime.now(timezone.utc)
    start, end = _day_bounds(now)
    local = now.astimezone(IST).date()
    out: dict = {}

    def safe(key, fn):
        try:
            out[key] = fn()
        except Exception as e:
            logger.warning(f"evening summary: {key} could not be read for {tenant_id}: {e}")

    safe("calls", lambda: _count(db.table("call_logs").select("id", count="exact").eq("tenant_id", tenant_id)
                                  .gte("created_at", start).lt("created_at", end)))

    def low() -> int:
        from app.services.day_closing import running_low
        return len(running_low(db, tenant_id, limit=1000))
    safe("stock_low", low)

    def reach() -> int:
        rows = _paged(lambda: (db.table("broadcast_recipients").select("send_status").eq("tenant_id", tenant_id)
                               .gte("created_at", start).lt("created_at", end)))
        return sum(1 for r in rows if (r.get("send_status") or "").lower() in ("sent", "delivered", "read"))
    safe("reach_sent", reach)

    def ads() -> int:
        rows = (db.table("ad_insights_daily").select("spend").eq("tenant_id", tenant_id)
                .eq("insight_date", local.isoformat()).limit(5000).execute().data or [])
        return round(sum(float(r.get("spend") or 0) for r in rows) * 100)
    safe("ad_spend_paise", ads)

    def tomorrow() -> int:
        rows = (db.table("bookings").select("id,status").eq("tenant_id", tenant_id)
                .eq("booking_date", (local + timedelta(days=1)).isoformat()).limit(5000).execute().data or [])
        return sum(1 for r in rows if r.get("status") in ("booked", "came"))
    safe("bookings_tomorrow", tomorrow)

    def closed() -> int | None:
        rows = (db.table("day_closings").select("difference_paise").eq("tenant_id", tenant_id)
                .eq("day", local.isoformat()).limit(1).execute().data or [])
        return int(rows[0].get("difference_paise") or 0) if rows else None
    safe("drawer_difference_paise", closed)
    return out


def _clean(text, fallback: str = "-") -> str:
    """One line for a {{n}}: no newline, tab or 4+ spaces, never empty, at most V2_MAX_LEN characters."""
    t = " ".join(str(text or "").split()) or fallback
    return t if len(t) <= V2_MAX_LEN else t[: V2_MAX_LEN - 1].rstrip() + "…"


def _plural(n: int, one: str) -> str:
    return f"{n} {one}" if n == 1 else f"{n} {one}s"


def v2_values(business: str, summary: dict, modules: dict) -> list[str]:
    """The five v2 values: business, chats, money, 'also today' (only the parts this business uses), tomorrow.
    A part that could not be read (None) is never shown as 0: it is left out, or the line says "not available"."""
    name = " ".join((business or "your business").split())[:60] or "your business"
    chats, new_leads = summary.get("chats"), summary.get("new_leads")
    if chats is None and new_leads is None:
        chat_line = UNREAD
    elif chats is None:
        chat_line = f"{_plural(int(new_leads), 'new customer')} (chat count not available)"
    elif new_leads is None:
        chat_line = _plural(int(chats), "chat")
    else:
        chat_line = f"{_plural(int(chats), 'chat')}, {_plural(int(new_leads), 'new customer')}"

    paise = summary.get("money_paise")
    if paise is None:
        money = UNREAD
    else:
        paise = int(paise)
        money = f"₹{rupees_text(paise)} in" if paise > 0 else "No payments today"
    diff = summary.get("drawer_difference_paise")
    if diff is not None:                                   # only when the day was closed today
        diff = int(diff)
        money += (". Cash drawer matched" if diff == 0
                  else f". Cash ₹{rupees_text(abs(diff))} {'short' if diff < 0 else 'over'}")

    parts: list[str] = []

    def has(module: str, key: str) -> bool:      # in use AND read: an unread part is left out, never shown as 0
        return bool(modules.get(module)) and summary.get(key) is not None

    if has("orders", "orders"):
        parts.append(_plural(int(summary["orders"]), "order"))
    if has("stock", "stock_low"):
        n = int(summary["stock_low"])
        parts.append(f"{n} {'item' if n == 1 else 'items'} low on stock")
    if has("reach", "reach_sent"):
        n = int(summary["reach_sent"])
        parts.append(f"{n} {'message' if n == 1 else 'messages'} sent to customers")
    if has("calls", "calls"):
        parts.append(_plural(int(summary["calls"]), "call"))
    if has("ads", "ad_spend_paise"):
        parts.append(f"₹{rupees_text(int(summary['ad_spend_paise']))} on ads")
    also = " · ".join(parts) or "Nothing else to report"

    if has("bookings", "bookings_tomorrow"):
        n = int(summary["bookings_tomorrow"])
        tomorrow = _plural(n, "booking") if n else "Nothing booked yet"
    else:
        tomorrow = "Open Anril to plan it"
    return [_clean(v) for v in (name, chat_line, money, also, tomorrow)]


def _run(coro):
    """Run a coroutine from a plain (scheduler) thread, even when this thread already has a running loop."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _approved_template(db, tenant_id: str, name: str = TEMPLATE_NAME) -> dict | None:
    from app.services.call_details_share import _approved_templates
    try:
        return next((t for t in _approved_templates(db, tenant_id) if t.get("name") == name), None)
    except Exception as e:
        logger.warning(f"evening summary: templates not read for {tenant_id}: {e}")
        return None


def pick_template(db, tenant_id: str) -> tuple[str, str] | None:
    """(name, language) to send: v2 when it is APPROVED for this business, else the old one when APPROVED, else None."""
    for name in (TEMPLATE_NAME_V2, TEMPLATE_NAME):
        t = _approved_template(db, tenant_id, name)
        if t:
            return t["name"], t.get("language") or "en"
    return None


def _business_name(db, tenant_id: str) -> str:
    try:
        rows = db.table("tenants").select("name").eq("id", tenant_id).limit(1).execute().data or []
        return (rows[0].get("name") if rows else "") or ""
    except Exception:
        return ""


def send_one(db, tenant_id: str, setting: dict, now: datetime) -> bool:
    """Send this business's summary. False when it is skipped (not approved, no number, already sent today)."""
    today = (now.astimezone(IST)).date().isoformat()
    if setting.get("last_sent_on") == today:
        return False
    picked = pick_template(db, tenant_id)
    if not picked:
        return False                      # "Waiting for WhatsApp to approve"
    name, language = picked
    phone = owner_phone(db, tenant_id)
    if not phone:
        logger.info(f"evening summary: no owner number for {tenant_id}")
        return False
    business = _business_name(db, tenant_id)
    if name == TEMPLATE_NAME_V2:
        from app.services.reports_data import modules_in_use
        summary = {**build_summary(db, tenant_id, now, unread=None), **build_extras(db, tenant_id, now)}
        values = v2_values(business, summary, modules_in_use(db, tenant_id))
    else:
        values = template_values(business, build_summary(db, tenant_id, now))
    components = [{"type": "body", "parameters": [{"type": "text", "text": v} for v in values]}]
    from app.services.meta_cloud import send_template_message
    try:
        resp = _run(send_template_message(
            phone, name, language, components=components,
            tenant_id=tenant_id, skip_blocked_check=True,      # to the business's own owner, not a customer
            phone_number_id=sender_for(db, tenant_id, "alerts"),  # an alert to the owner: picked number, else Main
        ))
    except Exception as e:
        logger.warning(f"evening summary: not sent for {tenant_id}: {e}")
        return False
    if not ((resp or {}).get("messages") or [{}])[0].get("id"):
        return False
    setting["last_sent_on"] = today
    try:
        write_setting(db, tenant_id, SETTING_KEY, setting)
    except Exception as e:
        logger.warning(f"evening summary: sent but not recorded for {tenant_id}: {e}")
    return True


def send_evening_summaries(db, now: datetime | None = None) -> int:
    """Send the summary to every business that has it on. Returns how many were sent."""
    now = now or datetime.now(timezone.utc)
    sent = 0
    for row in settings_rows(db, SETTING_KEY):
        if not row["value"].get("on"):
            continue
        try:
            if send_one(db, row["tenant_id"], dict(row["value"]), now):
                sent += 1
        except Exception as e:
            logger.error(f"evening summary failed for {row['tenant_id']}: {e}")
    return sent


async def submit_template(db, tenant_id: str) -> dict:
    """Send the old template and the v2 one to WhatsApp for approval (Utility, English) through the Templates page's
    own path. Each goes only when the business has none yet or it was rejected, so a second tap adds nothing."""
    from fastapi import HTTPException
    from app.routes.templates import Button, CreateTemplate, create_template_record

    base = (os.environ.get("FRONTEND_URL") or "https://www.anrilaitech.com").rstrip("/")
    v2_buttons = [Button(type="URL", text=t, url=base + path) for t, path in V2_BUTTONS]
    problems: list[str] = []
    for name, body, examples, buttons in (
        (TEMPLATE_NAME, TEMPLATE_BODY, TEMPLATE_EXAMPLES, None),
        (TEMPLATE_NAME_V2, TEMPLATE_BODY_V2, TEMPLATE_EXAMPLES_V2, v2_buttons),
    ):
        if template_status_of(db, tenant_id, name) not in (None, "REJECTED"):
            continue
        try:
            await create_template_record(
                CreateTemplate(name=name, category="UTILITY", language="en", body_text=body,
                               body_examples=examples, buttons=buttons),
                tenant_id,
            )
        except HTTPException as e:
            problems.append(str(e.detail))
        except Exception as e:
            logger.warning(f"evening summary: template {name} did not submit: {e}")
            problems.append("The message could not be sent to WhatsApp for approval. Please try again.")
    return {"template_status": template_status_of(db, tenant_id, TEMPLATE_NAME),
            "v2_status": template_status_of(db, tenant_id, TEMPLATE_NAME_V2), "problems": problems}
