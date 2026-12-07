"""The Bulk Calls AI meter: what the AI agent did for one client, as numbers an operator can read.

Two views with the same shape: this month for a client (the Operator Console card) and one campaign
(the campaign page). Every query filters tenant_id. A read that fails gives the zero shape and a
warning in the log: the page must still load.

Example: AstroTamil, 1-12 Dec: 140 AI calls, 21,300 seconds in all.
  minutes = 21300 // 60 = 355
  provider_rupees 196.40 (our estimate of the AI provider's bill), line_rupees 136.50 (the phone line)
  outcomes: 52 interested, 61 not interested, 18 handed to a telecaller (warm or blind),
            23 calls with an order note, 4 failed
  quality: two calls answered in 800 ms (4 replies) and 1200 ms (1 reply) -> weighted average
           (800*4 + 1200*1) / 5 = 880 ms; slowest reply 2100 ms; 37 interruptions; 6 callers hung up
           while the AI was speaking.
Ravi's call (212 s, avg reply 900 ms) is one row in voice_ai_calls; his result and handover live on his
voice_campaign_calls row, which this module joins by call_row_id.
"""
import logging

from app.services.voice_campaign_common import AI_CALLS, CALLS

logger = logging.getLogger(__name__)

PAGE_SIZE = 1000   # Supabase returns at most 1000 rows per request
CHUNK = 200        # ids per "id in (...)" lookup, so the request address stays short

_AI_COLUMNS = ("call_row_id, seconds, replies, reply_ms_avg, reply_ms_max, interruptions, cut_off, failed, "
               "est_provider_inr")
_CALL_COLUMNS = "id, result, ai_handover, ai_note, cost_inr, connect_cost_inr"


def _zero() -> dict:
    return {
        "calls": 0,
        "minutes": 0,
        "provider_rupees": 0.0,
        "line_rupees": 0.0,
        "outcomes": {"interested": 0, "not_interested": 0, "handed_over": 0, "order_notes": 0, "failed": 0},
        "quality": {"reply_ms_avg": None, "reply_ms_max": None, "interruptions": 0, "cut_off": 0},
    }


def month_meter(db, tenant_id: str, since_iso: str) -> dict:
    """This client's AI numbers since since_iso (use month_start_utc). Example: AstroTamil, 1-12 Dec: 140 calls, 355 minutes."""
    try:
        rows = db.rpc("voice_ai_month_usage", {"p_tenant_id": tenant_id, "p_since": since_iso}).execute().data
        usage = (rows or [{}])[0]
        ai_rows = _read_ai_rows(db, tenant_id, lambda q: q.gte("created_at", since_iso))
        call_rows = _read_call_rows(db, tenant_id, [r.get("call_row_id") for r in ai_rows])
        meter = _outcomes_and_quality(ai_rows, call_rows)
        meter["calls"] = int(usage.get("calls") or 0)
        meter["minutes"] = int(usage.get("seconds") or 0) // 60
        meter["provider_rupees"] = round(float(usage.get("provider_inr") or 0), 2)
        meter["line_rupees"] = round(float(usage.get("line_inr") or 0), 2)
        return meter
    except Exception:
        logger.warning("voice ai meter: month read failed for tenant %s, showing zeros", tenant_id, exc_info=True)
        return _zero()


def minutes_used(db, tenant_id: str, since_iso: str) -> int:
    """AI minutes this client used since since_iso, for the monthly cap. Raises when it cannot be read: the
    caller must not take "unreadable" for "zero". Example: 21,300 seconds -> 355."""
    rows = db.rpc("voice_ai_month_usage", {"p_tenant_id": tenant_id, "p_since": since_iso}).execute().data
    return int(((rows or [{}])[0]).get("seconds") or 0) // 60


def campaign_meter(db, tenant_id: str, campaign_id: str) -> dict:
    """The AI numbers of one campaign. Example: "Pongal offer": 40 calls, 62 minutes, Rs 31.20 line."""
    try:
        ai_rows = _read_ai_rows(db, tenant_id, lambda q: q.eq("campaign_id", campaign_id))
        call_rows = _read_call_rows(db, tenant_id, [r.get("call_row_id") for r in ai_rows])
        meter = _outcomes_and_quality(ai_rows, call_rows)
        meter["calls"] = len(ai_rows)
        meter["minutes"] = sum(int(r.get("seconds") or 0) for r in ai_rows) // 60
        meter["provider_rupees"] = round(sum(float(r.get("est_provider_inr") or 0) for r in ai_rows), 2)
        meter["line_rupees"] = round(
            sum(float(c.get("cost_inr") or 0) + float(c.get("connect_cost_inr") or 0) for c in call_rows), 2)
        return meter
    except Exception:
        logger.warning("voice ai meter: campaign %s read failed for tenant %s, showing zeros",
                       campaign_id, tenant_id, exc_info=True)
        return _zero()


def _read_ai_rows(db, tenant_id: str, narrow) -> list[dict]:
    """Every voice_ai_calls row of the tenant that `narrow` keeps, a page of PAGE_SIZE at a time
    (Supabase cuts a single answer at 1000 rows). Example: 2,300 rows -> 3 requests."""
    out: list[dict] = []
    start = 0
    while True:
        query = db.table(AI_CALLS).select(_AI_COLUMNS).eq("tenant_id", tenant_id)
        page = (narrow(query).order("created_at").order("id")
                .range(start, start + PAGE_SIZE - 1).execute().data) or []
        out.extend(page)
        if len(page) < PAGE_SIZE:
            return out
        start += PAGE_SIZE


def _read_call_rows(db, tenant_id: str, call_ids: list) -> list[dict]:
    """The voice_campaign_calls rows behind those AI conversations (result, handover, note, cost)."""
    ids = [i for i in call_ids if i]
    out: list[dict] = []
    for at in range(0, len(ids), CHUNK):
        out.extend(db.table(CALLS).select(_CALL_COLUMNS).eq("tenant_id", tenant_id)
                   .in_("id", ids[at:at + CHUNK]).execute().data or [])
    return out


def _outcomes_and_quality(ai_rows: list[dict], call_rows: list[dict]) -> dict:
    meter = _zero()
    outcomes = meter["outcomes"]
    for c in call_rows:
        if c.get("result") == "interested":
            outcomes["interested"] += 1
        elif c.get("result") == "not_interested":
            outcomes["not_interested"] += 1
        if c.get("ai_handover") in ("warm", "blind"):
            outcomes["handed_over"] += 1
        if c.get("ai_note") is not None:
            outcomes["order_notes"] += 1
    quality = meter["quality"]
    weighted, replies, slowest = 0, 0, None
    for r in ai_rows:
        if r.get("failed"):
            outcomes["failed"] += 1
        if r.get("cut_off"):
            quality["cut_off"] += 1
        quality["interruptions"] += int(r.get("interruptions") or 0)
        n = int(r.get("replies") or 0)
        if r.get("reply_ms_avg") is not None and n > 0:
            weighted += int(r["reply_ms_avg"]) * n
            replies += n
        if r.get("reply_ms_max") is not None:
            slowest = max(slowest or 0, int(r["reply_ms_max"]))
    quality["reply_ms_avg"] = round(weighted / replies) if replies else None
    quality["reply_ms_max"] = slowest
    return meter
