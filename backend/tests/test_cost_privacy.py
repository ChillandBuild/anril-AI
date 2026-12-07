"""P119 "Only I can see cost price and profit": the switch store (services/cost_privacy.py), the
owner-only save on PUT /my-business/target, and the flags on GET /my-business/target and GET /team/me.

The switch is read per request and never kept on the cached ctx (get_tenant_and_role caches one ctx
object per user), so turning it on hides costs on the very next request."""
import json

import pytest
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.main import app
from app.services import cost_privacy as cp
from tests.fake_supabase import FakeSupabase

T = "t1"


def _ctx(role="manager", permissions=("deals.view", "purchases.view"), tenant=T):
    return {"tenant_id": tenant, "user_id": "u1", "role": role, "caller_id": None, "permissions": list(permissions)}


def _switch(db, on, tenant=T):
    db.add("app_settings", tenant_id=tenant, key=cp.SETTING_KEY, value=json.dumps({"owner_only": on}), is_secret=False)


@pytest.fixture
def db(monkeypatch):
    db = FakeSupabase()
    monkeypatch.setattr("app.services.cost_privacy.get_supabase", lambda: db)
    return db


# ── the helper ────────────────────────────────────────────────────────────────

def test_default_off(db):
    assert cp.owner_only_on(db, T) is False
    assert cp.costs_locked(_ctx()) is False


def test_owner_never_locked(db):
    _switch(db, True)
    assert cp.costs_locked(_ctx("owner", ())) is False


def test_manager_locked_when_on(db):
    _switch(db, True)
    assert cp.costs_locked(_ctx()) is True
    assert cp.costs_locked(_ctx(), db) is True
    assert cp.costs_locked(_ctx(tenant="t2")) is False  # another business's switch never applies


def test_unreadable_setting_is_off(db):
    db.add("app_settings", tenant_id=T, key=cp.SETTING_KEY, value="{not json", is_secret=False)
    assert cp.costs_locked(_ctx()) is False
    db.rows("app_settings")[0]["value"] = json.dumps({"owner_only": "yes"})  # only exactly true counts
    assert cp.costs_locked(_ctx()) is False

    class Broken:
        def table(self, _name):
            raise RuntimeError("database is down")
    assert cp.costs_locked(_ctx(), Broken()) is False


def test_ctx_not_mutated(db):
    _switch(db, True)
    ctx = _ctx()
    before = json.dumps(ctx, sort_keys=True)
    assert cp.costs_locked(ctx) is True
    assert json.dumps(ctx, sort_keys=True) == before


def test_switch_applies_next_request(db):
    ctx = _ctx()  # the same object, as the per-user ctx cache hands back
    assert cp.costs_locked(ctx) is False
    cp.set_owner_only(db, T, True)
    assert cp.costs_locked(ctx) is True
    cp.set_owner_only(db, T, False)
    assert cp.costs_locked(ctx) is False


def test_set_owner_only_writes_one_row(db):
    cp.set_owner_only(db, T, True)
    cp.set_owner_only(db, T, True)
    rows = [r for r in db.rows("app_settings") if r["key"] == cp.SETTING_KEY]
    assert len(rows) == 1 and json.loads(rows[0]["value"]) == {"owner_only": True}


# ── the routes ────────────────────────────────────────────────────────────────

@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr("app.routes.my_business.get_supabase", lambda: db)
    monkeypatch.setattr("app.routes.team.get_supabase", lambda: db)
    monkeypatch.setattr("app.services.login_log.note_login", lambda *a, **k: None)
    db.add("tenants", id=T, name="Shop", enabled_features=["whatsapp"])
    holder = {"ctx": _ctx("owner", ())}
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    app.dependency_overrides[get_tenant_and_role] = lambda: holder["ctx"]
    c = TestClient(app)
    c.holder = holder
    yield c
    app.dependency_overrides.clear()


def _audits(db):
    return [r for r in db.rows("app_audit_logs") if r["action"] == "settings.cost_privacy"]


def test_put_target_non_owner_403(client, db):
    client.holder["ctx"] = _ctx("manager", ["settings.manage", "deals.view", "purchases.view"])
    r = client.put("/api/v1/my-business/target", json={"monthly_paise": None, "costs_owner_only": True})
    assert r.status_code == 403
    assert db.rows("app_settings") == [] and _audits(db) == []


def test_put_target_saves_switch(client, db):
    r = client.put("/api/v1/my-business/target", json={"monthly_paise": None, "costs_owner_only": True})
    assert r.status_code == 200 and r.json()["costs_owner_only"] is True
    assert cp.owner_only_on(db, T) is True
    audits = _audits(db)
    assert len(audits) == 1 and audits[0]["metadata"] == {"on": True} and audits[0]["actor_role"] == "owner"
    # Saving the page again with the same value is not a change: no second row.
    client.put("/api/v1/my-business/target", json={"monthly_paise": None, "costs_owner_only": True})
    assert len(_audits(db)) == 1
    client.put("/api/v1/my-business/target", json={"monthly_paise": None, "costs_owner_only": False})
    assert cp.owner_only_on(db, T) is False and [a["metadata"] for a in _audits(db)] == [{"on": True}, {"on": False}]


def test_put_target_without_the_switch_leaves_it_alone(client, db):
    _switch(db, True)
    r = client.put("/api/v1/my-business/target", json={"monthly_paise": 500})
    assert r.status_code == 200 and r.json()["costs_owner_only"] is True
    assert cp.owner_only_on(db, T) is True and _audits(db) == []


def test_get_target_shows_the_switch(client, db):
    assert client.get("/api/v1/my-business/target").json()["costs_owner_only"] is False
    _switch(db, True)
    assert client.get("/api/v1/my-business/target").json()["costs_owner_only"] is True
    client.holder["ctx"] = _ctx("manager", ["settings.view"])  # staff see it read-only
    assert client.get("/api/v1/my-business/target").json()["costs_owner_only"] is True


def test_team_me_flag(client, db):
    assert client.get("/api/v1/team/me").json()["costs_owner_only"] is False  # owner, switch never saved
    client.holder["ctx"] = _ctx()
    assert client.get("/api/v1/team/me").json()["costs_owner_only"] is False  # manager, switch off
    _switch(db, True)
    assert client.get("/api/v1/team/me").json()["costs_owner_only"] is True   # manager, switch on
    client.holder["ctx"] = _ctx("owner", ())
    assert client.get("/api/v1/team/me").json()["costs_owner_only"] is False  # the owner sees everything


# ── fix round 1: the generic settings PATCH can't touch the switch ────────────

@pytest.fixture
def settings_client(db, monkeypatch):
    from fastapi import FastAPI

    from app.routes import app_settings
    monkeypatch.setattr(app_settings, "get_supabase", lambda: db)
    monkeypatch.setattr(app_settings, "record_audit_event", lambda *a, **k: None)

    async def no_check(_tenant_id):
        return None
    monkeypatch.setattr("app.services.consistency.run_check_safely", no_check)
    api = FastAPI()
    api.include_router(app_settings.router, prefix="/api/v1/settings")
    holder = {"ctx": _ctx("manager", ["settings.manage"])}
    api.dependency_overrides[app_settings.require_settings_manage] = lambda: holder["ctx"]
    api.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    c = TestClient(api)
    c.holder = holder
    return c


@pytest.mark.parametrize("value", ["", json.dumps({"owner_only": False}), "{}"])
@pytest.mark.parametrize("role", ["manager", "owner"])
def test_settings_patch_cannot_change_or_delete_the_switch(settings_client, db, value, role):
    settings_client.holder["ctx"] = _ctx(role, ["settings.manage"])
    _switch(db, True)
    r = settings_client.patch("/api/v1/settings/", json={"updates": {cp.SETTING_KEY: value}})
    assert r.status_code == 403
    assert cp.costs_locked(_ctx()) is True  # still on, row untouched
    r = settings_client.patch("/api/v1/settings/", json={"updates": {"business_name": "Shop", cp.SETTING_KEY: value}})
    assert r.status_code == 403 and not [x for x in db.rows("app_settings") if x["key"] == "business_name"]


def test_settings_patch_other_keys_unaffected(settings_client, db):
    _switch(db, True)
    r = settings_client.patch("/api/v1/settings/", json={"updates": {"business_name": "Shop"}})
    assert r.status_code == 200 and r.json()["updated"] == ["business_name"]
    assert cp.costs_locked(_ctx()) is True


def test_owner_turns_it_off_through_put_target_only(client, db):
    _switch(db, True)
    r = client.put("/api/v1/my-business/target", json={"monthly_paise": None, "costs_owner_only": False})
    assert r.status_code == 200 and cp.owner_only_on(db, T) is False


def test_no_audit_row_when_the_old_value_cannot_be_read(client, db, monkeypatch):
    real_table = db.table

    def flaky(name):
        if name == "app_settings" and not getattr(flaky, "done", False):
            flaky.done = True  # the first app_settings call after save_target is the read of the old value
            raise RuntimeError("read failed")
        return real_table(name)

    monkeypatch.setattr("app.services.sales_target.invalidate_cache", lambda *_a: None, raising=False)
    from app.routes import my_business
    monkeypatch.setattr(my_business.sales_target, "save_target", lambda *a, **k: {})
    monkeypatch.setattr(db, "table", flaky)
    r = client.put("/api/v1/my-business/target", json={"monthly_paise": None, "costs_owner_only": True})
    assert r.status_code == 200 and cp.owner_only_on(db, T) is True
    assert _audits(db) == []
