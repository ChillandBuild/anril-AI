"""Developer console access. Being an Anril admin does not open it, and being a developer opens nothing else."""
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.dependencies import tenant as tenant_dep
from app.dependencies.auth import get_current_user
from app.main import app

ME = "/api/v1/developer/me"
TENANT = "00000000-0000-0000-0000-0000000000a1"


class _Query:
    def __init__(self, rows): self.rows, self.single = rows, False
    def select(self, *_a, **_k): return self
    def limit(self, *_a): return self
    def maybe_single(self): self.single = True; return self
    def eq(self, col, value): self.rows = [r for r in self.rows if r.get(col) == value]; return self

    def execute(self):
        if self.single:
            return MagicMock(data=self.rows[0]) if self.rows else None  # like the real client
        return MagicMock(data=self.rows)


class _DB:
    tables = {
        "developers": [{"user_id": "dev"}, {"user_id": "both"}],
        "system_admins": [{"user_id": "admin"}, {"user_id": "both"}],
        "tenant_users": [{"user_id": "owner", "tenant_id": TENANT, "role": "owner"}],
        "tenants": [{"id": TENANT, "status": "active"}],
    }

    def table(self, name): return _Query(list(self.tables[name]))


class DeveloperAccessTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        tenant_dep.invalidate_tenant_cache()
        self.addCleanup(tenant_dep.invalidate_tenant_cache)
        self.addCleanup(app.dependency_overrides.pop, get_current_user, None)

    def _get(self, user, path=ME, headers=None):
        app.dependency_overrides[get_current_user] = lambda: {"user_id": user, "email": f"{user}@x.test"}
        db = _DB()
        with patch("app.dependencies.developer.get_supabase", return_value=db), \
             patch("app.dependencies.system_admin.get_supabase", return_value=db), \
             patch("app.dependencies.tenant.get_supabase", return_value=db), \
             patch("app.routes.operator.get_supabase", return_value=db):
            return self.client.get(path, headers=headers or {})

    def test_developer_gets_in(self):
        res = self._get("dev")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"is_developer": True, "user_id": "dev"})

    def test_everyone_else_is_refused(self):
        for user in ("admin", "owner", "stranger"):
            with self.subTest(user=user):
                self.assertEqual(self._get(user).status_code, 403)

    def test_someone_who_is_both_gets_in(self):
        self.assertEqual(self._get("both").status_code, 200)

    def test_no_login_is_refused(self):
        self.assertIn(self.client.get(ME).status_code, (401, 403))

    def test_developer_cannot_open_the_admin_console(self):
        self.assertEqual(self._get("dev", "/api/v1/operator/me").status_code, 403)
        self.assertEqual(self._get("dev", "/api/v1/operator/attention").status_code, 403)

    def test_developer_cannot_open_client_data(self):
        self.assertEqual(self._get("dev", "/api/v1/follow-ups/callbacks/all").status_code, 403)
        # the admin's "act for this client" header gives a developer nothing
        acting = self._get("dev", "/api/v1/follow-ups/callbacks/all", {"X-Acting-Tenant": TENANT})
        self.assertEqual(acting.status_code, 403)

    def test_a_failed_lookup_never_lets_anyone_in(self):
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "dev", "email": ""}
        db = MagicMock()
        db.table.side_effect = RuntimeError("table missing")
        with patch("app.dependencies.developer.get_supabase", return_value=db):
            res = TestClient(app, raise_server_exceptions=False).get(ME)
        self.assertEqual(res.status_code, 500)

    def test_every_developer_address_refuses_an_admin(self):
        """Calls each address, so one added later without the check fails here."""
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "admin", "email": ""}
        found = [(method, path) for path, ops in app.openapi()["paths"].items()
                 if path.startswith("/api/v1/developer") for method in ops]
        self.assertLessEqual({("get", ME), ("get", "/api/v1/developer/schedulers"), ("get", "/api/v1/developer/server-health"),
                              ("post", "/api/v1/developer/schedulers/{job_id}/toggle"),
                              ("post", "/api/v1/developer/schedulers/{job_id}/run"), ("get", "/api/v1/developer/logs"),
                              ("get", "/api/v1/developer/health")}, set(found))
        with patch("app.dependencies.developer.get_supabase", return_value=_DB()):
            for method, path in found:
                with self.subTest(method=method, path=path):
                    url = re.sub(r"\{[^}]+\}", TENANT, path)
                    self.assertEqual(self.client.request(method, url).status_code, 403)

    def test_the_schedulers_left_the_admin_console(self):
        paths = app.openapi()["paths"]
        self.assertEqual([p for p in paths if p.startswith("/api/v1/operator/") and ("scheduler" in p or "system-health" in p)], [])

    def test_developer_reaches_the_scheduler_and_logs(self):
        jobs, logs = {"jobs": [], "recent_failures": []}, {"days": 30, "items": [], "unavailable": []}
        with patch("app.routes.developer.scheduler_console.health", AsyncMock(return_value=jobs)):
            self.assertEqual(self._get("dev", "/api/v1/developer/schedulers").json(), jobs)
        with patch("app.routes.developer.get_supabase"), patch("app.routes.developer.developer_logs.recent", return_value=logs) as recent:
            self.assertEqual(self._get("dev", "/api/v1/developer/logs?days=30").json(), logs)
            self.assertEqual(recent.call_args.args[1], 30)
            self.assertEqual(self._get("dev", "/api/v1/developer/logs?days=400").status_code, 422)
        page = {"checked_at": "2026-12-14T09:45:00Z", "server": {"problem": "Add HEALTH_RENDER_API_KEY"}}
        with patch("app.routes.developer.backend_health.overview", return_value=page):
            self.assertEqual(self._get("dev", "/api/v1/developer/health").json(), page)


if __name__ == "__main__":
    unittest.main()
