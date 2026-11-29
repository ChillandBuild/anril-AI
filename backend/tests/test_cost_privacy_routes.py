"""P119 "Only I can see cost price and profit": every cost / profit point, with the switch ON and OFF.

The owner's ruling (waves3-6-decisions.md, P119) wins over the first plan: with the switch ON the
Purchases, Stock in and Expenses pages STAY usable for staff and their writes keep working; the
amounts are taken out of the answers instead (the key is left out, and "costs_hidden": true).
A file that is nothing but amounts (Excel, CSV register, PDF, bill photo) answers 403
"Only the owner can see this.". The owner always sees everything. With the switch OFF (or never
saved) every answer is exactly what it was before P119 (test_off_is_unchanged compares against
bodies recorded from the code before the change: tests/cost_privacy_off_bodies.json).

The Anril AI connector (client_mcp/tools_read_ai.py:38 reads cost_price_paise) is owner-only in
version 1, so the switch does not reach it; test_mcp_owner_only_still keeps that true.

Record the OFF bodies again (only on purpose, from code known to be right):
    COST_PRIVACY_RECORD=1 python -m pytest tests/test_cost_privacy_routes.py -k "off_is_unchanged and None"
"""
import copy
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fastapi.testclient import TestClient

from fake_supabase import FakeSupabase
from reports_seed import PERIOD, T1, seed, seed_money
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from app.services import cost_privacy as cp
from app.services import reports_csv
from app.services.reports_common import PROFIT_KEYS
from app.services.orders import IST

GOLDEN = Path(__file__).resolve().parent / "cost_privacy_off_bodies.json"
NOW = datetime(2026, 10, 16, 11, 0, tzinfo=IST)
Q = "from=2026-10-10&to=2026-10-16"
MANAGER = ["deals.view", "deals.manage", "purchases.view", "purchases.manage", "catalog.view", "catalog.manage",
           "analytics.view", "dashboard.view"]
LOCKED = "Only the owner can see this."
COUNT_MONEY = {"value_paise", "loss_paise", "gain_paise"}
BATCH_MONEY = {"cost_paise", "value_paise", "value_at"}
ASK_MONEY = {"cost_paise", "profit_paise", "expenses_paise"}


def ctx(role="manager", permissions=MANAGER):
    return {"tenant_id": T1, "user_id": "u1", "role": role, "caller_id": None, "permissions": list(permissions)}


# ── fixtures holding every money key ─────────────────────────────────────────

SUPPLIERS = {"suppliers": [{"id": "s1", "name": "Wholesale Co", "phone": "919800000001", "bought_this_month_paise": 60_000,
                            "owe_paise": 40_000, "due_date": "2026-10-20", "overdue_days": 0}],
             "bought_this_month_paise": 60_000, "bought_from": 1, "owe_paise": 40_000, "owe_to": 1,
             "stock_value_paise": 123_000}
SUGGESTIONS = [{"catalog_item_id": "i1", "variant_id": None, "name": "Rice 5kg", "variant_label": None, "stock": 2,
                "sold_30d": 9, "on_order": 0, "suggested": 7, "last_cost_paise": 20_000, "gst_rate": 5.0}]
STOCK_INS = [{"id": "b1", "supplier_id": "s1", "bill_no": "77", "bill_date": "2026-10-11", "items_paise": 51_000,
              "gst_paise": 9_000, "total_paise": 60_000, "paid_paise": 20_000, "supplier_name": "Wholesale Co"}]
PO_VIEW = {"id": "p1", "number": 1, "po_number": "PO-0001", "status": "sent", "items_paise": 40_000, "gst_paise": 2_000,
           "total_paise": 42_000, "supplier": {"id": "s1", "name": "Wholesale Co", "phone": "919800000001"},
           "lines": [{"label": "Rice 5kg", "qty_ordered": 2, "qty_received": 0, "unit_cost_paise": 20_000}],
           "message": {"text": "Vanakkam Wholesale, purchase order PO-0001:\n• Rice 5kg × 2", "values": ["a"]}}
POS_VIEW = {"orders": [{**{k: v for k, v in PO_VIEW.items() if k not in ("supplier", "lines", "message")},
                        "supplier_name": "Wholesale Co", "items_text": "Rice 5kg 2", "ordered": 2, "received": 0,
                        "late_days": 0}],
            "open": {"count": 1, "paise": 42_000}, "coming_this_week": {"count": 0, "suppliers": []},
            "late": {"count": 0, "first": None}, "to_reorder": {"count": 1, "names": ["Rice 5kg"]},
            "short_or_damaged": {"pieces": 1, "claim_paise": 20_000}}
OPTIONS = {"items": [{"id": "i1", "name": "Rice 5kg", "gst_rate": 5.0, "cost_price_paise": 20_000, "stock": 2,
                      "tracks_batches": False, "variants": [{"id": "v1", "label": "M", "stock": 1, "cost_price_paise": 19_000}]}],
           "places": [{"id": "pl1", "name": "Shop"}], "suppliers": [{"id": "s1", "name": "Wholesale Co"}]}
EXPENSES = {"month": "2026-10", "month_label": "October 2026", "is_current": True,
            "expenses": [{"id": "e1", "day": "2026-10-13", "label": "Tea", "amount_paise": 7_000, "category": "food",
                          "method": "cash", "category_label": "Tea & food", "method_label": "Cash", "has_bill": True}],
            "auto": [{"key": "meta_ads", "label": "Meta ads", "amount_paise": 50_000, "note": "from your ad account",
                      "in_profit": True}],
            "repeats": [{"id": "r1", "label": "Rent", "amount_paise": 1_500_000, "day_of_month": 5}],
            "profit": {"sales_paise": 150_000, "refunds_paise": 5_000, "cogs_paise": 40_000, "expenses_paise": 57_000,
                       "profit_paise": 48_000},
            "by_category": {"food": 7_000, "rent": 0}}
BATCHES = {"batches": [{"id": "bt1", "item": "Rice 5kg", "quantity": 3, "cost_paise": 19_000, "value_paise": 57_000,
                        "value_at": "cost", "bucket": "soon"}],
           "cards": {"soon": {"batches": 1, "value_paise": 57_000}, "expired": {"batches": 0, "value_paise": 0}}}
ITEM_BATCHES = [{"id": "bt1", "variant_id": None, "batch_no": "B7", "expiry_date": None, "quantity": 3, "status": "active",
                 "cost_paise": 19_000, "value_paise": 57_000, "value_at": "cost", "label": "B7", "bucket": "fine"}]
COUNTS = {"open": [{"id": "c1", "status": "open", "value_paise": 1_000}],
          "finished": [{"id": "c0", "loss_paise": 2_000, "gain_paise": 500}],
          "count": {"id": "c1", "value_paise": 1_000,
                    "lines": [{"name": "Rice 5kg", "difference": -1, "value_paise": -20_000}],
                    "cards": {"less": {"items": 1, "pieces": 1, "value_paise": 20_000},
                              "more": {"items": 0, "pieces": 0, "value_paise": 0}}}}


# ── the test app ─────────────────────────────────────────────────────────────

class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.fixture
def env(monkeypatch):
    db = seed_money(seed(FakeSupabase()))
    db.add("catalog_items", id="11111111-1111-1111-1111-111111111111", tenant_id=T1, name="Kanchi pattu",
           price_paise=1_050_000, cost_price_paise=620_000, stock_quantity=None, item_type="product", status="ready",
           created_at="2026-10-01T00:00:00+00:00")
    get = lambda: db  # noqa: E731
    for where in ("app.routes.reports", "app.routes.catalog", "app.routes.expenses", "app.routes.purchases",
                  "app.routes.stock_batches", "app.routes.stock_counts", "app.routes.home", "app.routes.my_business",
                  "app.db.supabase", "app.services.cost_privacy"):
        monkeypatch.setattr(f"{where}.get_supabase", get)
    monkeypatch.setattr("app.services.deals_reports.held_quantities", lambda *a, **k: {})
    monkeypatch.setattr("app.services.deals.held_quantities", lambda *a, **k: {})
    monkeypatch.setattr("app.routes.reports.log_download", lambda *a, **k: None)
    monkeypatch.setattr("app.routes.catalog.embed_and_store_catalog_item", AsyncMock())
    # one fixed moment, so the recorded OFF bodies stay the same from day to day
    monkeypatch.setattr("app.services.orders._now", lambda: NOW)
    monkeypatch.setattr("app.services.sales_target._now", lambda: NOW)
    monkeypatch.setattr("app.services.reports_overview.datetime", _FrozenDatetime)
    monkeypatch.setattr("app.routes.catalog.datetime", _FrozenDatetime)
    monkeypatch.setattr("app.services.reports_common.today_ist", lambda: NOW.date())
    monkeypatch.setattr("app.services.home_today.SERIES_TTL_SECONDS", 0)

    from app.services import expenses as ex
    from app.services import purchases as svc
    from app.services import stock_batches as sb
    from app.services import stock_counts as sc
    from app.services import reports_money
    monkeypatch.setattr(ex, "month_view", lambda *a, **k: copy.deepcopy(EXPENSES))
    monkeypatch.setattr(ex, "month_excel", lambda *a, **k: (b"xlsx", "expenses.xlsx"))
    monkeypatch.setattr(ex, "bill_url", lambda *a, **k: "https://files.example/bill.jpg")
    monkeypatch.setattr(ex, "add", lambda _db, _t, data, _u: {"id": "e9", "label": data.get("label"),
                                                             "amount_paise": data.get("amount_paise")})
    monkeypatch.setattr(svc, "suppliers_view", lambda *a, **k: copy.deepcopy(SUPPLIERS))
    monkeypatch.setattr(svc, "suggestions", lambda *a, **k: copy.deepcopy(SUGGESTIONS))
    monkeypatch.setattr(svc, "_supplier", lambda *a, **k: {"id": "s1", "name": "Wholesale Co", "phone": "919800000001"})
    monkeypatch.setattr(svc, "stock_in_history", lambda *a, **k: copy.deepcopy(STOCK_INS))
    monkeypatch.setattr(svc, "pos_view", lambda *a, **k: copy.deepcopy(POS_VIEW))
    monkeypatch.setattr(svc, "template_status", lambda *a, **k: "APPROVED")
    monkeypatch.setattr(svc, "po_view", lambda *a, **k: copy.deepcopy(PO_VIEW))
    monkeypatch.setattr(svc, "po_pdf", lambda *a, **k: (b"%PDF", "PO-0001.pdf"))
    monkeypatch.setattr(svc, "options", lambda *a, **k: copy.deepcopy(OPTIONS))
    monkeypatch.setattr(svc, "stock_in", lambda *a, **k: {**copy.deepcopy(STOCK_INS[0]), "pieces_in": 2,
                                                         "damaged_aside": 0, "waiting": []})
    monkeypatch.setattr(sb, "overview", lambda *a, **k: copy.deepcopy(BATCHES))
    monkeypatch.setattr(sb, "item_batches", lambda *a, **k: copy.deepcopy(ITEM_BATCHES))
    monkeypatch.setattr(sc, "view", lambda *a, **k: copy.deepcopy(COUNTS))
    monkeypatch.setattr(reports_money, "accountant_excel", lambda *a, **k: (b"xlsx", "accountant.xlsx"))
    monkeypatch.setattr("app.services.accountant_pdf.accountant_pdf", lambda *a, **k: (b"%PDF", "accountant.pdf"))

    holder = {"ctx": ctx()}
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    app.dependency_overrides[get_tenant_and_role] = lambda: holder["ctx"]
    app.dependency_overrides[get_tenant_id] = lambda: holder["ctx"]["tenant_id"]
    client = TestClient(app)
    client.holder, client.db = holder, db
    yield client
    app.dependency_overrides.clear()


def switch(env, on: bool):
    cp.set_owner_only(env.db, T1, on)


def keys_in(obj) -> set:
    if isinstance(obj, dict):
        return set(obj) | set().union(*(keys_in(v) for v in obj.values())) if obj else set()
    if isinstance(obj, list):
        return set().union(*(keys_in(v) for v in obj)) if obj else set()
    return set()


def amount_keys(obj) -> set:
    return {k for k in keys_in(obj) if isinstance(k, str) and (k == "paise" or k.endswith("_paise"))}


ITEM = "11111111-1111-1111-1111-111111111111"
PO = "22222222-2222-2222-2222-222222222222"


def _ask(env):
    from app.routes import ask
    with patch("app.services.ai_reply._llm_chat", new_callable=AsyncMock) as answer, \
         patch("app.services.ai_reply._llm_chat_with_tools", new_callable=AsyncMock) as classify, \
         patch.object(ask, "_period_for", lambda _n: PERIOD):
        classify.return_value = ("", [{"function": {"name": "money_summary", "arguments": "{}"}}])
        answer.return_value = "Here it is."
        return env.post("/api/v1/ask", json={"question": "What was my profit?"})


# name -> (call, what a locked manager must not get, kind)
#   kind "json": 200 and none of the keys anywhere;  "file": 403 for a locked manager
CASES = {
    "catalog list": (lambda e: e.get("/api/v1/catalog/items"), {"cost_price_paise"}, "json"),
    "catalog item": (lambda e: e.get(f"/api/v1/catalog/items/{ITEM}"), {"cost_price_paise"}, "json"),
    "catalog create": (lambda e: e.post("/api/v1/catalog/items", json={"name": "New", "price_paise": 100,
                                                                      "cost_price_paise": 50}), {"cost_price_paise"}, "json"),
    "catalog edit": (lambda e: e.patch(f"/api/v1/catalog/items/{ITEM}", json={"name": "Kanchi pattu"}),
                     {"cost_price_paise"}, "json"),
    "reports overview": (lambda e: e.get(f"/api/v1/reports/overview?{Q}"), PROFIT_KEYS, "json"),
    "reports money": (lambda e: e.get(f"/api/v1/reports/money?{Q}"), PROFIT_KEYS, "json"),
    "reports items": (lambda e: e.get(f"/api/v1/reports/items?{Q}"), PROFIT_KEYS, "json"),
    **{f"reports {tab}.csv": ((lambda e, tab=tab: e.get(f"/api/v1/reports/{tab}.csv?{Q}")), PROFIT_KEYS, "csv")
       for tab in reports_csv.TABS},
    "accountant.xlsx": (lambda e: e.get("/api/v1/reports/money/accountant.xlsx?month=2026-10"), set(), "file"),
    "accountant.pdf": (lambda e: e.get("/api/v1/reports/money/accountant.pdf?month=2026-10"), set(), "file"),
    "home today": (lambda e: e.get("/api/v1/home/today"), set(), "home"),
    "expenses": (lambda e: e.get("/api/v1/expenses?month=2026-10"), {"_any_amount"}, "json"),
    "expenses excel": (lambda e: e.get("/api/v1/expenses/excel?month=2026-10"), set(), "file"),
    "expense bill": (lambda e: e.get("/api/v1/expenses/e1/bill"), set(), "file"),
    "suppliers": (lambda e: e.get("/api/v1/purchases/suppliers"), {"_any_amount"}, "json"),
    "supplier reorder": (lambda e: e.get(f"/api/v1/purchases/suppliers/{PO}/reorder"), {"_any_amount"}, "json"),
    "stock-in history": (lambda e: e.get("/api/v1/purchases/stock-in"), {"_any_amount"}, "json"),
    "purchase register": (lambda e: e.get("/api/v1/purchases/register.csv?month=2026-09"), set(), "file"),
    "purchase orders": (lambda e: e.get("/api/v1/purchases/orders"), {"_any_amount"}, "json"),
    "reorder suggestions": (lambda e: e.get("/api/v1/purchases/suggestions"), {"_any_amount"}, "json"),
    "purchase order": (lambda e: e.get(f"/api/v1/purchases/orders/{PO}"), {"_any_amount"}, "json"),
    "purchase order pdf": (lambda e: e.get(f"/api/v1/purchases/orders/{PO}/pdf"), set(), "file"),
    "purchase order remind": (lambda e: e.get(f"/api/v1/purchases/orders/{PO}/remind"), {"_any_amount"}, "json"),
    "purchase options": (lambda e: e.get("/api/v1/purchases/options"), {"_any_amount"}, "json"),
    "batches": (lambda e: e.get("/api/v1/stock/batches"), BATCH_MONEY, "json"),
    "item batches": (lambda e: e.get(f"/api/v1/stock/items/{ITEM}/batches"), BATCH_MONEY, "json"),
    "stock counts": (lambda e: e.get("/api/v1/stock/counts"), COUNT_MONEY, "json"),
    "ask money": (_ask, ASK_MONEY, "ask"),
}
CSV_PERMS = MANAGER + ["leads.download"]  # a report CSV also needs "Download lists"
HIDES_FLAG = {"catalog item", "catalog create", "catalog edit", "expenses", "suppliers", "stock-in history",
              "purchase orders", "reorder suggestions", "purchase order", "purchase options", "batches", "stock counts"}


def _manager_for(name):
    return ctx("manager", CSV_PERMS if name.endswith(".csv") else MANAGER)


def _body(r):
    if r.headers.get("content-type", "").startswith("application/json"):
        return r.json()
    return r.text if r.headers.get("content-type", "").startswith("text/") else r.content.hex()


def _ask_data(r):
    return r.json()["data"]


@pytest.mark.parametrize("name", list(CASES))
def test_switch_on_hides_costs_from_a_manager(env, name):
    call, keys, kind = CASES[name]
    switch(env, True)
    env.holder["ctx"] = _manager_for(name)
    r = call(env)
    if kind == "file":
        assert r.status_code == 403 and r.json()["detail"] == LOCKED
        return
    assert r.status_code == 200, r.text
    if kind == "csv":
        for k in PROFIT_KEYS:
            assert reports_csv.label(k) not in r.text
        return
    if kind == "home":
        body = r.json()
        assert "profit_month" not in body["boxes"] and "expenses_today" not in body["boxes"]
        assert "profit_month" not in body["available"] and "expenses_today" not in body["available"]
        return
    body = _ask_data(r) if kind == "ask" else r.json()
    found = amount_keys(body) if keys == {"_any_amount"} else keys_in(body) & keys
    assert not found, f"{name} still gives {found}"
    if name in HIDES_FLAG:
        assert body["costs_hidden"] is True
    if name == "catalog list":  # each row says so, as for staff without Orders view
        assert body["data"] and all(row["costs_hidden"] is True for row in body["data"])


@pytest.mark.parametrize("name", list(CASES))
def test_switch_on_owner_sees_everything(env, name):
    call, _keys, _kind = CASES[name]
    env.holder["ctx"] = ctx("owner", ())
    before = call(env)
    switch(env, True)
    after = call(env)
    assert after.status_code == before.status_code == 200, after.text
    if name.startswith("catalog create"):  # each create makes a new row: compare without the new id
        assert "cost_price_paise" in after.json() and "costs_hidden" not in after.json()
        return
    assert _body(after) == _body(before)


def _where_money_is(name, body):
    """The money a manager sees with the switch off (so the ON test above proves something)."""
    _call, keys, kind = CASES[name]
    if kind == "ask":
        return keys_in(_ask_data_from(body)) & keys
    if kind in ("json",) and keys != {"_any_amount"}:
        return keys_in(body) & keys
    if kind == "json":
        return amount_keys(body)
    return {"n/a"}


def _ask_data_from(body):
    return body["data"]


MONEY_WHEN_OFF = {"catalog list", "catalog item", "catalog create", "catalog edit", "reports overview", "reports money",
                  "expenses", "suppliers", "stock-in history", "purchase orders", "reorder suggestions", "purchase order",
                  "purchase options", "batches", "item batches", "stock counts", "ask money"}


@pytest.mark.parametrize("name", list(CASES))
def test_switch_off_manager_still_sees_costs(env, name):
    call, _keys, kind = CASES[name]
    env.holder["ctx"] = _manager_for(name)
    r = call(env)
    assert r.status_code == 200, r.text
    if name in MONEY_WHEN_OFF:
        assert _where_money_is(name, r.json()), f"{name} has no money even with the switch off"
    if kind == "json" and isinstance(r.json(), dict):
        assert "costs_hidden" not in r.json()
    if kind == "home":
        assert "profit_month" in r.json()["boxes"] and "expenses_today" in r.json()["boxes"]


def _off_bodies(env) -> dict:
    """Every OFF-manager answer (never-saved switch), deterministic. Creates are left out (a new id each run)."""
    out = {}
    for name, (call, _keys, _kind) in CASES.items():
        if name == "catalog create":
            continue
        env.holder["ctx"] = _manager_for(name)
        r = call(env)
        out[name] = {"status": r.status_code, "body": _body(r)}
    return out


@pytest.mark.parametrize("saved", [None, False, "unreadable"])
def test_off_is_unchanged(env, saved):
    """Never saved, saved OFF, or a row that can't be read: every answer is the one recorded before P119."""
    if saved is False:
        switch(env, False)
    elif saved == "unreadable":
        env.db.add("app_settings", tenant_id=T1, key=cp.SETTING_KEY, value="{oops", is_secret=False)
    bodies = _off_bodies(env)
    if saved is None and os.environ.get("COST_PRIVACY_RECORD") == "1":
        GOLDEN.write_text(json.dumps(bodies, indent=1, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    recorded = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert set(bodies) == set(recorded)
    for name in bodies:
        assert json.loads(json.dumps(bodies[name], sort_keys=True)) == recorded[name], name


def test_switch_applies_on_the_very_next_request(env):
    env.holder["ctx"] = ctx()  # the same ctx object each request, as the per-user cache hands back
    assert "cost_price_paise" in env.get(f"/api/v1/catalog/items/{ITEM}").json()
    switch(env, True)
    assert "cost_price_paise" not in env.get(f"/api/v1/catalog/items/{ITEM}").json()
    switch(env, False)
    assert "cost_price_paise" in env.get(f"/api/v1/catalog/items/{ITEM}").json()


@pytest.mark.parametrize("on", [False, True])
def test_staff_without_deals_view_unchanged(env, on):
    """The old rule (no Orders view: no cost, no value) still applies whatever the switch says."""
    switch(env, on)
    env.holder["ctx"] = ctx("staff", ["catalog.view", "catalog.manage"])
    item = env.get(f"/api/v1/catalog/items/{ITEM}").json()
    assert "cost_price_paise" not in item and item["costs_hidden"] is True
    batches = env.get("/api/v1/stock/batches").json()
    assert not keys_in(batches) & BATCH_MONEY and batches["costs_hidden"] is True
    counts = env.get("/api/v1/stock/counts").json()
    assert not keys_in(counts) & COUNT_MONEY and counts["costs_hidden"] is True
    assert env.get("/api/v1/purchases/suppliers").status_code == 403  # still needs purchases.view
    assert env.get("/api/v1/expenses?month=2026-10").status_code == 403


def test_locked_manager_cost_write_ignored(env):
    switch(env, True)
    env.holder["ctx"] = ctx()
    r = env.patch(f"/api/v1/catalog/items/{ITEM}", json={"cost_price_paise": 1, "name": "Kanchi pattu silk"})
    assert r.status_code == 200 and "cost_price_paise" not in r.json()
    row = next(i for i in env.db.rows("catalog_items") if i["id"] == ITEM)
    assert row["cost_price_paise"] == 620_000 and row["name"] == "Kanchi pattu silk"


def test_locked_staff_can_still_write(env):
    """The pages stay usable: typing an expense and receiving stock still work, without amounts back."""
    switch(env, True)
    env.holder["ctx"] = ctx()
    r = env.post("/api/v1/expenses", json={"label": "Tea", "amount_paise": 2_000})
    assert r.status_code == 200 and "amount_paise" not in r.json() and r.json()["costs_hidden"] is True
    r = env.post("/api/v1/purchases/stock-in", json={"lines": []})
    assert r.status_code == 200 and not amount_keys(r.json()) and r.json()["pieces_in"] == 2


def test_ask_money_tool_still_offered_when_locked(env):
    from app.routes.ask import _tools_for
    switch(env, True)
    names = {t["function"]["name"] for t in _tools_for(ctx())}
    assert "money_summary" in names  # sales still answer; profit / cost / expenses are left out of the data
    body = _ask(env).json()
    assert body["data"]["profit_hidden"] is True and "sales_paise" in body["data"]["period"]


def test_mcp_owner_only_still():
    """Anril AI connector: only a business's owner can connect, so cost prices there never reach staff."""
    from app.services import client_claude
    db = FakeSupabase()
    db.add("tenant_users", tenant_id=T1, user_id="staff-1", role="manager")
    db.add("tenants", id=T1, name="Shop", status="active", enabled_features=[client_claude.FEATURE])
    assert client_claude.owner_seat(db, "staff-1") == (None, "not_owner")


# ── fix round 1: a locked person's stock-in never sets the Catalogue cost; "Stop repeating" needs no amount ──

@pytest.mark.parametrize("role,on,keeps", [("manager", True, True), ("manager", False, False), ("owner", True, False)])
def test_stock_in_route_keeps_catalogue_cost_only_when_locked(env, monkeypatch, role, on, keeps):
    from app.services import purchases as svc
    seen = {}

    def fake(db, tenant_id, data, user_id, keep_catalog_cost=False):
        seen["keep"] = keep_catalog_cost
        return {"id": "b9", "pieces_in": 1, "damaged_aside": 0, "waiting": []}
    monkeypatch.setattr(svc, "stock_in", fake)
    switch(env, on)
    env.holder["ctx"] = ctx(role, () if role == "owner" else MANAGER)
    assert env.post("/api/v1/purchases/stock-in", json={"lines": []}).status_code == 200
    assert seen["keep"] is keeps


def test_locked_stop_repeating_needs_no_amount_and_keeps_the_saved_one(env, monkeypatch):
    from app.services import expenses as ex
    rid = "33333333-3333-3333-3333-333333333333"
    env.db.add("expense_repeats", id=rid, tenant_id=T1, category="rent", label="Rent", amount_paise=1_500_000,
               method="bank", day_of_month=5, active=True)
    switch(env, True)
    env.holder["ctx"] = ctx()
    r = env.put(f"/api/v1/expenses/repeats/{rid}", json={"category": "rent", "label": "Rent", "day_of_month": 5,
                                                         "amount_paise": 0, "active": False})
    assert r.status_code == 200, r.text
    assert "amount_paise" not in r.json() and r.json()["active"] is False
    row = env.db.rows("expense_repeats")[0]
    assert row["active"] is False and row["amount_paise"] == 1_500_000
    # switch off: the amount is required and saved, as before
    switch(env, False)
    r = env.put(f"/api/v1/expenses/repeats/{rid}", json={"category": "rent", "day_of_month": 5, "amount_paise": 0})
    assert r.status_code == 400
    r = env.put(f"/api/v1/expenses/repeats/{rid}", json={"category": "rent", "day_of_month": 5, "amount_paise": 1_600_000})
    assert r.status_code == 200 and env.db.rows("expense_repeats")[0]["amount_paise"] == 1_600_000
    assert ex.save_repeat  # the real service ran (not stubbed in this file)
