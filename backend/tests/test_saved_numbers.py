"""Which uploaded numbers are already customers (migration 389, reach_audience.saved_keys).

The file's numbers go to the database in batches and it answers which are saved, so the count stays right
past PostgREST's 1000-row answer cap (FakeSupabase.max_rows plays it) and costs the size of the FILE,
not of the client's customer list. Used by /upload/parse (duplicate_count) and Reach Step 3 (/saved-numbers)."""
import pytest
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from app.services import reach_audience
from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
OWNER = {"tenant_id": T1, "role": "owner", "user_id": "u1", "permissions": []}


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase()
    fake.max_rows = 1000
    monkeypatch.setattr("app.routes.upload.get_supabase", lambda: fake)
    app.dependency_overrides[get_tenant_and_role] = lambda: fake.ctx
    app.dependency_overrides[get_tenant_id] = lambda: T1
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    fake.ctx = OWNER
    yield fake
    app.dependency_overrides.clear()


def _lead(db, phone, tenant=T1, **extra):
    db.rows("leads").append({"id": f"{tenant}-{phone}", "tenant_id": tenant, "phone": phone, "deleted_at": None, **extra})


def _parse(csv_text: str) -> dict:
    res = TestClient(app).post("/api/v1/upload/parse", files={"file": ("list.csv", csv_text.encode(), "text/csv")})
    assert res.status_code == 200, res.text
    return res.json()


def _check(phones) -> dict:
    res = TestClient(app).post("/api/v1/upload/saved-numbers", json={"phones": phones})
    assert res.status_code == 200, res.text
    return res.json()


def test_parse_counts_saved_numbers_past_1000_customers(db):
    for i in range(1500):
        _lead(db, f"+9190{i:08d}")
    out = _parse("name,phone\nLate,90{:08d}\nNew,8000000001\n".format(1200))
    assert out["duplicate_count"] == 1 and out["total_rows"] == 2


def test_parse_counts_every_repeated_row(db):
    _lead(db, "+919000000001")
    out = _parse("name,phone\nA,9000000001\nA again,+91 90000 00001\nNew,9000000002\n")
    assert out["duplicate_count"] == 2 and out["unique_phone_count"] == 2


def test_saved_numbers_counts_different_numbers_across_spellings(db):
    _lead(db, "+919000000001")
    _lead(db, "919000000002")      # stored without the +
    _lead(db, "9000000003")        # stored as bare 10 digits
    _lead(db, "+919000000004", deleted_at="2026-11-01T00:00:00+00:00")   # deleted: not a customer
    out = _check(["9000000001", "+91 90000 00001", "919000000002", "+919000000003", "9000000004",
                  "9000000099", "not a phone"])
    assert out == {"checked": 5, "saved": 3, "new": 2}


def test_saved_numbers_is_only_the_clients_own(db):
    _lead(db, "+919000000001", tenant=T2)
    assert _check(["9000000001"]) == {"checked": 1, "saved": 0, "new": 1}


def test_saved_numbers_batches_large_lists(db):
    calls = []
    handler = db.rpc_handlers["saved_lead_keys"]
    db.rpc_handlers["saved_lead_keys"] = lambda p: calls.append(len(p["p_keys"])) or handler(p)
    _lead(db, "+919000011999")
    out = _check([f"90{i:08d}" for i in range(12000)])
    assert out == {"checked": 12000, "saved": 1, "new": 11999}
    assert calls == [5000, 5000, 2000]


def test_saved_numbers_needs_reach_permission_and_a_sane_size(db):
    db.ctx = {"tenant_id": T1, "role": "staff", "user_id": "u2", "permissions": []}
    assert TestClient(app).post("/api/v1/upload/saved-numbers", json={"phones": ["9000000001"]}).status_code == 403
    db.ctx = OWNER
    too_many = ["9000000001"] * (reach_audience.MAX_SAVED_CHECK + 1)
    assert TestClient(app).post("/api/v1/upload/saved-numbers", json={"phones": too_many}).status_code == 422


def test_saved_keys_with_no_numbers_asks_nothing(db):
    db.rpc_handlers["saved_lead_keys"] = lambda p: pytest.fail("no call for an empty list")
    assert reach_audience.saved_keys(db, T1, ["", "abc"]) == set()
