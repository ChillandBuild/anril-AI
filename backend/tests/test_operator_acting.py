"""Acting for a client: a system admin sends X-Acting-Tenant and the client endpoints answer as that
tenant's owner. Everyone else, and every request without the header, behaves exactly as before."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
from starlette.requests import Request

from app.dependencies import tenant as tenant_dep

T2 = "00000000-0000-0000-0000-0000000000b2"
ADMIN = {"user_id": "admin-1"}
USER = {"user_id": "user-1"}


def _request(acting: str | None = None, method: str = "POST", path: str = "/api/v1/settings"):
    headers = [(b"x-acting-tenant", acting.encode())] if acting else []
    return Request({"type": "http", "method": method, "path": path, "headers": headers, "state": {}})


def _db(*, admin: bool, tenant: dict | None, tenant_member_is_admin: bool = False):
    """A fake Supabase client that answers the three lookups acting mode makes."""
    db = MagicMock()

    def table(name):
        t = MagicMock()
        if name == "system_admins":
            # asked twice: "is the caller an admin" (eq user_id) and "is a tenant member an admin" (in_ user_ids)
            t.select.return_value.eq.return_value.maybe_single.return_value.execute.return_value = (
                MagicMock(data={"user_id": "admin-1"}) if admin else None
            )
            t.select.return_value.in_.return_value.execute.return_value = MagicMock(
                data=[{"user_id": "x"}] if tenant_member_is_admin else []
            )
        elif name == "tenants":
            t.select.return_value.eq.return_value.maybe_single.return_value.execute.return_value = (
                MagicMock(data=tenant) if tenant else None
            )
        elif name == "tenant_users":
            t.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[{"user_id": "member-1"}])
        return t

    db.table.side_effect = table
    return db


class ActingForClientTests(unittest.TestCase):
    def setUp(self):
        tenant_dep.invalidate_tenant_cache()

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_admin_gets_target_tenant_as_owner(self, mock_db, _audit):
        mock_db.return_value = _db(admin=True, tenant={"id": T2, "status": "active"})
        ctx = tenant_dep.get_tenant_and_role(_request(T2), ADMIN)
        self.assertEqual(ctx["tenant_id"], T2)
        self.assertEqual(ctx["role"], "owner")
        self.assertTrue(ctx["acting_admin"])
        self.assertEqual(ctx["user_id"], "admin-1")

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_non_admin_cannot_use_header(self, mock_db, audit):
        mock_db.return_value = _db(admin=False, tenant={"id": T2, "status": "active"})
        with self.assertRaises(HTTPException) as cm:
            tenant_dep.get_tenant_and_role(_request(T2), USER)
        self.assertEqual(cm.exception.status_code, 403)
        audit.assert_not_called()

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_malformed_tenant_id_is_404_not_500(self, mock_db, _audit):
        mock_db.return_value = _db(admin=True, tenant=None)
        with self.assertRaises(HTTPException) as cm:
            tenant_dep.get_tenant_and_role(_request("not-a-uuid"), ADMIN)
        self.assertEqual(cm.exception.status_code, 404)

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_unknown_tenant_is_404(self, mock_db, _audit):
        mock_db.return_value = _db(admin=True, tenant=None)
        with self.assertRaises(HTTPException) as cm:
            tenant_dep.get_tenant_and_role(_request("11111111-1111-1111-1111-111111111111"), ADMIN)
        self.assertEqual(cm.exception.status_code, 404)

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_suspended_tenant_is_refused(self, mock_db, _audit):
        mock_db.return_value = _db(admin=True, tenant={"id": T2, "status": "suspended"})
        with self.assertRaises(HTTPException) as cm:
            tenant_dep.get_tenant_and_role(_request(T2), ADMIN)
        self.assertEqual(cm.exception.status_code, 403)

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_tenant_with_an_admin_member_is_refused(self, mock_db, _audit):
        mock_db.return_value = _db(admin=True, tenant={"id": T2, "status": "active"}, tenant_member_is_admin=True)
        with self.assertRaises(HTTPException) as cm:
            tenant_dep.get_tenant_and_role(_request(T2), ADMIN)
        self.assertEqual(cm.exception.status_code, 403)

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_admin_write_is_audit_logged_once(self, mock_db, audit):
        mock_db.return_value = _db(admin=True, tenant={"id": T2, "status": "active"})
        req = _request(T2, method="PUT", path="/api/v1/settings/business")
        tenant_dep.get_tenant_and_role(req, ADMIN)
        tenant_dep.get_tenant_id(req, ADMIN)  # same request, second dependency: no second entry
        audit.assert_called_once()
        kwargs = audit.call_args.kwargs
        self.assertEqual(kwargs["tenant_id"], T2)
        self.assertEqual(kwargs["actor_user_id"], "admin-1")
        self.assertEqual(kwargs["actor_role"], "system_admin")
        self.assertEqual(kwargs["action"], "operator.acted_as_client")
        self.assertEqual(kwargs["metadata"]["method"], "PUT")

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_admin_read_is_not_audit_logged(self, mock_db, audit):
        mock_db.return_value = _db(admin=True, tenant={"id": T2, "status": "active"})
        tenant_dep.get_tenant_and_role(_request(T2, method="GET"), ADMIN)
        audit.assert_not_called()

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_acting_context_is_never_cached(self, mock_db, _audit):
        mock_db.return_value = _db(admin=True, tenant={"id": T2, "status": "active"})
        tenant_dep.get_tenant_and_role(_request(T2), ADMIN)
        self.assertEqual(tenant_dep._TENANT_ROLE_CACHE, {})

    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_get_tenant_id_follows_header(self, mock_db, _audit):
        mock_db.return_value = _db(admin=True, tenant={"id": T2, "status": "active"})
        self.assertEqual(tenant_dep.get_tenant_id(_request(T2), ADMIN), T2)


class WithoutHeaderUnchangedTests(unittest.TestCase):
    def setUp(self):
        tenant_dep.invalidate_tenant_cache()

    @patch("app.services.rbac.resolve_permissions", return_value={"permissions": ["x"], "role_slug": "owner"})
    @patch("app.services.assignment.get_caller_id_for_user", return_value="caller-9")
    @patch("app.dependencies.tenant.execute_with_retry")
    @patch("app.dependencies.tenant.record_audit_event")
    @patch("app.dependencies.tenant.get_supabase")
    def test_no_header_resolves_own_tenant_exactly_as_before(self, mock_db, audit, retry, _caller, _perm):
        retry.side_effect = [MagicMock(data={"tenant_id": "own", "role": "owner"}), MagicMock(data={"status": "active"})]
        ctx = tenant_dep.get_tenant_and_role(_request(None), USER)
        self.assertEqual(ctx["tenant_id"], "own")
        self.assertEqual(ctx["role"], "owner")
        self.assertEqual(ctx["caller_id"], "caller-9")
        self.assertNotIn("acting_admin", ctx)
        audit.assert_not_called()
        tables = [c.args[0] for c in mock_db.return_value.table.call_args_list]
        self.assertNotIn("system_admins", tables)  # the acting lookups never ran

    @patch("app.dependencies.tenant.execute_with_retry")
    def test_no_header_cached_tenant_id_still_fast_path(self, retry):
        tenant_dep._set_cached_tenant_and_role("user-1", {"tenant_id": "own", "role": "owner"})
        self.assertEqual(tenant_dep.get_tenant_id(_request(None), USER), "own")
        retry.assert_not_called()


if __name__ == "__main__":
    unittest.main()
