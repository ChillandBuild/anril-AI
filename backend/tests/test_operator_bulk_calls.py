"""Operator Console: the per-client Bulk Calls switch (GET and PATCH /operator/clients/{id}/bulk-calls).

Example: for AstroTamil the operator switches Bulk Calls on with caller id 917948568665 and 2000 answered
calls a month, then the AI agent on with 600 minutes. Turning the AI on while Bulk Calls is off is refused.
"""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.dependencies.system_admin import get_system_admin  # noqa: E402
from app.main import app  # noqa: E402
from app.routes import operator  # noqa: E402

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
URL = f"/api/v1/operator/clients/{TENANT}/bulk-calls"


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.upserted = db, table, None

    def select(self, *_a, **_k):
        return self

    def eq(self, *_a):
        return self

    def in_(self, *_a):
        return self

    def gte(self, *_a):
        return self

    def order(self, *_a):
        return self

    def range(self, *_a):
        return self

    def maybe_single(self):
        return self

    def upsert(self, row, on_conflict=None):
        self.upserted = (row, on_conflict)
        return self

    def execute(self):
        if self.upserted is not None:
            if self.db.write_fails:
                raise RuntimeError("write failed")
            self.db.upserts.append(self.upserted)
            return _Result([self.upserted[0]])
        if self.table == "tenants":
            return _Result({"id": TENANT} if self.db.tenant_exists else None)
        return _Result(self.db.tables.get(self.table, []))


class _Rpc:
    def __init__(self, db, name):
        self.db, self.name = db, name

    def execute(self):
        if self.db.rpc_fails:
            raise RuntimeError("rpc down")
        return _Result(self.db.rpc_data[self.name])


class FakeDB:
    def __init__(self, **kw):
        self.tenant_exists = kw.get("tenant_exists", True)
        self.write_fails = kw.get("write_fails", False)
        self.rpc_fails = kw.get("rpc_fails", False)
        self.tables = {"voice_ai_calls": [], "voice_campaign_calls": []}
        self.rpc_data = {
            "voice_campaign_month_usage": [{"answered": 312, "rupees": "127.14"}],
            "voice_ai_month_usage": [{"calls": 140, "seconds": 21300, "provider_inr": "196.40", "line_inr": "136.50"}],
        }
        self.upserts = []

    def table(self, name):
        return _Query(self, name)

    def rpc(self, name, _args):
        return _Rpc(self, name)


@pytest.fixture()
def env(monkeypatch):
    state = {"stored": None, "audits": [], "invalidated": []}
    db = FakeDB()
    state["db"] = db
    monkeypatch.setattr(operator, "get_supabase", lambda: db)
    stored = lambda key, fallback=None, tenant_id=None: state["stored"]  # noqa: E731
    monkeypatch.setattr(operator, "get_setting", stored)
    monkeypatch.setattr("app.services.voice_campaign_common.get_setting", stored)
    monkeypatch.setattr(operator, "record_audit_event", lambda _db, **kw: state["audits"].append(kw))
    monkeypatch.setattr(operator, "invalidate_cache", lambda key=None: state["invalidated"].append(key))
    app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}
    yield state
    app.dependency_overrides.clear()


def _body(**over):
    body = {"enabled": True, "caller_id": "917948568665", "monthly_answered_cap": 2000,
            "ai_enabled": True, "ai_monthly_minutes_cap": 600}
    body.update(over)
    return body


def test_get_reads_the_saved_switch_usage_and_ai_meter(env):
    env["stored"] = json.dumps({"enabled": True, "caller_id": "917948568665", "monthly_answered_cap": 2000,
                                "ai_enabled": True, "ai_monthly_minutes_cap": 600})
    res = TestClient(app).get(URL)
    assert res.status_code == 200
    body = res.json()
    assert body["tenant_id"] == TENANT
    assert (body["enabled"], body["caller_id"], body["monthly_answered_cap"]) == (True, "917948568665", 2000)
    assert (body["ai_enabled"], body["ai_monthly_minutes_cap"]) == (True, 600)
    assert body["usage"] == {"answered": 312, "rupees": 127.14}
    assert body["ai_meter"]["calls"] == 140 and body["ai_meter"]["minutes"] == 355
    assert body["ai_meter"]["provider_rupees"] == 196.4 and body["ai_meter"]["line_rupees"] == 136.5


def test_get_with_nothing_saved_shows_switched_off_defaults(env):
    body = TestClient(app).get(URL).json()
    assert body["enabled"] is False and body["ai_enabled"] is False and body["caller_id"] is None
    assert body["monthly_answered_cap"] == 2000 and body["ai_monthly_minutes_cap"] == 500


def test_get_shows_a_saved_caller_id_while_switched_off(env):
    env["stored"] = json.dumps({"enabled": False, "caller_id": "917948568665"})
    body = TestClient(app).get(URL).json()
    assert body["enabled"] is False and body["caller_id"] == "917948568665"


def test_get_usage_failure_shows_zeros_and_still_loads(env):
    env["db"].rpc_fails = True
    res = TestClient(app).get(URL)
    assert res.status_code == 200
    body = res.json()
    assert body["usage"] == {"answered": 0, "rupees": 0.0}
    assert body["ai_meter"]["calls"] == 0


def test_get_unknown_tenant_is_404(env):
    env["db"].tenant_exists = False
    assert TestClient(app).get(URL).status_code == 404


def test_patch_saves_json_audits_and_clears_the_cache(env):
    env["stored"] = json.dumps({"enabled": False, "caller_id": "917948568665"})
    res = TestClient(app).patch(URL, json=_body(caller_id="+91 79485 68665"))
    assert res.status_code == 200
    (row, conflict), = env["db"].upserts
    assert conflict == "key,tenant_id"
    assert row["key"] == "bulk_calls" and row["tenant_id"] == TENANT and row["is_secret"] is False
    assert json.loads(row["value"]) == {"enabled": True, "caller_id": "917948568665", "monthly_answered_cap": 2000,
                                        "ai_enabled": True, "ai_monthly_minutes_cap": 600}
    assert env["invalidated"] == ["bulk_calls"]
    audit, = env["audits"]
    assert audit["action"] == "operator.bulk_calls_updated" and audit["tenant_id"] == TENANT
    assert audit["actor_user_id"] == "admin-1"
    assert audit["metadata"]["old"]["enabled"] is False
    assert audit["metadata"]["new"]["ai_monthly_minutes_cap"] == 600


def test_patch_can_switch_everything_off_without_a_caller_id(env):
    res = TestClient(app).patch(URL, json=_body(enabled=False, ai_enabled=False, caller_id=None))
    assert res.status_code == 200
    assert json.loads(env["db"].upserts[0][0]["value"])["enabled"] is False


@pytest.mark.parametrize("caller", [None, "", "abc", "   "])
def test_patch_enabled_needs_a_caller_id(env, caller):
    res = TestClient(app).patch(URL, json=_body(caller_id=caller))
    assert res.status_code == 400 and "caller id" in res.json()["detail"].lower()
    assert env["db"].upserts == [] and env["audits"] == []


def test_patch_rejects_a_caller_id_that_is_not_a_full_number(env):
    res = TestClient(app).patch(URL, json=_body(caller_id="12345"))
    assert res.status_code == 400 and env["db"].upserts == []


def test_patch_ai_needs_bulk_calls_on(env):
    res = TestClient(app).patch(URL, json=_body(enabled=False, ai_enabled=True))
    assert res.status_code == 400 and "bulk calls" in res.json()["detail"].lower()
    assert env["db"].upserts == []


@pytest.mark.parametrize("field,value", [("monthly_answered_cap", -1), ("monthly_answered_cap", 100001),
                                         ("ai_monthly_minutes_cap", -5), ("ai_monthly_minutes_cap", 100001)])
def test_patch_caps_are_bounded(env, field, value):
    assert TestClient(app).patch(URL, json=_body(**{field: value})).status_code == 422


def test_patch_rejects_unknown_fields(env):
    assert TestClient(app).patch(URL, json=_body(surprise=1)).status_code == 422


def test_patch_failed_write_is_502_with_no_audit_and_no_cache_change(env):
    env["db"].write_fails = True
    res = TestClient(app).patch(URL, json=_body())
    assert res.status_code == 502
    assert env["audits"] == [] and env["invalidated"] == []


def test_patch_unknown_tenant_is_404(env):
    env["db"].tenant_exists = False
    assert TestClient(app).patch(URL, json=_body()).status_code == 404


def test_patch_warns_when_another_client_uses_the_same_number(env, monkeypatch):
    """Migration 387: a customer who rings a shared number back can only be matched if one of them called first."""
    monkeypatch.setattr(operator, "tenants_for_caller_id", lambda _db, number: [TENANT, "kelir-tenant"])
    res = TestClient(app).patch(URL, json=_body())
    assert res.status_code == 200 and res.json()["other_clients_on_number"] == 1
    monkeypatch.setattr(operator, "tenants_for_caller_id", lambda _db, number: [TENANT])
    assert TestClient(app).patch(URL, json=_body()).json()["other_clients_on_number"] == 0
