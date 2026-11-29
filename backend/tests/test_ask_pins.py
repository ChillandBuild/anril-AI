"""Ask: pinned questions per business (question text only)."""
import json

import pytest
from fastapi.testclient import TestClient

from fake_supabase import FakeSupabase
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.main import app


def ctx(tenant="t1", role="staff", perms=("analytics.view",)):
    return {"tenant_id": tenant, "user_id": "u1", "role": role, "caller_id": None, "permissions": list(perms)}


@pytest.fixture
def client(monkeypatch):
    db = FakeSupabase()
    monkeypatch.setattr("app.routes.ask.get_supabase", lambda: db)
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    holder = {"ctx": ctx(role="owner")}
    app.dependency_overrides[get_tenant_and_role] = lambda: holder["ctx"]
    c = TestClient(app)
    c.holder, c.db = holder, db
    yield c
    app.dependency_overrides.clear()


def put(client, pins):
    return client.put("/api/v1/ask/pins", json={"pins": pins})


def test_save_clean_and_read(client):
    r = put(client, ["  How many hot chats? ", "how many hot chats?", "Sales this week", "How many hot chats?"])
    assert r.status_code == 200
    assert client.get("/api/v1/ask/pins").json() == {"pins": ["How many hot chats?", "Sales this week"]}
    stored = client.db.rows("app_settings")[0]
    assert stored["key"] == "report_pins" and json.loads(stored["value"]) == ["How many hot chats?", "Sales this week"]


def test_six_pins_is_400(client):
    assert put(client, [f"Question number {i}" for i in range(6)]).status_code == 400


def test_bad_lengths_are_400(client):
    assert put(client, ["ab"]).status_code == 400
    assert put(client, ["x" * 201]).status_code == 400
    assert put(client, ["   ", "Good question here"]).status_code == 400


def test_staff_reads_but_cannot_write(client):
    put(client, ["Sales this week"])
    client.holder["ctx"] = ctx()
    assert client.get("/api/v1/ask/pins").json()["pins"] == ["Sales this week"]
    assert put(client, ["Another one"]).status_code == 403
    client.holder["ctx"] = ctx(perms=("analytics.view", "settings.manage"))
    assert put(client, ["Another one"]).status_code == 200


def test_needs_analytics_view(client):
    client.holder["ctx"] = ctx(perms=())
    assert client.get("/api/v1/ask/pins").status_code == 403


def test_other_business_cannot_see_pins(client):
    put(client, ["Sales this week"])
    client.holder["ctx"] = ctx(tenant="t2", role="owner")
    assert client.get("/api/v1/ask/pins").json() == {"pins": []}
