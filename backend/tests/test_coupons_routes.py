"""Coupon routes under Catalogue > Offers (docs/plans/offers.md D3)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from tests.fake_supabase import FakeSupabase

T1 = "aaaaaaaa-0000-0000-0000-000000000001"
NOW = datetime.now(timezone.utc)


@pytest.fixture
def client():
    db = FakeSupabase()
    ctx = {"tenant_id": T1, "role": "owner", "user_id": "user-1", "permissions": []}
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
    app.dependency_overrides[get_tenant_id] = lambda: T1
    app.dependency_overrides[get_tenant_and_role] = lambda: ctx
    with patch("app.routes.coupons.get_supabase", return_value=db):
        yield TestClient(app), db, ctx
    app.dependency_overrides.clear()


def body(**kw):
    return {"code": "diwali10", "kind": "pct", "value": 10, "starts_at": NOW.isoformat(),
            "ends_at": (NOW + timedelta(days=2)).isoformat(), **kw}


def test_create_list_edit_delete(client):
    c, db, _ = client
    r = c.post("/api/v1/coupons", json=body())
    assert r.status_code == 200 and r.json()["coupon"]["code"] == "DIWALI10"
    cid = r.json()["coupon"]["id"]
    assert c.get("/api/v1/coupons").json()["coupons"][0]["uses"] == 0
    assert c.patch(f"/api/v1/coupons/{cid}", json=body(value=15)).json()["coupon"]["value"] == 15
    assert c.delete(f"/api/v1/coupons/{cid}").status_code == 200 and db.rows("coupons") == []
    assert c.delete(f"/api/v1/coupons/{cid}").status_code == 404


def test_a_bad_code_says_why(client):
    c, _, _ = client
    r = c.post("/api/v1/coupons", json=body(code="a"))
    assert r.status_code == 400 and r.json()["detail"].startswith("A code is 3 to 20 letters")


def test_a_used_code_cannot_be_deleted(client):
    c, db, _ = client
    cid = c.post("/api/v1/coupons", json=body()).json()["coupon"]["id"]
    db.add("coupon_uses", tenant_id=T1, coupon_id=cid, lead_id="L1", deal_id="d1", discount_paise=100)
    r = c.delete(f"/api/v1/coupons/{cid}")
    assert r.status_code == 400 and "Switch it off instead" in r.json()["detail"]


def test_staff_without_catalogue_manage_cannot_see_or_change_codes(client):
    c, _, ctx = client
    ctx.update(role="agent", permissions=[])
    assert c.get("/api/v1/coupons").status_code == 403
    assert c.post("/api/v1/coupons", json=body()).status_code == 403


def test_staff_with_catalogue_rights_can_see_and_change_codes(client):
    c, _, ctx = client
    ctx.update(role="staff", permissions=["catalog.view"])
    assert c.get("/api/v1/coupons").status_code == 200
    assert c.post("/api/v1/coupons", json=body()).status_code == 403
    ctx.update(permissions=["catalog.manage"])
    assert c.post("/api/v1/coupons", json=body()).status_code == 200
