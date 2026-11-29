"""The accountant file as a PDF: same sheets as the Excel, drawn as tables."""
import pytest
from fastapi.testclient import TestClient

from reports_seed import T1, at, seed, seed_money
from fake_supabase import FakeSupabase
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.main import app
from app.services import accountant_pdf


@pytest.fixture(autouse=True)
def no_held(monkeypatch):
    monkeypatch.setattr("app.services.deals_reports.held_quantities", lambda *a, **k: {})


def test_month_with_sales_and_a_long_name():
    db = seed_money(seed(FakeSupabase()))
    db.add("deals", id="DL", tenant_id=T1, stage="won", lead_id="L1", total_paise=10_000, gst_paise=0, paid_paise=10_000,
           refunded_paise=0, won_at=at(15), customer_name="A" * 60, invoice_number="INV-9", payment_method="upi")
    content, name = accountant_pdf.accountant_pdf(db, T1, "2026-10")
    assert content[:4] == b"%PDF" and name == "anril-2026-10-for-accountant.pdf"


def test_empty_month_still_makes_a_pdf():
    content, _ = accountant_pdf.accountant_pdf(FakeSupabase(), T1, "2026-01")
    assert content[:4] == b"%PDF"


def test_cell_text():
    ct = accountant_pdf.cell_text
    assert ct("'=HYPERLINK(x)") == "=HYPERLINK(x)"
    assert ct('="9000000001"') == "9000000001"
    assert ct(None) == ""
    assert ct(1234.5, money=True) == "₹1,234.50"
    assert ct(7) == "7"
    assert ct(1234567, money=True) == "₹12,34,567.00"
    assert ct(100000, money=True) == "₹1,00,000.00"
    assert ct(999.5, money=True) == "₹999.50"
    assert ct(0, money=True) == "₹0.00"
    assert ct(-123456.5, money=True) == "-₹1,23,456.50"
    assert ct("plain") == "plain"


def ctx(perms):
    return {"tenant_id": T1, "user_id": "u1", "role": "staff", "caller_id": None, "permissions": perms}


@pytest.fixture
def client(monkeypatch):
    db = seed_money(seed(FakeSupabase()))
    monkeypatch.setattr("app.routes.reports.get_supabase", lambda: db)
    monkeypatch.setattr("app.routes.reports.log_download", lambda *a, **k: None)
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    holder = {"ctx": ctx(["purchases.view", "deals.view"])}
    app.dependency_overrides[get_tenant_and_role] = lambda: holder["ctx"]
    c = TestClient(app)
    c.holder = holder
    yield c
    app.dependency_overrides.clear()


def test_route(client):
    r = client.get("/api/v1/reports/money/accountant.pdf?month=2026-10")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content[:4] == b"%PDF"
    assert "anril-2026-10-for-accountant.pdf" in r.headers["content-disposition"]
    assert client.get("/api/v1/reports/money/accountant.pdf?month=2026-13").status_code == 400
    client.holder["ctx"] = ctx(["deals.view"])
    assert client.get("/api/v1/reports/money/accountant.pdf?month=2026-10").status_code == 403
    client.holder["ctx"] = ctx(["purchases.view"])
    assert client.get("/api/v1/reports/money/accountant.pdf?month=2026-10").status_code == 403
