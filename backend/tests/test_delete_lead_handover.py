"""Deleting a lead closes its open handover, so "Needs you" (pending handovers) never counts a chat
nobody can open. 3-ways review 2026-12-07, finding 5."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.dependencies.auth import get_current_user  # noqa: E402
from app.dependencies.tenant import get_tenant_and_role  # noqa: E402
from app.main import app  # noqa: E402
from app.routes import leads as lead_routes  # noqa: E402
from app.services.handover_counts import pending_handover_count  # noqa: E402
from tests.fake_supabase import FakeSupabase  # noqa: E402

T = "t1"
LEAD = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


def test_deleting_a_lead_resolves_its_pending_handover():
    db = FakeSupabase()
    db.add("leads", id=LEAD, tenant_id=T, deleted_at=None, ai_enabled=True, needs_human_attention=True)
    db.add("leads", id=OTHER, tenant_id=T, deleted_at=None, ai_enabled=True, needs_human_attention=True)
    db.add("chat_handovers", id="h1", tenant_id=T, lead_id=LEAD, status="pending")
    db.add("chat_handovers", id="h2", tenant_id=T, lead_id=OTHER, status="pending")
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    app.dependency_overrides[get_tenant_and_role] = lambda: {
        "tenant_id": T, "role": "owner", "user_id": "u1", "caller_id": None, "permissions": []}
    try:
        with patch.object(lead_routes, "get_supabase", return_value=db), \
                patch.object(lead_routes, "actor_name", return_value="Karthik"), \
                patch("app.services.notify.clear_pool_notifications_for_lead"):
            assert pending_handover_count(db, T) == 2
            assert TestClient(app).delete(f"/api/v1/leads/{LEAD}").status_code == 200
            assert pending_handover_count(db, T) == 1
            assert next(h for h in db.rows("chat_handovers") if h["id"] == "h2")["status"] == "pending"
    finally:
        app.dependency_overrides.clear()
