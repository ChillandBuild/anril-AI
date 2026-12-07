"""Reports (v9.2 Batch H #16): one screen, seven tabs, all read-only.

Every report takes ?from=YYYY-MM-DD&to=YYYY-MM-DD (India days, `to` included; no days = last 30) and
?compare=previous|off, and answers {"period": {...}, "before": {...}|null, "in_short": "...", ...}.
Seeing it needs analytics.view. Rupee figures need the owner or deals.view; profit, expenses, GST paid
and supplier dues also need purchases.view. A person without the permission gets those keys left out
and "money_hidden": true (see services/reports_common.py). While "Only I can see cost price and profit"
is on, profit and the rest are the owner's only (profit_hidden), and the accountant file is 403.
"""
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app.db.supabase import get_supabase
from app.dependencies.tenant import _has_permission, require_permission
from app.services import (
    call_rules, reports_ads, reports_campaigns, reports_csv, reports_customers, reports_items, reports_money,
    reports_overview, reports_people, reports_team,
)
from app.services.cost_privacy import require_cost_view
from app.services.download_gate import log_download, require_download
from app.services.reports_common import flags_for, resolve_period, run_report, want_before

router = APIRouter()
require_view = require_permission("analytics.view")
require_books = require_cost_view("purchases.view")  # plus: not while the cost switch keeps it to the owner

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# tab -> how to build it (overview and money have their own steps)
SIMPLE = {"customers": reports_customers, "ads": reports_ads, "team": reports_team, "items": reports_items,
          "campaigns": reports_campaigns}


def _build(tab: str, tenant_id: str, ctx: dict, from_day, to_day, compare) -> dict:
    period = resolve_period(from_day, to_day)
    cmp_ = want_before(compare)
    flags = flags_for(ctx)
    db = get_supabase()
    if tab == "overview":
        return reports_overview.report(db, tenant_id, period, cmp_, flags)
    if tab == "money":
        return reports_money.report(db, tenant_id, period, cmp_, flags)
    return run_report(SIMPLE[tab], db, tenant_id, period, cmp_, flags)


async def _tab(tab: str, ctx: dict, from_day, to_day, compare) -> dict:
    return await asyncio.to_thread(_build, tab, ctx["tenant_id"], ctx, from_day, to_day, compare)


def _define(tab: str):
    async def endpoint(ctx: dict = Depends(require_view), from_day: str | None = Query(None, alias="from"),
                       to_day: str | None = Query(None, alias="to"), compare: str = "previous"):
        return await _tab(tab, ctx, from_day, to_day, compare)
    endpoint.__name__ = f"report_{tab}"
    router.add_api_route(f"/{tab}", endpoint, methods=["GET"])

    if tab in reports_csv.TABS:
        async def csv_endpoint(ctx: dict = Depends(require_view), from_day: str | None = Query(None, alias="from"),
                               to_day: str | None = Query(None, alias="to"), compare: str = "previous"):
            require_download(ctx)  # "Download lists": owner or leads.download
            report = await _tab(tab, ctx, from_day, to_day, compare)
            body = await asyncio.to_thread(reports_csv.to_csv, tab, report)
            log_download(get_supabase(), ctx, list_name=f"Report: {tab}", row_count=body.count("\n"),
                         filters={"from": from_day, "to": to_day})
            return Response(body, media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f'attachment; filename="report-{tab}.csv"'})
        csv_endpoint.__name__ = f"report_{tab}_csv"
        router.add_api_route(f"/{tab}.csv", csv_endpoint, methods=["GET"])


for _name in ("overview", "money", "customers", "ads", "team", "items", "campaigns"):
    _define(_name)


@router.get("/money/accountant.xlsx")
async def accountant_file(month: str | None = None, ctx: dict = Depends(require_books)):
    """One Excel for the accountant: Summary, Sales B2B, Sales B2C, Credit notes, Purchases, Expenses, Payment split.
    It holds sales rupees too, so it also needs "See orders" (deals.view), like every rupee on Reports."""
    if not _has_permission(ctx, "deals.view"):
        raise HTTPException(status_code=403, detail="Permission required: deals.view")
    content, name = await asyncio.to_thread(reports_money.accountant_excel, get_supabase(), ctx["tenant_id"], month)
    log_download(get_supabase(), ctx, list_name="Report: accountant file", row_count=0, filters={"month": month})
    return Response(content, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/money/accountant.pdf")
async def accountant_pdf_file(month: str | None = None, ctx: dict = Depends(require_books)):
    """The same file as the Excel, as a PDF (same permissions: purchases.view and deals.view)."""
    if not _has_permission(ctx, "deals.view"):
        raise HTTPException(status_code=403, detail="Permission required: deals.view")
    from app.services import accountant_pdf
    content, name = await asyncio.to_thread(accountant_pdf.accountant_pdf, get_supabase(), ctx["tenant_id"], month)
    log_download(get_supabase(), ctx, list_name="Report: accountant file (PDF)", row_count=0, filters={"month": month})
    return Response(content, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _people_for(ctx: dict, metric: str, item_id: str | None, from_day, to_day) -> list[dict]:
    """The people behind a number as this viewer may see them: needs "See leads" (leads.view); a telecaller
    gets only the people given to them, and numbers masked when the business hides them (the same check as
    the leads list). The sheet and its Excel both come from here, so the file never holds more than the screen."""
    if not _has_permission(ctx, "leads.view"):
        raise HTTPException(status_code=403, detail="Permission required: leads.view")
    period = resolve_period(from_day, to_day)
    flags = flags_for(ctx)
    db = get_supabase()
    rows = reports_people.people(db, ctx["tenant_id"], metric, period, item_id, flags.sees_money)
    if ctx.get("role") == "caller":
        rows = _only_assigned(db, ctx, rows)
    mask = call_rules.phone_mask_for(db, ctx["tenant_id"], ctx) if rows else None
    for r in rows:
        hidden = bool(mask and r.get("phone"))
        if hidden:
            r["phone"] = mask(r["phone"])
        r["phone_hidden"] = hidden
    return rows


@router.get("/people")
async def people_behind(metric: str, id: str | None = None, ctx: dict = Depends(require_view),
                        from_day: str | None = Query(None, alias="from"), to_day: str | None = Query(None, alias="to"),
                        compare: str = "previous"):
    """The people behind a number: [{lead_id, name, phone, phone_hidden, detail}], 500 at most."""
    rows = await asyncio.to_thread(_people_for, ctx, metric, id, from_day, to_day)
    return {"people": rows, "count": len(rows), "capped": len(rows) >= reports_people.MAX_PEOPLE}


@router.get("/people.xlsx")
async def people_file(metric: str, id: str | None = None, ctx: dict = Depends(require_view),
                      from_day: str | None = Query(None, alias="from"), to_day: str | None = Query(None, alias="to"),
                      compare: str = "previous"):
    """The same people as an Excel. Taking a customer list out also needs "Download lists" (leads.download),
    and each download goes to the Activity log."""
    if not _has_permission(ctx, "leads.view"):
        raise HTTPException(status_code=403, detail="Permission required: leads.view")
    require_download(ctx)
    rows = await asyncio.to_thread(_people_for, ctx, metric, id, from_day, to_day)
    body = await asyncio.to_thread(reports_people.people_file, get_supabase(), ctx["tenant_id"], rows, flags_for(ctx).sees_money)
    log_download(get_supabase(), ctx, list_name=f"Report: people · {metric}", row_count=len(rows),
                 filters={"metric": metric, "id": id, "from": from_day, "to": to_day})
    return Response(body, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="people-{metric}.xlsx"'})


def _only_assigned(db, ctx: dict, rows: list[dict]) -> list[dict]:
    """A telecaller's people sheet: only leads assigned to them (nobody when they have no caller id)."""
    caller_id = ctx.get("caller_id")
    ids = [r["lead_id"] for r in rows if r.get("lead_id")]
    if not caller_id or not ids:
        return []
    mine: set[str] = set()
    for i in range(0, len(ids), 200):
        part = ids[i:i + 200]
        got = (db.table("leads").select("id").eq("tenant_id", ctx["tenant_id"]).eq("assigned_to", caller_id)
               .in_("id", part).execute().data or [])
        mine |= {str(r["id"]) for r in got}
    return [r for r in rows if str(r.get("lead_id")) in mine]
