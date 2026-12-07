"""P112: the read-only "what each role can do" grid and each person's "Works in". Display only: no permission changes."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.main import app
from app.services.rbac import DEFAULT_TEAM_LEADER_PERMISSIONS, DEFAULT_TELECALLER_PERMISSIONS
from app.services.team_list_extras import GRID_ROWS, role_grid, works_in

CTX = {"tenant_id": "tenant-1", "role": "owner", "user_id": "owner-1", "caller_id": None, "permissions": ["roles.manage"]}
KEYS = ["money", "reports", "refund", "price", "download", "ai"]


def test_grid_rows_are_exactly_the_agreed_six():
    assert [r["key"] for r in GRID_ROWS] == KEYS
    assert [r["label"] for r in GRID_ROWS] == [
        "See money", "See reports", "Refund / cancel", "Change price", "Download customers", "Change AI agent"]


def test_owner_grid_all_true():
    assert role_grid({"slug": "owner", "permissions": []}) == {k: True for k in KEYS}


def test_telecaller_grid():
    # The default telecaller sees money on Deals and Home (deals.view) but not reports.
    assert role_grid({"slug": "telecaller", "permissions": DEFAULT_TELECALLER_PERMISSIONS}) == {
        "money": True, "reports": False, "refund": False, "price": False, "download": False, "ai": False}


def test_team_leader_grid():
    assert role_grid({"slug": "team_leader", "permissions": DEFAULT_TEAM_LEADER_PERMISSIONS}) == {
        "money": True, "reports": False, "refund": False, "price": False, "download": False, "ai": False}


def test_custom_role_named_owner_is_not_the_owner():
    role = {"name": "Owner", "slug": None, "permissions": ["conversations.view"]}
    assert not any(role_grid(role).values())
    assert works_in(role) == ["Chats"]


def test_money_is_orders_and_reports_is_analytics():
    assert role_grid({"permissions": ["deals.view"]})["money"] is True
    assert role_grid({"permissions": ["deals.view"]})["reports"] is False
    assert role_grid({"permissions": ["analytics.view"]})["money"] is False
    assert role_grid({"permissions": ["analytics.view"]})["reports"] is True


def test_manage_implies_view():
    assert role_grid({"permissions": ["deals.manage"]})["money"] is True


def test_works_in_owner_all():
    assert works_in({"slug": "owner"}) == ["All"]


def test_works_in_order():
    assert works_in({"permissions": ["leads.view", "conversations.view"]}) == ["Chats", "Leads"]
    assert works_in({"permissions": ["analytics.view", "purchases.view", "deals.manage", "telecalling.dialer", "leads.manage", "conversations.reply"]}) == [
        "Chats", "Leads", "Calls", "New bill", "Stock", "Reports"]
    assert works_in({"permissions": []}) == []


class TestEndpoints(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "owner-1"}
        app.dependency_overrides[get_tenant_and_role] = lambda: CTX

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.routes.rbac.ensure_team_leader_role")
    @patch("app.routes.rbac.ensure_default_roles")
    @patch("app.routes.rbac.get_supabase")
    def test_roles_carry_grid(self, db_factory, *_):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.order.return_value.execute.return_value = MagicMock(
            data=[{"id": "r1", "name": "Manager", "permissions": ["deals.manage", "analytics.view", "deals.refund"]}])
        db_factory.return_value = db
        body = TestClient(app).get("/api/v1/rbac/roles").json()
        assert body["grid_rows"] == [{"key": r["key"], "label": r["label"]} for r in GRID_ROWS]
        assert body["data"][0]["grid"] == {"money": True, "reports": True, "refund": True, "price": False, "download": False, "ai": False}

    @patch("app.services.team_list_extras.build", return_value={"leave": {}, "sales": None})
    @patch("app.routes.rbac.teams_led_by_user", return_value={})
    @patch("app.routes.rbac.team_by_caller", return_value={})
    @patch("app.routes.rbac._active_telecaller_count", return_value=0)
    @patch("app.routes.rbac._telecaller_seat_limit", return_value=5)
    @patch("app.routes.rbac._role_map")
    @patch("app.routes.rbac.ensure_team_leader_role")
    @patch("app.routes.rbac.ensure_default_roles")
    @patch("app.routes.rbac.get_supabase")
    def test_users_carry_works_in(self, db_factory, _d, _t, role_map, *_rest):
        role_map.return_value = {"r1": {"id": "r1", "name": "Agent", "permissions": ["conversations.view", "leads.view"]}}
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.order.return_value.execute.return_value = MagicMock(data=[
            {"user_id": "u1", "role": "agent", "role_id": "r1", "full_name": "Asha", "created_at": "2026-01-01"},
            {"user_id": "owner-1", "role": "owner", "role_id": None, "full_name": "Boss", "created_at": "2026-01-01"},
        ])
        db_factory.return_value = db
        res = TestClient(app).get("/api/v1/rbac/users")
        assert res.status_code == 200, res.text
        by_id = {u["user_id"]: u for u in res.json()["data"]}
        assert by_id["u1"]["works_in"] == ["Chats", "Leads"]
        assert by_id["owner-1"]["works_in"] == ["All"]

    @patch("app.routes.rbac.owner_only_on", return_value=True)
    @patch("app.routes.rbac.ensure_team_leader_role")
    @patch("app.routes.rbac.ensure_default_roles")
    @patch("app.routes.rbac.get_supabase")
    def test_roles_carry_the_cost_switch(self, db_factory, _d, _t, switch):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.order.return_value.execute.return_value = MagicMock(data=[])
        db_factory.return_value = db
        body = TestClient(app).get("/api/v1/rbac/roles").json()
        assert body["costs_owner_only"] is True
        switch.assert_called_once_with(db, "tenant-1")
