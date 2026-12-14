"""The three callback lists, asked through real requests: a system admin acting for a client sees
what the client's owner sees. Owners and telecallers see exactly what they saw before."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies import tenant as tenant_dep
from app.dependencies.auth import get_current_user
from app.routes import follow_ups

T1 = "00000000-0000-0000-0000-0000000000a1"
T2 = "00000000-0000-0000-0000-0000000000b2"
PATHS = {"/callbacks/today": "pending", "/callbacks/all": "pending", "/callbacks/today-completed": "sent"}


class _Query:
    """Filters rows like the real client, so tenant scoping is really tested."""

    def __init__(self, rows):
        self.rows, self.single = list(rows), False

    def select(self, *_a, **_k): return self
    def order(self, *_a, **_k): return self
    def limit(self, *_a, **_k): return self
    def maybe_single(self): self.single = True; return self
    def eq(self, c, v): self.rows = [r for r in self.rows if r.get(c) == v]; return self
    def in_(self, c, vs): self.rows = [r for r in self.rows if r.get(c) in vs]; return self
    def is_(self, c, _null): self.rows = [r for r in self.rows if r.get(c) is None]; return self
    def gte(self, c, v): self.rows = [r for r in self.rows if r[c] >= v]; return self
    def lte(self, c, v): self.rows = [r for r in self.rows if r[c] <= v]; return self

    def execute(self):
        if self.single:
            return type("R", (), {"data": self.rows[0]})() if self.rows else None
        return type("R", (), {"data": self.rows})()


class _DB:
    def __init__(self, tables): self.tables = tables
    def table(self, name): return _Query(self.tables.get(name, []))


def _tables(status):
    noon = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0).isoformat()
    leads = [("mine", T1, "caller-1"), ("other", T1, "caller-2"), ("free", T1, None), ("foreign", T2, None)]
    return {
        "system_admins": [{"user_id": "admin"}],
        "tenants": [{"id": T1, "status": "active"}, {"id": T2, "status": "active"}],
        "tenant_users": [{"user_id": "owner", "tenant_id": T1, "role": "owner"},
                         {"user_id": "agent", "tenant_id": T1, "role": "caller"},
                         {"user_id": "gone", "tenant_id": T1, "role": "caller"}],
        "callers": [{"id": "caller-1", "user_id": "agent", "tenant_id": T1, "active": True},
                    {"id": "caller-2", "user_id": "gone", "tenant_id": T1, "active": False}],
        "leads": [{"id": i, "tenant_id": t, "assigned_to": a, "name": i} for i, t, a in leads],
        "follow_up_jobs": [{"id": f"job-{i}", "lead_id": i, "tenant_id": t, "cadence": "callback",
                            "status": status, "voice_campaign_id": None, "scheduled_for": noon} for i, t, _ in leads],
    }


class CallbackListVisibilityTests(unittest.TestCase):
    def setUp(self):
        tenant_dep.invalidate_tenant_cache()
        self.addCleanup(tenant_dep.invalidate_tenant_cache)

    def _seen(self, path, user, acting=None):
        db = _DB(_tables(PATHS[path]))
        app = FastAPI()
        app.include_router(follow_ups.router)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": user}
        with patch("app.dependencies.tenant.get_supabase", return_value=db), \
             patch("app.routes.follow_ups.get_supabase", return_value=db), \
             patch("app.services.assignment.get_supabase", return_value=db), \
             patch("app.services.rbac.resolve_permissions", return_value={}):
            res = TestClient(app).get(path, headers={"X-Acting-Tenant": acting} if acting else {})
        self.assertEqual(res.status_code, 200, res.text)
        return {row["lead"]["name"] for row in res.json()["data"]}

    def _each(self, expected, *args, **kw):
        for path in PATHS:
            with self.subTest(path=path):
                tenant_dep.invalidate_tenant_cache()
                self.assertEqual(self._seen(path, *args, **kw), expected)

    def test_acting_admin_sees_every_callback_of_that_client_only(self):
        self._each({"mine", "other", "free"}, "admin", acting=T1)

    def test_owner_sees_every_callback(self):
        self._each({"mine", "other", "free"}, "owner")

    def test_telecaller_sees_only_their_own(self):
        self._each({"mine"}, "agent")

    def test_switched_off_telecaller_still_sees_only_their_own(self):
        self._each({"other"}, "gone")


if __name__ == "__main__":
    unittest.main()
