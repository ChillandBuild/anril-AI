"""Fleet waiting counts for the operator clients list."""
import json
import pytest

from app.services import consistency
from app.services.brain import waiting
from app.services.operator_brain_fleet import fleet_waiting
from brain_helpers import BrainDB

T1, T2, T3 = "tenant-1", "tenant-2", "tenant-3"


@pytest.fixture
def db():
    fake = BrainDB()
    for tenant, name in ((T1, "Acme"), (T2, "Bravo"), (T3, "Quiet")):
        fake.add("tenants", id=tenant, name=name)
    return fake


@pytest.fixture
def reports(monkeypatch, db):
    """Stored consistency reports live in app_settings; the per-tenant helper reads the same rows."""
    def fake_get(key, fallback=None, tenant_id=None):
        rows = [r for r in db.rows("app_settings") if r["tenant_id"] == tenant_id and r["key"] == key]
        return rows[0]["value"] if rows else fallback

    monkeypatch.setattr(consistency, "get_setting", fake_get)


def _doc(db, tenant, name="a.pdf", **extra):
    return db.add("knowledge_documents", tenant_id=tenant, name=name, **extra)["id"]


def _report(db, tenant, *issue_ids, dismissed=()):
    db.add("app_settings", tenant_id=tenant, key="consistency_report",
           value=json.dumps({"issues": [{"id": i} for i in issue_ids], "dismissed": list(dismissed)}))


def _by_tenant(result):
    return {row["tenant_id"]: row for row in result["data"]}


def test_counts_per_tenant(db, reports):
    _report(db, T1, "x", "y", dismissed=["y"])
    _doc(db, T1, "broken.pdf", status="failed")
    db.add("message_templates", tenant_id=T1, name="hello", status="REJECTED")
    rows = _by_tenant(fleet_waiting(db))
    assert rows[T1]["waiting_count"] == 1 + 1 + 1
    assert T3 not in rows  # nothing waiting: not listed


def test_matches_the_per_tenant_helper_the_badge_uses(db, reports):
    _report(db, T1, "a", "b", "c", dismissed=["c"])
    _doc(db, T1, "f1.pdf", status="failed")
    _doc(db, T2, "f.pdf", status="failed")
    db.add("message_templates", tenant_id=T2, name="hello", status="REJECTED")
    fleet = _by_tenant(fleet_waiting(db))
    for tenant in (T1, T2):
        assert fleet[tenant]["waiting_count"] == waiting.waiting_summary(db, tenant)["count"]


def test_malformed_or_missing_report_counts_zero(db, reports):
    db.add("app_settings", tenant_id=T1, key="consistency_report", value="{not json")
    db.add("app_settings", tenant_id=T2, key="consistency_report", value=json.dumps({"issues": [{"no_id": 1}]}))
    result = fleet_waiting(db)
    assert result["data"] == [] and result["alerts"] == []


def test_there_are_no_alerts(db, reports):
    _report(db, T1, "a")
    assert fleet_waiting(db)["alerts"] == []


def test_query_count_does_not_grow_with_tenants(db, reports):
    counter = {"n": 0}
    original = db.table

    def counting(name):
        counter["n"] += 1
        return original(name)

    db.table = counting
    _doc(db, T1, status="failed")
    _report(db, T1, "a")
    fleet_waiting(db)
    baseline = counter["n"]
    for i in range(30):
        tenant = f"bulk-{i}"
        db.add("tenants", id=tenant, name=tenant)
        _doc(db, tenant, status="failed")
        _report(db, tenant, "a")
    counter["n"] = 0
    fleet_waiting(db)
    assert counter["n"] == baseline
