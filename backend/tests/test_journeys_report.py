"""Journeys step 2 backend (docs/plans/journeys-page-step-2.md, section A): report, one customer's journeys,
the on/off switch, migration 409."""
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies.tenant import get_tenant_and_role
from app.routes import journeys as routes
from app.services import journeys as svc
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"
URL = "/api/v1/journeys"
MIGRATIONS = Path(__file__).resolve().parents[1] / "supabase" / "migrations"


@pytest.fixture
def db():
    return FakeSupabase()


@pytest.fixture
def who():
    return {"tenant_id": T, "role": "owner", "permissions": [], "user_id": "u1"}


@pytest.fixture
def status():
    return {"value": "APPROVED"}


@pytest.fixture
def client(db, who, status):
    app = FastAPI()
    app.include_router(routes.router, prefix=URL)
    app.dependency_overrides[get_tenant_and_role] = lambda: who
    with patch.object(routes, "get_supabase", return_value=db), \
         patch.object(svc, "template_status", side_effect=lambda *a: status["value"]):
        yield TestClient(app)


def as_member(who, *perms):
    who.update(role="member", permissions=list(perms))


def text_step(**kw):
    s = {"delay_minutes": 60, "message_type": "text", "message_content": "Thanks for coming!",
         "fallback_template_name": "thanks"}
    s.update(kw)
    return s


def journey(db, tenant=T, steps=None, enabled=False, name="After the visit"):
    return db.add("journeys", tenant_id=tenant, name=name, trigger="booking_came", trigger_filter={},
                  steps=steps if steps is not None else [text_step(), {"delay_minutes": 0, "message_type": "template",
                                                                       "template_name": "book_again"}],
                  stop_on_reply=False, stop_on_booked=True, enabled=enabled, version=1)


# ── report ───────────────────────────────────────────────────────

def _rows():
    return [
        {"kind": "run_status", "step_index": None, "key": "running", "n": 15},
        {"kind": "run_status", "step_index": None, "key": "finished", "n": 64},
        {"kind": "run_status", "step_index": None, "key": "stopped", "n": 41},
        {"kind": "stop_reason", "step_index": None, "key": "booked", "n": 25},
        {"kind": "stop_reason", "step_index": None, "key": "stopped_by_team", "n": 16},
        {"kind": "step_status", "step_index": 0, "key": "sent", "n": 118},
        {"kind": "step_status", "step_index": 0, "key": "failed", "n": 2},
        {"kind": "step_status", "step_index": 1, "key": "skipped", "n": 4},
        {"kind": "waiting_reason", "step_index": None, "key": "hours", "n": 12},
    ]


def test_report_counts_and_words(client, db):
    j = journey(db)
    seen = []
    db.rpc_handlers["journey_report_counts"] = lambda p: seen.append(p) or _rows()
    r = client.get(f"{URL}/{j['id']}/report")
    assert r.status_code == 200
    rep = r.json()
    assert seen == [{"p_tenant_id": T, "p_journey_id": str(j["id"])}]
    assert (rep["started"], rep["running"], rep["finished"], rep["stopped"]) == (120, 15, 64, 41)
    assert rep["steps"] == [
        {"index": 0, "what": "Your text", "sent": 118, "sent_fallback": 0, "failed": 2, "skipped": 0},
        {"index": 1, "what": "book_again", "sent": 0, "sent_fallback": 0, "failed": 0, "skipped": 4},
    ]
    assert rep["held_now"] == [{"code": "hours", "words": "Outside the hours messages go out", "n": 12}]
    assert rep["stopped_why"][0] == {"code": "booked", "words": "Booked again after this journey started", "n": 25}


def test_report_other_business_is_404(client, db):
    theirs = journey(db, tenant=OTHER)
    db.rpc_handlers["journey_report_counts"] = lambda p: pytest.fail("rpc must not run for another business")
    assert client.get(f"{URL}/{theirs['id']}/report").status_code == 404


def test_report_old_version_steps_fold_into_earlier_versions(client, db):
    j = journey(db)
    db.rpc_handlers["journey_report_counts"] = lambda p: [
        {"kind": "step_status", "step_index": 3, "key": "sent", "n": 7},
        {"kind": "step_status", "step_index": 4, "key": "failed", "n": 1}]
    steps = client.get(f"{URL}/{j['id']}/report").json()["steps"]
    assert len(steps) == 3
    assert steps[-1] == {"index": None, "what": "Earlier versions", "sent": 7, "sent_fallback": 0, "failed": 1,
                         "skipped": 0}


def test_report_needs_view(client, db, who):
    j = journey(db)
    as_member(who)
    assert client.get(f"{URL}/{j['id']}/report").status_code == 403


def test_report_migration_text():
    sql = (MIGRATIONS / "409_journey_report.sql").read_text(encoding="utf-8")
    assert "journey_report_counts(p_tenant_id uuid, p_journey_id uuid)" in sql
    assert "test_phone IS NULL" in sql and "lead_id IS NOT NULL" in sql
    assert "FROM anon, authenticated" in sql and "TO service_role" in sql
    undo = (MIGRATIONS / "undo" / "409_journey_report_undo.sql").read_text(encoding="utf-8")
    assert "DROP FUNCTION IF EXISTS public.journey_report_counts(uuid, uuid)" in undo
    assert "journey_runs_lead_idx" in sql and "DROP INDEX IF EXISTS public.journey_runs_lead_idx" in undo


# ── one customer's journeys (chat panel card) ───────────────────

def test_for_lead_lists_running_first_then_five_latest(client, db):
    lead = str(uuid.uuid4())
    j = journey(db)
    for i in range(7):
        db.add("journey_runs", tenant_id=T, journey_id=j["id"], lead_id=lead, status="finished", steps=[{}, {}], ref_id=str(uuid.uuid4()),
               next_index=1, updated_at=f"2026-12-0{i + 1}T10:00:00+00:00")
    run = db.add("journey_runs", tenant_id=T, journey_id=j["id"], lead_id=lead, status="running", steps=[{}, {}], ref_id=str(uuid.uuid4()),
                 next_index=1, next_at="2026-12-24T04:30:00+00:00")
    rows = client.get(f"{URL}/for-lead/{lead}").json()["data"]
    assert len(rows) == 6
    assert rows[0]["run_id"] == run["id"] and rows[0]["status"] == "running"
    assert (rows[0]["step"], rows[0]["steps"], rows[0]["journey_name"]) == (2, 2, "After the visit")
    assert rows[1]["finished_at"].startswith("2026-12-07")


def test_for_lead_other_business_sees_nothing(client, db):
    lead = str(uuid.uuid4())
    j = journey(db, tenant=OTHER)
    db.add("journey_runs", tenant_id=OTHER, journey_id=j["id"], lead_id=lead, status="running", steps=[{}],
           next_index=0)
    assert client.get(f"{URL}/for-lead/{lead}").json()["data"] == []


def test_for_lead_needs_view_permission(client, who):
    as_member(who, "leads.view")
    assert client.get(f"{URL}/for-lead/{uuid.uuid4()}").status_code == 403


def test_for_lead_bad_id_is_422(client):
    assert client.get(f"{URL}/for-lead/not-a-uuid").status_code == 422


# ── the on/off switch ────────────────────────────────────────────

def test_enabled_off_skips_validation(client, db, status):
    j = journey(db, enabled=True)
    status["value"] = "REJECTED"           # the backup template lost its approval
    r = client.post(f"{URL}/{j['id']}/enabled", json={"on": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert db.rows("journeys")[0]["enabled"] is False


def test_enabled_on_validates(client, db, status):
    j = journey(db, enabled=False)
    status["value"] = "REJECTED"
    r = client.post(f"{URL}/{j['id']}/enabled", json={"on": True})
    assert r.status_code == 400
    assert "Step 1" in r.json()["detail"]
    assert db.rows("journeys")[0]["enabled"] is False


def test_enabled_on_keeps_version(client, db):
    j = journey(db, enabled=False)
    r = client.post(f"{URL}/{j['id']}/enabled", json={"on": True})
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert db.rows("journeys")[0]["version"] == 1


def test_enabled_other_business_is_404(client, db):
    theirs = journey(db, tenant=OTHER, enabled=True)
    assert client.post(f"{URL}/{theirs['id']}/enabled", json={"on": False}).status_code == 404
    assert db.rows("journeys")[0]["enabled"] is True


def test_enabled_needs_manage(client, db, who):
    j = journey(db, enabled=True)
    as_member(who, "journeys.view")
    assert client.post(f"{URL}/{j['id']}/enabled", json={"on": False}).status_code == 403


# ── services for the "only some services" picker ─────────────────

def test_services_lists_this_business_only_without_creating_anything(client, db, who):
    db.add("booking_services", tenant_id=T, name="Consultation", sort=1, active=True)
    db.add("booking_services", tenant_id=OTHER, name="Theirs", sort=1, active=True)
    as_member(who, "journeys.view")
    r = client.get(f"{URL}/services")
    assert r.status_code == 200
    assert [s["name"] for s in r.json()["data"]] == ["Consultation"]
    assert db.rows("booking_settings") == []


def test_services_needs_view(client, who):
    as_member(who)
    assert client.get(f"{URL}/services").status_code == 403
