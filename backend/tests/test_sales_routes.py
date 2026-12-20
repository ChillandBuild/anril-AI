"""Sales routes under Catalogue > Offers (docs/plans/offers.md D2)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from tests.fake_supabase import FakeSupabase

T1 = "aaaaaaaa-0000-0000-0000-000000000001"
ITEM = "cccccccc-0000-0000-0000-000000000001"
NOW = datetime.now(timezone.utc)


@pytest.fixture
def client():
    db = FakeSupabase()
    db.add("catalog_items", id=ITEM, tenant_id=T1, name="Silk saree", price_paise=100000)
    ctx = {"tenant_id": T1, "role": "owner", "user_id": "user-1", "permissions": []}
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
    app.dependency_overrides[get_tenant_id] = lambda: T1
    app.dependency_overrides[get_tenant_and_role] = lambda: ctx
    with patch("app.routes.catalog.get_supabase", return_value=db):
        yield TestClient(app), db, ctx
    app.dependency_overrides.clear()


def body(**kw):
    return {"name": "Diwali", "pct": 20, "item_ids": [ITEM], "starts_at": NOW.isoformat(),
            "ends_at": (NOW + timedelta(days=2)).isoformat(), **kw}


def test_create_list_edit_delete(client):
    c, db, _ = client
    r = c.post("/api/v1/catalog/sales", json=body())
    assert r.status_code == 200 and r.json()["sale"]["created_by"] == "user-1"
    sid = r.json()["sale"]["id"]
    assert c.get("/api/v1/catalog/sales").json()["sales"][0]["live"] is True
    assert c.patch(f"/api/v1/catalog/sales/{sid}", json=body(pct=30)).json()["sale"]["pct"] == 30
    assert c.delete(f"/api/v1/catalog/sales/{sid}").status_code == 200 and db.rows("sales") == []
    assert c.delete(f"/api/v1/catalog/sales/{sid}").status_code == 404


def test_a_bad_sale_says_why(client):
    c, _, _ = client
    r = c.post("/api/v1/catalog/sales", json=body(pct=0))
    assert r.status_code == 400 and r.json()["detail"] == "Pick a % from 1 to 90"


def test_staff_without_catalogue_manage_cannot_change_sales(client):
    c, _, ctx = client
    ctx.update(role="agent", permissions=["catalog.read"])
    assert c.post("/api/v1/catalog/sales", json=body()).status_code == 403
