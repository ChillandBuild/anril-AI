"""P113 Activity log (wave 6): cash closings, downloads, price and stock changes, and lead moves / shared
call tips, on Team & roles > Activity log.

Who sees what:
- day.closed is a money row: only the owner and people with deals.view.
- downloads and stock rows: everyone who can open the Activity log (roles.view); without deals.view
  every rupee key (*_paise) is taken out of their metadata and the row says amounts_hidden.
- with "Only I can see cost price and profit" ON, a deals.view non-owner also loses the cost / value /
  loss / gain / profit keys (stock count loss and gain).
- lead moves and shared tips ("leads"): the owner and team.manage.
- claude.* rows stay owner only.
Price and stock edits on the Catalogue write one best-effort row each."""
import json
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from app.routes import rbac as rbac_routes
from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
ITEM = str(uuid.uuid5(uuid.NAMESPACE_URL, "wave6-item"))


def ctx(role="caller", permissions=("roles.view",)):
    return {"tenant_id": T1, "role": role, "user_id": "user-1", "caller_id": None, "permissions": list(permissions)}


OWNER = ctx("owner", [])
STAFF = ctx()  # roles.view only
MANAGER = ctx(permissions=("roles.view", "deals.view"))
LEADER = ctx(permissions=("roles.view", "team.manage"))


def _row(action, metadata, n, tenant=T1, **extra):
    return {"id": f"a{n}", "tenant_id": tenant, "actor_user_id": "user-1", "actor_role": "owner", "action": action,
            "target_type": extra.get("target_type", "x"), "target_id": extra.get("target_id"), "metadata": metadata,
            "created_at": f"2026-11-29T0{n % 10}:00:00+00:00"}


ROWS = [
    _row("day.closed", {"opening_paise": 100, "expected_paise": 50_000, "counted_paise": 49_800,
                        "difference_paise": -200}, 1),
    _row("leads.download", {"list": "Customers", "rows": 12, "filters": ["city"]}, 2),
    _row("catalog.price_changed", {"item_name": "Kurta", "from_paise": 980_000, "to_paise": 1_050_000}, 3),
    _row("stock.count_finished", {"changed": 4, "loss_paise": 30_000, "gain_paise": 1_000, "not_applied": 0,
                                  "nested": {"value_paise": 5, "pieces": 2}}, 4),
    _row("stock.corrected", {"item_name": "Kurta", "from": 5, "to": 3, "why": "Damaged"}, 5),
    _row("catalog.price_list", {"new_items": 0, "new_sizes": 0, "updated": 3, "skipped": 0}, 6),
    _row("auth.login", {"ip": "1.2.3.4"}, 7),
    _row("leads.move", {"moved": 5, "to": [{"name": "Priya", "count": 5}], "method": "live_board"}, 8),
    _row("call.tip_shared", {"caller_id": "c-priya"}, 9, target_type="call_log", target_id="call-1"),
    _row("claude.send_reply", {"text": "hi"}, 10),
    _row("order.refund", {"amount_paise": 5_000}, 11),
    _row("settings.updated", {"x": 1}, 12),  # never on this page
    _row("day.closed", {"difference_paise": 0}, 13, tenant=T2),  # another business
]


class AuditLogBase(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.rows("app_audit_logs").extend(json.loads(json.dumps(ROWS)))
        self.db.rows("callers").append({"id": "c-priya", "tenant_id": T1, "name": "Priya"})
        self.p = patch("app.routes.rbac.get_supabase", return_value=self.db)
        self.p.start()
        self.ctx = OWNER
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_and_role] = lambda: self.ctx
        self.client = TestClient(app)

    def tearDown(self):
        self.p.stop()
        app.dependency_overrides.clear()

    def switch_on(self):
        self.db.rows("app_settings").append({"tenant_id": T1, "key": "cost_privacy",
                                             "value": json.dumps({"owner_only": True})})

    def get(self, who, **params):
        self.ctx = who
        res = self.client.get("/api/v1/rbac/audit-log", params=params)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def by_action(self, body):
        return {r["action"]: r for r in body["data"]}


def _keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _keys(v)


class VisibilityTests(AuditLogBase):
    def test_no_deals_view_never_gets_day_closed(self):
        for params in ({}, {"type": "money"}, {"type": "money,stock"}):
            body = self.get(STAFF, **params)
            self.assertNotIn("day.closed", [r["action"] for r in body["data"]], params)
            self.assertNotIn("money", body["types"])

    def test_deals_view_sees_day_closed_amounts(self):
        body = self.get(MANAGER, type="money")
        day = self.by_action(body)["day.closed"]
        self.assertEqual(day["metadata"]["difference_paise"], -200)
        self.assertEqual(day["metadata"]["counted_paise"], 49_800)
        self.assertTrue(day["money"])
        self.assertNotIn("amounts_hidden", day)
        self.assertEqual(body["total"], 2)  # this business's closing + the refund; not the other business's

    def test_stock_rows_amounts_redacted_without_deals_view(self):
        body = self.get(STAFF, type="stock")
        rows = self.by_action(body)
        self.assertEqual(set(rows), {"catalog.price_changed", "stock.count_finished", "stock.corrected",
                                     "catalog.price_list"})
        for r in body["data"]:
            self.assertFalse([k for k in _keys(r) if k.endswith("_paise")], r)
            self.assertTrue(r["amounts_hidden"])
        self.assertEqual(rows["catalog.price_changed"]["metadata"], {"item_name": "Kurta"})
        self.assertEqual(rows["stock.count_finished"]["metadata"]["changed"], 4)
        self.assertEqual(rows["stock.count_finished"]["metadata"]["nested"], {"pieces": 2})
        self.assertEqual(rows["stock.corrected"]["metadata"]["to"], 3)

    def test_count_finished_cost_keys_hidden_when_locked(self):
        self.switch_on()
        rows = self.by_action(self.get(MANAGER))
        count = rows["stock.count_finished"]["metadata"]
        self.assertNotIn("loss_paise", count)
        self.assertNotIn("gain_paise", count)
        self.assertNotIn("value_paise", count["nested"])
        self.assertEqual(count["changed"], 4)
        # a selling price and the cash closing are not costs: still there for deals.view
        self.assertEqual(rows["catalog.price_changed"]["metadata"]["to_paise"], 1_050_000)
        self.assertEqual(rows["day.closed"]["metadata"]["difference_paise"], -200)

    def test_switch_off_deals_view_sees_count_amounts(self):
        count = self.by_action(self.get(MANAGER))["stock.count_finished"]["metadata"]
        self.assertEqual(count["loss_paise"], 30_000)

    def test_owner_sees_everything(self):
        self.switch_on()
        body = self.get(OWNER)
        rows = self.by_action(body)
        self.assertEqual(set(rows), {r["action"] for r in ROWS if r["tenant_id"] == T1} - {"settings.updated"})
        self.assertEqual(rows["stock.count_finished"]["metadata"]["loss_paise"], 30_000)
        self.assertEqual(rows["day.closed"]["metadata"]["expected_paise"], 50_000)
        self.assertFalse(any("amounts_hidden" in r for r in body["data"]))
        self.assertEqual(body["types"], ["team", "roles", "login", "downloads", "stock", "money", "leads", "claude", "owner_wa"])

    def test_comma_types(self):
        rows = self.by_action(self.get(STAFF, type="login,downloads"))
        self.assertEqual(set(rows), {"auth.login", "leads.download"})
        self.ctx = STAFF
        res = self.client.get("/api/v1/rbac/audit-log", params={"type": "login,bogus"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["detail"], "Unknown type.")

    def test_today_is_an_indian_day(self):
        self.db.rows("app_audit_logs").extend([
            _row("auth.login", {}, 20) | {"created_at": "2026-11-28T18:29:00+00:00"},  # 28 Nov 23:59 IST
            _row("auth.login", {}, 21) | {"created_at": "2026-11-28T18:31:00+00:00"},  # 29 Nov 00:01 IST
        ])
        ids = {r["id"] for r in self.get(OWNER, type="login", date_from="2026-11-29", date_to="2026-11-29")["data"]}
        self.assertIn("a21", ids)
        self.assertNotIn("a20", ids)
        self.ctx = OWNER
        res = self.client.get("/api/v1/rbac/audit-log", params={"date_from": "2026-02-31"})
        self.assertEqual(res.status_code, 400)

    def test_kinds_not_allowed_are_dropped_and_none_left_is_empty(self):
        rows = self.by_action(self.get(STAFF, type="money,downloads"))
        self.assertEqual(set(rows), {"leads.download"})
        body = self.get(STAFF, type="money")
        self.assertEqual((body["data"], body["total"]), ([], 0))

    def test_claude_still_owner_only(self):
        everyone = ctx(permissions=("roles.manage", "deals.view", "team.manage"))
        self.assertNotIn("claude.send_reply", self.by_action(self.get(everyone)))
        self.assertEqual(self.get(everyone, type="claude")["data"], [])
        self.assertNotIn("claude", self.get(everyone)["types"])
        self.assertIn("claude.send_reply", self.by_action(self.get(OWNER, type="claude")))


class CostSwitchRowTests(AuditLogBase):
    def test_cost_switch_row_is_a_money_row(self):
        self.db.rows("app_audit_logs").append(_row("settings.cost_privacy", {"on": True}, 14,
                                                   target_type="app_settings", target_id="cost_privacy"))
        for who in (OWNER, MANAGER):
            row = self.by_action(self.get(who, type="money")).get("settings.cost_privacy")
            self.assertIsNotNone(row, who)
            self.assertTrue(row["money"])
            self.assertIs(row["metadata"]["on"], True)
        self.assertNotIn("settings.cost_privacy", [r["action"] for r in self.get(STAFF)["data"]])


class LeadMoveTests(AuditLogBase):
    def test_owner_and_team_manage_see_lead_moves_and_shared_tips(self):
        for who in (OWNER, LEADER):
            rows = self.by_action(self.get(who, type="leads"))
            self.assertEqual(set(rows), {"leads.move", "call.tip_shared"})
            self.assertEqual(rows["leads.move"]["metadata"]["to"], [{"name": "Priya", "count": 5}])
            self.assertEqual(rows["call.tip_shared"]["metadata"]["caller_name"], "Priya")

    def test_without_team_manage_no_lead_moves(self):
        for who in (STAFF, MANAGER):
            body = self.get(who)
            self.assertNotIn("leads", body["types"])
            self.assertFalse({"leads.move", "call.tip_shared"} & set(self.by_action(body)))
            self.assertEqual(self.get(who, type="leads")["data"], [])

    def test_tip_name_from_another_business_is_never_used(self):
        self.db.rows("callers")[0]["tenant_id"] = T2
        rows = self.by_action(self.get(OWNER, type="leads"))
        self.assertNotIn("caller_name", rows["call.tip_shared"]["metadata"])


class RedactUnitTests(unittest.TestCase):
    def test_no_deals_view_strips_every_rupee_key(self):
        row = {"action": "stock.count_finished", "metadata": {"loss_paise": 1, "lines": [{"cost_paise": 2, "n": 1}]}}
        out = rbac_routes.redact_audit_row(row, STAFF, locked=False)
        self.assertEqual(out["metadata"], {"lines": [{"n": 1}]})
        self.assertTrue(out["amounts_hidden"])
        self.assertIn("loss_paise", row["metadata"])  # the input is not changed

    def test_locked_deals_view_keeps_selling_price(self):
        row = {"action": "catalog.price_changed", "metadata": {"from_paise": 1, "to_paise": 2, "cost_price_paise": 3,
                                                               "profit_paise": 4}}
        out = rbac_routes.redact_audit_row(row, MANAGER, locked=True)
        self.assertEqual(out["metadata"], {"from_paise": 1, "to_paise": 2})
        self.assertNotIn("amounts_hidden", out)


# ── the writes on the Catalogue ──────────────────────────────────────────────

class CatalogWriteBase(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.rows("catalog_items").append({"id": ITEM, "tenant_id": T1, "name": "Kurta", "price_paise": 980_000,
                                              "cost_price_paise": 500_000, "stock_quantity": 5,
                                              "item_type": "product"})

        def apply(params):
            return [{"ok": True, "quantity_after": 3, "tracked": True}]

        self.db.rpc_handlers["apply_stock_movement"] = apply
        self.db.rpc_handlers["apply_variant_stock_movement"] = apply
        self.p = patch("app.routes.catalog.get_supabase", return_value=self.db)
        self.p.start()
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_id] = lambda: T1
        app.dependency_overrides[get_tenant_and_role] = lambda: OWNER
        self.client = TestClient(app)

    def tearDown(self):
        self.p.stop()
        app.dependency_overrides.clear()

    def audits(self, action):
        return [r for r in self.db.rows("app_audit_logs") if r["action"] == action]


class PriceChangeTests(CatalogWriteBase):
    def test_price_change_writes_one_row(self):
        res = self.client.patch(f"/api/v1/catalog/items/{ITEM}", json={"price_paise": 1_050_000})
        self.assertEqual(res.status_code, 200, res.text)
        rows = self.audits("catalog.price_changed")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tenant_id"], T1)
        self.assertEqual((rows[0]["target_type"], rows[0]["target_id"]), ("catalog_item", ITEM))
        self.assertEqual(rows[0]["metadata"], {"item_name": "Kurta", "from_paise": 980_000, "to_paise": 1_050_000})

        self.client.patch(f"/api/v1/catalog/items/{ITEM}", json={"price_paise": 1_050_000})  # same price
        self.client.patch(f"/api/v1/catalog/items/{ITEM}", json={"cost_price_paise": 600_000})  # cost only
        self.client.patch(f"/api/v1/catalog/items/{ITEM}", json={"name": "Kurta 2"})  # no price at all
        self.assertEqual(len(self.audits("catalog.price_changed")), 1)
        self.assertFalse([r for r in self.db.rows("app_audit_logs") if "cost_price_paise" in r["metadata"]])

    def test_variant_price_change_writes_one_row_per_changed_variant(self):
        self.db.rows("catalog_item_variants").extend([
            {"id": "v-m", "tenant_id": T1, "catalog_item_id": ITEM, "size": "M", "colour": "Red",
             "stock_quantity": 0, "price_paise": 100},
            {"id": "v-l", "tenant_id": T1, "catalog_item_id": ITEM, "size": "L", "colour": "Red",
             "stock_quantity": 0, "price_paise": 100},
        ])
        with patch("app.routes.catalog.list_variants", new=AsyncMock(return_value={"variants": []})):
            res = self.client.put(f"/api/v1/catalog/items/{ITEM}/variants", json={
                "sizes": ["M", "L"], "colours": ["Red"],
                "cells": [{"size": "M", "colour": "Red", "stock": 0, "price_paise": 150},
                          {"size": "L", "colour": "Red", "stock": 0, "price_paise": 100}],
            })
        self.assertEqual(res.status_code, 200, res.text)
        rows = self.audits("catalog.price_changed")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["metadata"], {"item_name": "Kurta", "variant": "M Red", "from_paise": 100,
                                               "to_paise": 150})


class CorrectStockTests(CatalogWriteBase):
    def test_correct_stock_writes_row(self):
        with patch("app.routes.catalog.item_detail", new=AsyncMock(return_value={"ok": True})):
            res = self.client.post(f"/api/v1/catalog/items/{ITEM}/correct-stock", json={"to": 3, "why": "damaged"})
        self.assertEqual(res.status_code, 200, res.text)
        rows = self.audits("stock.corrected")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["target_type"], rows[0]["target_id"]), ("catalog_item", ITEM))
        self.assertEqual(rows[0]["metadata"], {"item_name": "Kurta", "from": 5, "to": 3, "why": "Damaged"})

    def test_correct_variant_stock_names_the_variant(self):
        self.db.rows("catalog_item_variants").append({"id": "v-m", "tenant_id": T1, "catalog_item_id": ITEM,
                                                      "size": "M", "colour": "Red", "stock_quantity": 4})
        with patch("app.routes.catalog.item_detail", new=AsyncMock(return_value={"ok": True})):
            res = self.client.post(f"/api/v1/catalog/items/{ITEM}/correct-stock",
                                   json={"variant_id": "v-m", "to": 1, "why": "lost"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.audits("stock.corrected")[0]["metadata"],
                         {"item_name": "Kurta", "variant": "M Red", "from": 4, "to": 1, "why": "Lost"})

    def test_no_change_no_row(self):
        with patch("app.routes.catalog.item_detail", new=AsyncMock(return_value={"ok": True})):
            self.client.post(f"/api/v1/catalog/items/{ITEM}/correct-stock", json={"to": 5, "why": "count_wrong"})
        self.assertEqual(self.audits("stock.corrected"), [])

    def test_audit_failure_does_not_break_edit(self):
        with patch("app.routes.catalog.record_audit_event", side_effect=RuntimeError("audit down")), \
                patch("app.routes.catalog.item_detail", new=AsyncMock(return_value={"ok": True})):
            stock = self.client.post(f"/api/v1/catalog/items/{ITEM}/correct-stock", json={"to": 3, "why": "damaged"})
            price = self.client.patch(f"/api/v1/catalog/items/{ITEM}", json={"price_paise": 1_200_000})
        self.assertEqual(stock.status_code, 200, stock.text)
        self.assertEqual(price.status_code, 200, price.text)
        self.assertEqual(self.db.rows("catalog_items")[0]["price_paise"], 1_200_000)


if __name__ == "__main__":
    unittest.main()


def test_download_search_text_hidden_from_non_owner():
    from app.routes.rbac import redact_audit_row
    row = {"action": "leads.download", "metadata": {"rows": 3, "filters": {"search": "Priya 98765", "segment": "A"}}}
    staff = {"role": "staff", "permissions": ["roles.view", "deals.view"]}
    out = redact_audit_row(row, staff, locked=False)
    assert out["metadata"] == {"rows": 3, "filters": {"segment": "A"}}
    assert row["metadata"]["filters"]["search"] == "Priya 98765"  # the stored row is untouched
    owner = {"role": "owner", "permissions": []}
    assert redact_audit_row(row, owner, locked=False)["metadata"]["filters"]["search"] == "Priya 98765"
