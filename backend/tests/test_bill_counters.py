"""P78 Bill settings: the next bill / credit-note number is editable upward only (services/bill_counters.py),
credit notes have their own prefix, and a change goes in the Activity log."""
import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import bill_counters as counters
from app.services import business_details as svc
from app.services import order_refunds as refunds
from tests.fake_supabase import FakeSupabase

T = "00000000-0000-0000-0000-0000000000aa"
FY = "2026-27"
OWNER = {"tenant_id": T, "user_id": "u1", "role": "owner", "permissions": []}


class CounterFake(FakeSupabase):
    """invoice_counters as a real table, and next_invoice_number (migration 294) working on it."""

    def __init__(self):
        super().__init__()
        self.rpc_handlers["next_invoice_number"] = self._next

    def _next(self, p):
        row = next((r for r in self.rows("invoice_counters")
                    if r["tenant_id"] == p["p_tenant_id"] and r["fy"] == p["p_fy"]), None)
        if row is None:
            row = {"tenant_id": p["p_tenant_id"], "fy": p["p_fy"], "last_number": 0}
            self.rows("invoice_counters").append(row)
        row["last_number"] += 1
        return row["last_number"]


def _db(**last_by_key):
    db = CounterFake()
    for key, last in last_by_key.items():
        db.rows("invoice_counters").append({"tenant_id": T, "fy": key, "last_number": last})
    return db


def _last(db, key):
    row = next((r for r in db.rows("invoice_counters") if r["tenant_id"] == T and r["fy"] == key), None)
    return row["last_number"] if row else None


def _audits(db):
    return [r for r in db.rows("app_audit_logs") if r.get("action") == "bill_number.next_changed"]


def _set(db, series, n):
    return counters.set_next(db, T, series, FY, n, actor_user_id="u1", actor_role="owner")


def test_read_next_is_last_plus_one_or_one():
    db = _db(**{FY: 1045, f"CN/{FY}": 7})
    assert counters.read_next(db, T, "bill", FY) == 1046
    assert counters.read_next(db, T, "credit_note", FY) == 8
    assert counters.read_next(_db(), T, "bill", FY) == 1


def test_set_next_refuses_lower_or_equal_to_issued():
    db = _db(**{FY: 1045})
    for n in (1045, 1000):
        with pytest.raises(ValueError) as e:
            _set(db, "bill", n)
        assert str(e.value) == "The next number must be more than 1045. 1045 is already on a bill."
    assert _last(db, FY) == 1045
    assert _audits(db) == []


def test_set_next_refuses_silly_numbers():
    db = _db(**{FY: 3})
    for n in (0, -5, 1_000_000):
        with pytest.raises(ValueError):
            _set(db, "bill", n)
    with pytest.raises(ValueError):
        _set(db, "receipt", 10)
    assert _last(db, FY) == 3


def test_set_next_moves_up_and_audits():
    db = _db(**{FY: 1045})
    assert _set(db, "bill", 1100) == {"from": 1046, "to": 1100}
    assert _last(db, FY) == 1099
    rows = _audits(db)
    assert len(rows) == 1
    assert rows[0]["target_type"] == "invoice_counter"
    assert rows[0]["metadata"] == {"series": "bill", "fy": FY, "from": 1046, "to": 1100}
    # The next sale gets exactly 1100.
    assert counters.read_next(db, T, "bill", FY) == 1100
    assert db.rpc("next_invoice_number", {"p_tenant_id": T, "p_fy": FY}).execute().data == 1100


def test_set_next_same_is_noop():
    db = _db(**{FY: 1045})
    writes = []
    real_table = db.table

    def spy(name):
        q = real_table(name)
        for op in ("insert", "update", "upsert"):
            orig = getattr(q, op)
            setattr(q, op, lambda *a, _o=orig, _op=op, **k: (writes.append((name, _op)), _o(*a, **k))[1])
        return q
    db.table = spy
    assert _set(db, "bill", 1046) == {"from": 1046, "to": 1046}
    assert [w for w in writes if w[0] == "invoice_counters"] == []
    assert _audits(db) == []
    assert _last(db, FY) == 1045


def test_set_next_missing_row_creates():
    db = _db()
    assert _set(db, "bill", 50) == {"from": 1, "to": 50}
    assert _last(db, FY) == 49
    assert len(_audits(db)) == 1


def test_set_next_missing_row_raced_by_a_sale_retries_once():
    """The row did not exist when read, but a sale made it before the insert: the insert hits the
    primary key, the second try sees the sale's number and moves up from there."""
    db = _db()
    real_table = db.table
    state = {"raced": False}

    def racing(name):
        q = real_table(name)
        if name == "invoice_counters":
            orig_insert = q.insert

            def insert(payload):
                if not state["raced"]:
                    state["raced"] = True
                    db.rpc("next_invoice_number", {"p_tenant_id": T, "p_fy": FY}).execute()  # the sale takes 1
                    raise Exception("23505: duplicate key value violates unique constraint")
                return orig_insert(payload)
            q.insert = insert
        return q
    db.table = racing
    assert _set(db, "bill", 50) == {"from": 2, "to": 50}
    assert _last(db, FY) == 49


def test_set_next_update_lost_to_a_sale_rechecks():
    """A sale that takes numbers between the read and the write: the conditional update matches no
    row, and the second look refuses when the asked number is no longer above the issued one."""
    db = _db(**{FY: 10})
    real_table = db.table

    def racing(name):
        q = real_table(name)
        if name == "invoice_counters":
            orig_update = q.update

            def update(payload):
                for r in db.rows("invoice_counters"):
                    r["last_number"] = 12  # two sales landed: 11 and 12 are issued
                return orig_update(payload)
            q.update = update
        return q
    db.table = racing
    with pytest.raises(ValueError) as e:
        _set(db, "bill", 12)
    assert "more than 12" in str(e.value)
    assert _last(db, FY) == 12
    assert _audits(db) == []


def test_credit_note_series_separate():
    db = _db(**{FY: 1045, f"CN/{FY}": 3})
    assert _set(db, "credit_note", 20) == {"from": 4, "to": 20}
    assert _last(db, f"CN/{FY}") == 19
    assert _last(db, FY) == 1045
    assert _audits(db)[0]["metadata"]["series"] == "credit_note"
    with pytest.raises(ValueError) as e:
        _set(db, "credit_note", 19)
    assert str(e.value) == "The next number must be more than 19. 19 is already on a credit note."


def _store(db, **fields):
    db.add("app_settings", tenant_id=T, key="business_details", value=json.dumps(fields), is_secret=True)


def test_credit_note_uses_custom_prefix(monkeypatch):
    db = _db(**{f"CN/{FY}": 19})
    _store(db, credit_note_prefix="RN")
    monkeypatch.setattr(refunds, "fiscal_year", lambda _at: FY)
    assert refunds._credit_note(db, T) == "RN/2026-27/0020"


def test_credit_note_default_prefix_is_cn(monkeypatch):
    db = _db()
    monkeypatch.setattr(refunds, "fiscal_year", lambda _at: FY)
    assert refunds._credit_note(db, T) == "CN/2026-27/0001"
    _store(db, credit_note_prefix="bad one!")  # a broken stored value never blocks a refund
    assert refunds._credit_note(db, T) == "CN/2026-27/0002"


def test_credit_note_prefix_change_keeps_counter(monkeypatch):
    db = _db(**{f"CN/{FY}": 7})
    monkeypatch.setattr(refunds, "fiscal_year", lambda _at: FY)
    _store(db, credit_note_prefix="RN")
    assert refunds._credit_note(db, T) == "RN/2026-27/0008"
    assert _last(db, f"CN/{FY}") == 8
    assert [r["fy"] for r in db.rows("invoice_counters")] == [f"CN/{FY}"]


def test_credit_note_prefix_is_cleaned_defaulted_and_kept_apart_from_bills():
    base = svc._defaults(T, FakeSupabase())
    assert base["credit_note_prefix"] == "CN"
    assert svc.clean_update(base, {"credit_note_prefix": "rn"})["credit_note_prefix"] == "RN"
    assert svc.clean_update(base, {"credit_note_prefix": "  "})["credit_note_prefix"] == "CN"
    with pytest.raises(svc.BusinessDetailsError) as e:
        svc.clean_update(base, {"credit_note_prefix": "R-N"})
    assert "Credit note" in str(e.value)
    with pytest.raises(svc.BusinessDetailsError):
        svc.clean_update(base, {"bill_prefix": "DS", "credit_note_prefix": "DS"})


# ── the routes ──────────────────────────────────────────────────────────────────

@pytest.fixture
def routed(monkeypatch):
    from app.routes import business_details as route
    db = _db(**{FY: 1045, f"CN/{FY}": 3})
    _store(db, bill_prefix="DS", credit_note_prefix="RN")
    monkeypatch.setattr(route, "get_supabase", lambda: db)
    monkeypatch.setattr(svc, "get_supabase", lambda: db)
    monkeypatch.setattr(route, "fiscal_year", lambda _at: FY)
    return route, db


def test_bill_numbers_read_shows_real_next_and_samples(routed):
    route, _db_ = routed
    out = route.read_bill_numbers(ctx=OWNER)
    assert out == {
        "fy": FY,
        "bill": {"prefix": "DS", "next": 1046, "sample": "DS/26-27/1046"},
        "credit_note": {"prefix": "RN", "next": 4, "sample": "RN/2026-27/0004"},
    }


def test_bill_numbers_put_refusal_is_a_plain_400(routed):
    route, db = routed
    with pytest.raises(HTTPException) as e:
        route.update_bill_numbers(route.BillNumberIn(series="bill", next_number=1000), ctx=OWNER)
    assert e.value.status_code == 400
    assert e.value.detail == "The next number must be more than 1045. 1045 is already on a bill."
    out = route.update_bill_numbers(route.BillNumberIn(series="bill", next_number=1100), ctx=OWNER)
    assert out["bill"]["next"] == 1100 and out["bill"]["sample"] == "DS/26-27/1100"
    assert _last(db, FY) == 1099


def test_bill_numbers_route_needs_settings_and_deals_manage(routed):
    from app.dependencies.auth import get_current_user
    from app.dependencies.tenant import get_tenant_and_role
    from app.main import app
    route, db = routed

    def client(ctx):
        app.dependency_overrides[get_current_user] = lambda: {"user_id": ctx["user_id"]}
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx
        return TestClient(app)

    try:
        for perms in (["settings.manage"], ["deals.manage"], ["settings.view", "deals.manage"]):
            ctx = {"tenant_id": T, "user_id": "u2", "role": "member", "permissions": perms}
            c = client(ctx)
            assert c.get("/api/v1/business-details/bill-numbers").status_code == 403
            r = c.put("/api/v1/business-details/bill-numbers", json={"series": "bill", "next_number": 2000})
            assert r.status_code == 403
        assert _last(db, FY) == 1045
        ctx = {"tenant_id": T, "user_id": "u3", "role": "manager", "permissions": ["settings.manage", "deals.manage"]}
        assert client(ctx).get("/api/v1/business-details/bill-numbers").status_code == 200
        assert client(OWNER).get("/api/v1/business-details/bill-numbers").status_code == 200
    finally:
        app.dependency_overrides.clear()
    with pytest.raises(HTTPException) as e:
        route.require_bill_numbers(ctx={"tenant_id": T, "role": "member", "permissions": ["settings.manage"]})
    assert e.value.status_code == 403
