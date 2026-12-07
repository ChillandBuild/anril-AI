"""Reports: the people behind a number (tap a number, see who).

Each metric returns the same people the number counted, as [{lead_id, name, phone, detail}], at most 500.
"""
import io

from fastapi import HTTPException

from app.services.reports_common import Period, chunks, paged, safe
from app.services.reports_data import LEAD_COLUMNS, buyers_split, is_hot, new_chats, won_deals

MAX_PEOPLE = 500

METRICS = ("new_chats", "hot", "paid", "repeat", "bought_new", "funnel_paid", "came_from", "campaign_replied",
           "campaign_paid", "feedback_unhappy", "unmarked_chats", "ad_chats", "warm", "cold", "lost_reason", "gone_quiet")
# The count of people who paid is not a rupee figure, so it is open to anyone who sees reports; only the
# "paid N rupees" detail line needs the rupee permission.
NEEDS_ID = {"campaign_replied", "campaign_paid", "ad_chats", "came_from", "lost_reason"}


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


def _row(lead: dict, detail: str = "") -> dict:
    return {"lead_id": lead["id"], "name": lead.get("name"), "phone": lead.get("phone"), "detail": detail}


def _leads_by_id(db, tenant_id: str, ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for part in chunks(sorted(set(ids))):
        for r in paged(lambda part=part: db.table("leads").select(LEAD_COLUMNS).eq("tenant_id", tenant_id).in_("id", part)):
            out[r["id"]] = r
    return out


def _capped(rows: list[dict]) -> list[dict]:
    return rows[:MAX_PEOPLE]


def people(db, tenant_id: str, metric: str, period: Period, item_id: str | None = None, sees_money: bool = True) -> list[dict]:
    from app.services import reports_campaigns, reports_customers, reports_overview
    if metric not in METRICS:
        raise HTTPException(status_code=400, detail="That number can't be opened to see the people. Pick another.")
    if metric in NEEDS_ID and not item_id:
        raise HTTPException(status_code=400, detail="Say which one to open (the id is missing).")

    if metric == "new_chats":
        return _capped([_row(c, c.get("source") or "") for c in new_chats(db, tenant_id, period)])
    if metric == "hot":
        return _capped([_row(c, "Hot") for c in new_chats(db, tenant_id, period) if is_hot(c)])
    if metric in ("warm", "cold"):
        seg = "B" if metric == "warm" else "C"
        return _capped([_row(c, metric.capitalize()) for c in new_chats(db, tenant_id, period) if (c.get("segment") or "").upper() == seg])
    if metric == "lost_reason":
        # Only the group (a preset reason or "Other"): typed reasons are free text and can hold anything.
        from app.services import lost_reasons as chips_mod
        chips = chips_mod.choices(db, tenant_id)
        return _capped([_row(l, reports_customers.reason_group(l.get("lost_reason"), chips))
                        for l in reports_customers.lost_reason_leads(db, tenant_id, period, item_id)])
    if metric == "gone_quiet":
        now = _now()
        quiet = reports_customers.quiet_with_dates(db, tenant_id, now)
        leads = _leads_by_id(db, tenant_id, list(quiet))
        return _capped([_row(leads[i], f"Last bought {(now - at).days} days ago") for i, at in quiet.items() if i in leads])
    if metric == "unmarked_chats":
        ids = reports_overview.unmarked_lead_ids(db, tenant_id, period)
        leads = _leads_by_id(db, tenant_id, ids)
        return _capped([_row(leads[i], "No result marked yet") for i in ids if i in leads])
    if metric == "came_from":
        platforms = reports_customers.campaign_platforms(db, tenant_id)
        from app.services.reports_data import new_leads
        return _capped([_row(l, reports_customers.CAME_FROM_LABELS.get(item_id, item_id))
                        for l in new_leads(db, tenant_id, period) if reports_customers.came_from_key(l, platforms) == item_id])
    if metric == "ad_chats":
        rows = paged(lambda: db.table("leads").select(LEAD_COLUMNS).eq("tenant_id", tenant_id).is_("deleted_at", "null")
                     .eq("ad_campaign_id", item_id).gte("created_at", period.start_iso).lt("created_at", period.end_iso))
        return _capped([_row(r, "Hot" if is_hot(r) else "") for r in rows])

    if metric in ("paid", "repeat", "bought_new"):
        deals = won_deals(db, tenant_id, period)
        split = buyers_split(db, tenant_id, period, deals)
        ids = {"paid": split["buyer_ids"], "repeat": split["repeat_ids"], "bought_new": split["new_ids"]}[metric]
        spent: dict[str, int] = {}
        for d in deals:
            if d.get("lead_id"):
                spent[d["lead_id"]] = spent.get(d["lead_id"], 0) + int(d.get("total_paise") or 0)
        leads = _leads_by_id(db, tenant_id, ids)
        return _capped([_row(leads[i], (f"Paid {spent.get(i, 0) / 100:,.0f} rupees" if sees_money else "Paid")) for i in ids if i in leads])
    if metric == "funnel_paid":
        chats = new_chats(db, tenant_id, period)
        bought = reports_customers.cohort_buyer_ids(db, tenant_id, [c["id"] for c in chats])
        return _capped([_row(c, "Paid") for c in chats if c["id"] in bought])

    if metric == "feedback_unhappy":
        rows = safe(lambda: paged(lambda: db.table("customer_feedback").select("id,lead_id,phone,stars,reason,staff_name")
                                  .eq("tenant_id", tenant_id).eq("status", "answered").lte("stars", reports_overview.UNHAPPY_MAX)), [], "feedback")
        leads = _leads_by_id(db, tenant_id, [r["lead_id"] for r in rows if r.get("lead_id")])
        out = []
        for r in rows:
            lead = leads.get(r.get("lead_id") or "")
            if lead:
                out.append(_row(lead, f"{r['stars']} stars" + (f": {r['reason']}" if r.get("reason") else "")))
            else:
                out.append({"lead_id": r.get("lead_id") or "", "name": None, "phone": r.get("phone"), "detail": f"{r['stars']} stars"})
        return _capped(out)

    if metric == "campaign_replied":
        rows = paged(lambda: db.table("broadcast_recipients").select("id,lead_id,phone,reply_sentiment").eq("tenant_id", tenant_id)
                     .eq("broadcast_id", item_id).not_.is_("reply_sentiment", "null"))
        leads = _leads_by_id(db, tenant_id, [r["lead_id"] for r in rows if r.get("lead_id")])
        return _capped([_row(leads[r["lead_id"]], r.get("reply_sentiment") or "") for r in rows if r.get("lead_id") in leads])
    # campaign_paid
    ids = reports_campaigns.paid_lead_ids(db, tenant_id, item_id)
    leads = _leads_by_id(db, tenant_id, ids)
    return _capped([_row(leads[i], "Paid within 7 days") for i in ids if i in leads])


# ── the Excel of a people list ────────────────────────────────────────────────

def people_file(db, tenant_id: str, rows: list[dict], sees_money: bool) -> bytes:
    """The people list as Excel: Name, Phone, Bought (paid orders, all time), Paid (rupees, all time, less
    refunds; left out without the rupee permission), Came from, Handled by (the assigned person).

    `rows` are the people as the viewer may see them: already cut to a telecaller's own and with numbers
    masked, so the file never holds more than the screen. Every cell is written as text, never a formula."""
    from openpyxl import Workbook

    from app.services.reports_common import phone_cell, safe_cell
    from app.services.reports_customers import CAME_FROM_LABELS, came_from_key, campaign_platforms
    from app.services.reports_money import _fill

    ids = sorted({str(r["lead_id"]) for r in rows if r.get("lead_id")})
    bought: dict[str, int] = {}
    paid: dict[str, int] = {}
    leads: dict[str, dict] = {}
    for part in chunks(ids):
        for d in paged(lambda part=part: db.table("deals").select("id,lead_id,paid_paise,refunded_paise")
                       .eq("tenant_id", tenant_id).eq("stage", "won").in_("lead_id", part)):
            lid = str(d.get("lead_id"))
            bought[lid] = bought.get(lid, 0) + 1
            paid[lid] = paid.get(lid, 0) + max(0, int(d.get("paid_paise") or 0) - int(d.get("refunded_paise") or 0))
        for lead in paged(lambda part=part: db.table("leads").select("id,source,ad_campaign_id,qr_link_id,assigned_to")
                          .eq("tenant_id", tenant_id).in_("id", part)):
            leads[str(lead["id"])] = lead
    callers = {str(c["id"]): c.get("name") for c in paged(lambda: db.table("callers").select("id,name").eq("tenant_id", tenant_id))} \
        if any(lead.get("assigned_to") for lead in leads.values()) else {}
    platforms = campaign_platforms(db, tenant_id) if leads else {}

    header = ["Name", "Phone", "Orders, all time"] + (["Paid, all time (₹)"] if sees_money else []) + ["Came from", "Handled by"]
    out = []
    for r in rows:
        lid = str(r.get("lead_id") or "")
        lead = leads.get(lid)
        key = came_from_key(lead, platforms) if lead else None
        line = [safe_cell(r.get("name")), phone_cell(r.get("phone")), bought.get(lid, 0)]
        if sees_money:
            line.append(paid.get(lid, 0) / 100)
        line += [safe_cell(CAME_FROM_LABELS.get(key, key)) if key else None,
                 safe_cell(callers.get(str(lead.get("assigned_to")))) if lead and lead.get("assigned_to") else None]
        out.append(line)

    wb = Workbook()
    ws = wb.active
    ws.title = "People"
    _fill(ws, header, out)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
