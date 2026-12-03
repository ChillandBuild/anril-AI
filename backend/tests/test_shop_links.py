from datetime import datetime, timedelta, timezone

from app.services import shop_links
from tests.fake_supabase import FakeSupabase


def _now():
    return datetime.now(timezone.utc)


def _db():
    db = FakeSupabase()
    db.rows("leads").append({"id": "L1", "tenant_id": "T1", "name": "Priya", "phone": "9111", "deleted_at": None})
    db.rows("leads").append({"id": "L2", "tenant_id": "T2", "name": "Ravi", "phone": "9222", "deleted_at": None})
    return db


def _expiry(db, token):
    row = next(r for r in db.rows("shop_links") if r["token"] == token)
    return datetime.fromisoformat(row["expires_at"])


def test_issue_reuses_live_token():
    db = _db()
    first = shop_links.issue_token(db, "T1", "L1")
    assert shop_links.issue_token(db, "T1", "L1") == first
    assert len(db.rows("shop_links")) == 1


def test_issue_extends_expiry():
    db = _db()
    token = shop_links.issue_token(db, "T1", "L1")
    db.rows("shop_links")[0]["expires_at"] = (_now() + timedelta(days=2)).isoformat()
    shop_links.issue_token(db, "T1", "L1")
    assert _expiry(db, token) > _now() + timedelta(days=29)


def test_issue_new_after_expiry():
    db = _db()
    old = shop_links.issue_token(db, "T1", "L1")
    db.rows("shop_links")[0]["expires_at"] = (_now() - timedelta(minutes=1)).isoformat()
    new = shop_links.issue_token(db, "T1", "L1")
    assert new != old and len(new) >= 22
    assert len(db.rows("shop_links")) == 2


def test_expired_token_is_none():
    db = _db()
    token = shop_links.issue_token(db, "T1", "L1")
    db.rows("shop_links")[0]["expires_at"] = (_now() - timedelta(minutes=1)).isoformat()
    assert shop_links.resolve(db, token) is None


def test_unknown_token_is_none():
    assert shop_links.resolve(_db(), "nope" * 8) is None


def test_deleted_lead_is_none():
    db = _db()
    token = shop_links.issue_token(db, "T1", "L1")
    db.rows("leads")[0]["deleted_at"] = _now().isoformat()
    assert shop_links.resolve(db, token) is None


def test_token_scopes_to_its_lead():
    db = _db()
    t1 = shop_links.issue_token(db, "T1", "L1")
    t2 = shop_links.issue_token(db, "T2", "L2")
    assert shop_links.resolve(db, t1) == {"tenant_id": "T1", "lead_id": "L1", "name": "Priya", "phone": "9111"}
    assert shop_links.resolve(db, t2) == {"tenant_id": "T2", "lead_id": "L2", "name": "Ravi", "phone": "9222"}
    assert db.rows("shop_links")[0]["last_opened_at"] is not None


def test_urls(monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://shop.example.com/")
    assert shop_links.shop_url("abc") == "https://shop.example.com/shop/abc"
    assert shop_links.product_url("abc", "I9") == "https://shop.example.com/shop/abc/p/I9"
