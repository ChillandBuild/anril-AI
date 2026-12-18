"""Routes for customers' own files (/api/v1/customer-files) and the checked template sample upload."""
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from tests.fake_supabase import FakeStorage, FakeSupabase

T = "t-1"
LEAD = "11111111-1111-4111-8111-111111111111"
DEAL = "22222222-2222-4222-8222-222222222222"
PDF = b"%PDF-1.4\n" + b"x" * 100


@pytest.fixture
def db():
    d = FakeSupabase()
    d.storage = FakeStorage()
    d.add("leads", id=LEAD, tenant_id=T, name="Kavitha")
    d.add("deals", id=DEAL, tenant_id=T, lead_id=LEAD)
    return d


@contextmanager
def _client(db, role="owner", permissions=()):
    from app.dependencies.auth import get_current_user
    from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
    from app.main import app
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    app.dependency_overrides[get_tenant_id] = lambda: T
    app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": T, "role": role, "user_id": "u1",
                                                             "permissions": list(permissions)}
    try:
        with patch("app.routes.record_files.get_supabase", return_value=db):
            yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_upload_list_link_delete(db):
    with _client(db) as c:
        res = c.post("/api/v1/customer-files", data={"lead_id": LEAD, "deal_id": DEAL},
                     files={"file": ("invoice.pdf", PDF, "application/pdf")})
        assert res.status_code == 200, res.text
        fid = res.json()["id"]
        assert res.json()["deal_id"] == DEAL and "storage_path" not in res.json()
        listed = c.get("/api/v1/customer-files", params={"deal_id": DEAL}).json()["files"]
        assert [f["id"] for f in listed] == [fid]
        link = c.get(f"/api/v1/customer-files/{fid}/link").json()["url"]
        assert "customer-files" in link
        assert c.delete(f"/api/v1/customer-files/{fid}").status_code == 200
        assert c.get(f"/api/v1/customer-files/{fid}/link").status_code == 404


def test_bad_input_is_a_400_not_a_crash(db):
    with _client(db) as c:
        assert c.post("/api/v1/customer-files", data={"lead_id": "not-a-uuid"},
                      files={"file": ("a.pdf", PDF, "application/pdf")}).status_code == 400
        res = c.post("/api/v1/customer-files", data={"lead_id": LEAD},
                     files={"file": ("a.pdf", b"<html>not a pdf</html>", "application/pdf")})
        assert res.status_code == 400 and "PDF" in res.json()["detail"]
        assert c.get("/api/v1/customer-files").status_code == 400
    assert db.storage.files == {}


def test_a_viewer_can_list_but_not_upload_or_delete(db):
    with _client(db, role="member", permissions=["leads.view"]) as c:
        assert c.get("/api/v1/customer-files", params={"lead_id": LEAD}).status_code == 200
        assert c.post("/api/v1/customer-files", data={"lead_id": LEAD},
                      files={"file": ("a.pdf", PDF, "application/pdf")}).status_code == 403
        assert c.delete(f"/api/v1/customer-files/{LEAD}").status_code == 403


def test_template_sample_upload_checks_the_bytes(db):
    up = AsyncMock(return_value="handle-1")
    with _client(db) as c, patch("app.routes.templates.get_setting", return_value="token"), \
         patch("app.routes.templates._meta_app_id", return_value="app-1"), \
         patch("app.routes.templates.upload_media_for_template", up), \
         patch("app.routes.templates.template_media.save_upload"), \
         patch("app.routes.templates.get_supabase", return_value=db):
        bad = c.post("/api/v1/templates/upload-media", files={"file": ("x.png", b"MZ\x90 exe", "image/png")})
        assert bad.status_code == 400
        assert up.await_count == 0
        ok = c.post("/api/v1/templates/upload-media", files={"file": ("bill", PDF, "text/plain")})
        assert ok.status_code == 200 and ok.json() == {"header_handle": "handle-1"}
        assert up.await_args.kwargs["file_type"] == "application/pdf"  # from the bytes, not the browser


def test_targets_lists_this_customers_orders_and_bookings(db):
    db.add("deals", id="d-other", tenant_id="t-2", lead_id=LEAD, deal_number=9)
    db.add("bookings", id="b-1", tenant_id=T, lead_id=LEAD, number=12, start_at="2026-12-20T05:30:00+00:00")
    db.rows("deals")[0]["order_code"] = "AST-0011"
    with _client(db) as c:
        got = c.get("/api/v1/customer-files/targets", params={"lead_id": LEAD}).json()
    assert got["deals"] == [{"id": DEAL, "label": "Order AST-0011"}]
    assert [b["id"] for b in got["bookings"]] == ["b-1"] and got["bookings"][0]["label"].startswith("Booking BK-0012")
