"""The Operator Console's Telecalling dialer: every call of the chosen Indian days, 100 a page,
with a summary counted over all of them (not just the page)."""
from datetime import date, datetime, time, timedelta, timezone

from app.services.bookings import fetch_all
from app.services.call_wrapup import ANSWERED_COLUMNS, IST, call_result_label, connect_rate, is_answered, talk_seconds

PAGE_SIZE = 100
MAX_DAYS = 92
TWO_MINUTES = 120


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def ist_today() -> date:
    return now_utc().astimezone(IST).date()


def date_range(from_date: str | None, to_date: str | None) -> tuple[date, date]:
    """Both dates (YYYY-MM-DD, Indian days) or neither for today. Raises ValueError with a plain message."""
    if not from_date and not to_date:
        today = ist_today()
        return today, today
    if not from_date or not to_date:
        raise ValueError("Give both from_date and to_date, or neither.")
    try:
        start, end = date.fromisoformat(from_date), date.fromisoformat(to_date)
    except ValueError:
        raise ValueError("Dates must look like 2026-12-21.") from None
    if end < start:
        raise ValueError("to_date is before from_date.")
    if (end - start).days >= MAX_DAYS:
        raise ValueError(f"Pick at most {MAX_DAYS} days.")
    return start, end


def _ist_midnight_utc(day: date) -> str:
    return datetime.combine(day, time.min, IST).astimezone(timezone.utc).isoformat()


def dialer_report(db, tenant_id: str, start: date, end: date, page: int) -> dict:
    rows = fetch_all(lambda: db.table("call_logs")
                     .select(f"id,lead_id,created_at,{ANSWERED_COLUMNS},outcome,notes,next_action_at,"
                             "leads(name,phone),callers(name)")
                     .eq("tenant_id", tenant_id)
                     .gte("created_at", _ist_midnight_utc(start))
                     .lt("created_at", _ist_midnight_utc(end + timedelta(days=1)))
                     .order("created_at", desc=True).order("id", desc=True))
    page = max(page, 1)
    rate = round(connect_rate(rows) * 100, 1)
    answered = [r for r in rows if is_answered(r)]
    out = {
        "from_date": start.isoformat(),
        "to_date": end.isoformat(),
        "summary": {
            "total": len(rows),
            "answered": len(answered),
            "connect_rate": rate,
            "two_min_plus": sum(1 for r in answered if (talk_seconds(r) or 0) >= TWO_MINUTES),
            "no_result": sum(1 for r in rows if not r.get("manual_status") and not r.get("outcome")),
        },
        "page": page,
        "page_size": PAGE_SIZE,
        "connect_rate": rate,
        "recent_calls": [_row(r) for r in rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]],
    }
    if start == end == ist_today():
        out["calls_today"] = len(rows)
    return out


def _row(r: dict) -> dict:
    lead, caller = r.get("leads") or {}, r.get("callers") or {}
    return {
        "id": r["id"],
        "created_at": r.get("created_at"),
        "lead_id": r.get("lead_id"),
        "lead_name": lead.get("name"),
        "lead_phone": lead.get("phone"),
        "caller_name": caller.get("name"),
        "talk_seconds": talk_seconds(r),
        "answered": is_answered(r),
        "result": call_result_label(r),
        "note": r.get("notes"),
        "callback_at": r.get("next_action_at"),
    }
