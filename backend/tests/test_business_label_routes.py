"""Businesses on one number: the save routes for teach answers, offers, catalogue items and packages
accept an optional business_line_id (an active business of THIS tenant, else 400; none = Shared).
Deploy safety: a save that does not send the label never writes the column (migration 369)."""
from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.main import app
from app.routes import ai_teach, catalog
from app.services.ai_teach import today_ist
from tests.fake_supabase import FakeSupabase

T = "tenant-1"
MINE = "11111111-1111-1111-1111-111111111111"
ARCHIVED = "22222222-2222-2222-2222-222222222222"
OTHER = "33333333-3333-3333-3333-333333333333"
TODAY = today_ist().isoformat()
SOON = (today_ist() + timedelta(days=30)).isoformat()
WRONG = "That business wasn't found. Pick one of your active businesses."


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase()
    fake.add("business_lines", id=MINE, tenant_id=T, name="Astro", active=True)
    fake.add("business_lines", id=ARCHIVED, tenant_id=T, name="Old", active=False)
    fake.add("business_lines", id=OTHER, tenant_id="tenant-2", name="Other", active=True)
    monkeypatch.setattr(ai_teach, "get_supabase", lambda: fake)
    monkeypatch.setattr(catalog, "get_supabase", lambda: fake)

    async def no_embed(*a, **k):
        return None
    monkeypatch.setattr(catalog, "embed_and_store_catalog_item", no_embed)
    ctx = {"tenant_id": T, "role": "owner", "user_id": "u1", "permissions": []}
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
    app.dependency_overrides[get_tenant_and_role] = lambda: ctx
    app.dependency_overrides[get_tenant_id] = lambda: T
    yield fake
    app.dependency_overrides.clear()


@pytest.fixture
def client(db):
    return TestClient(app)


def _offer(db, **kw):
    return db.add("ai_offers", tenant_id=T, title="Diwali", details=None, starts_on=TODAY,
                  ends_on=SOON, source="manual", deleted_at=None, **kw)


def _item(db, **kw):
    return db.add("ai_teach_items", tenant_id=T, kind="word", prompt="hours?", reply="9 to 5",
                  match_key="hours", source="manual", times_taught=1, **kw)


# ---------------------------------------------------------------- teach answers

def test_add_item_rejects_other_tenant_line(client, db):
    for bad in (OTHER, ARCHIVED, "not-a-uuid"):
        r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "hours?", "reply": "9 to 5", "business_line_id": bad})
        assert r.status_code == 400 and r.json()["detail"] == WRONG
    assert db.rows("ai_teach_items") == []


def test_add_item_accepts_own_line_and_shared(client, db):
    r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "hours?", "reply": "9 to 5", "business_line_id": MINE})
    assert r.status_code == 200 and db.rows("ai_teach_items")[0]["business_line_id"] == MINE
    r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "price?", "reply": "100", "business_line_id": None})
    assert r.status_code == 200 and db.rows("ai_teach_items")[1]["business_line_id"] is None


def test_add_item_without_label_never_writes_the_column(client, db):
    r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "hours?", "reply": "9 to 5"})
    assert r.status_code == 200 and "business_line_id" not in db.rows("ai_teach_items")[0]


def test_edit_item_rejects_other_tenant_line(client, db):
    row = _item(db)
    r = client.patch(f"/api/v1/ai-teach/items/{row['id']}", json={"business_line_id": OTHER})
    assert r.status_code == 400
    assert "business_line_id" not in db.rows("ai_teach_items")[0]


def test_edit_item_moves_to_own_line_then_shared(client, db):
    row = _item(db)
    assert client.patch(f"/api/v1/ai-teach/items/{row['id']}", json={"business_line_id": MINE}).status_code == 200
    assert db.rows("ai_teach_items")[0]["business_line_id"] == MINE
    assert client.patch(f"/api/v1/ai-teach/items/{row['id']}", json={"business_line_id": None}).status_code == 200
    assert db.rows("ai_teach_items")[0]["business_line_id"] is None


def test_edit_item_without_label_leaves_it_alone(client, db):
    row = _item(db, business_line_id=MINE)
    assert client.patch(f"/api/v1/ai-teach/items/{row['id']}", json={"reply": "10 to 6"}).status_code == 200
    assert db.rows("ai_teach_items")[0]["business_line_id"] == MINE


# ---------------------------------------------------------------- offers

def test_add_offer_rejects_other_tenant_line(client, db):
    r = client.post("/api/v1/ai-teach/offers", json={"title": "Diwali", "ends_on": SOON, "business_line_id": OTHER})
    assert r.status_code == 400 and r.json()["detail"] == WRONG
    assert db.rows("ai_offers") == []


def test_add_offer_accepts_own_line(client, db):
    r = client.post("/api/v1/ai-teach/offers", json={"title": "Diwali", "ends_on": SOON, "business_line_id": MINE})
    assert r.status_code == 200 and db.rows("ai_offers")[0]["business_line_id"] == MINE


def test_add_offer_without_label_never_writes_the_column(client, db):
    r = client.post("/api/v1/ai-teach/offers", json={"title": "Diwali", "ends_on": SOON})
    assert r.status_code == 200 and "business_line_id" not in db.rows("ai_offers")[0]


def test_edit_offer_rejects_other_tenant_line(client, db):
    row = _offer(db)
    r = client.patch(f"/api/v1/ai-teach/offers/{row['id']}", json={"business_line_id": OTHER})
    assert r.status_code == 400
    assert "business_line_id" not in db.rows("ai_offers")[0]


def test_edit_offer_accepts_own_line(client, db):
    row = _offer(db)
    r = client.patch(f"/api/v1/ai-teach/offers/{row['id']}", json={"business_line_id": MINE})
    assert r.status_code == 200 and db.rows("ai_offers")[0]["business_line_id"] == MINE


# ---------------------------------------------------------------- catalogue items

def test_create_catalog_item_rejects_other_tenant_line(client, db):
    r = client.post("/api/v1/catalog/items", json={"name": "Saree", "business_line_id": OTHER})
    assert r.status_code == 400 and r.json()["detail"] == WRONG
    assert db.rows("catalog_items") == []


def test_create_catalog_item_accepts_own_line_and_omits_column_when_unsent(client, db):
    assert client.post("/api/v1/catalog/items", json={"name": "Saree", "business_line_id": MINE}).status_code == 200
    assert client.post("/api/v1/catalog/items", json={"name": "Shirt"}).status_code == 200
    first, second = db.rows("catalog_items")
    assert first["business_line_id"] == MINE and "business_line_id" not in second


def test_update_catalog_item_rejects_other_tenant_line(client, db):
    row = db.add("catalog_items", tenant_id=T, name="Saree", item_type="product", status="draft")
    r = client.patch(f"/api/v1/catalog/items/{row['id']}", json={"business_line_id": OTHER})
    assert r.status_code == 400
    assert "business_line_id" not in db.rows("catalog_items")[0]


def test_update_catalog_item_accepts_own_line_then_shared(client, db):
    row = db.add("catalog_items", tenant_id=T, name="Saree", item_type="product", status="draft")
    assert client.patch(f"/api/v1/catalog/items/{row['id']}", json={"business_line_id": MINE}).status_code == 200
    assert db.rows("catalog_items")[0]["business_line_id"] == MINE
    assert client.patch(f"/api/v1/catalog/items/{row['id']}", json={"business_line_id": None}).status_code == 200
    assert db.rows("catalog_items")[0]["business_line_id"] is None


# ---------------------------------------------------------------- packages (intake config)

def _pkg(key, **kw):
    return {"key": key, "name": key.title(), "amount_paise": 1000, "description": "", **kw}


def _patch_packages(client, db, packages, monkeypatch):
    from app.routes import app_settings
    monkeypatch.setattr(app_settings, "get_supabase", lambda: db)
    saved = {}
    with patch("app.routes.app_settings.get_intake_config", return_value={"packages": [], "amount_paise": 0}), \
         patch("app.routes.app_settings.save_intake_config", side_effect=lambda t, c: saved.update(c)):
        r = client.patch("/api/v1/settings/intake-config", json={"packages": packages})
    return r, saved


def test_packages_reject_other_tenant_line(client, db, monkeypatch):
    for bad in (OTHER, ARCHIVED):
        r, saved = _patch_packages(client, db, [_pkg("basic", business_line_id=bad)], monkeypatch)
        assert r.status_code == 400 and r.json()["detail"] == WRONG
        assert saved == {}


def test_packages_accept_own_line_on_top_level_only(client, db, monkeypatch):
    tree = [_pkg("books", business_line_id=MINE, amount_paise=0,
                 options=[_pkg("one", business_line_id=OTHER), _pkg("two")]),
            _pkg("shared")]
    r, saved = _patch_packages(client, db, tree, monkeypatch)
    assert r.status_code == 200
    top = saved["packages"]
    assert top[0]["business_line_id"] == MINE
    assert "business_line_id" not in top[0]["options"][0]   # a label on a nested option is dropped, not validated
    assert "business_line_id" not in top[1]                 # no label = Shared


# ---------------------------------------------------------------- same question taught for another business

def test_same_question_for_another_business_is_409_and_changes_nothing(client, db):
    _item(db, business_line_id=MINE)
    r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "Hours?", "reply": "24x7", "business_line_id": None})
    assert r.status_code == 409
    assert r.json()["detail"] == ("This question is already taught for Astro. "
                                  "Edit that answer or change its business.")
    row = db.rows("ai_teach_items")[0]
    assert row["reply"] == "9 to 5" and row["business_line_id"] == MINE and row["times_taught"] == 1


def test_same_question_taught_for_shared_names_shared(client, db):
    _item(db, business_line_id=None)
    r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "hours?", "reply": "24x7", "business_line_id": MINE})
    assert r.status_code == 409
    assert r.json()["detail"] == ("This question is already taught for Shared. "
                                  "Edit that answer or change its business.")
    assert db.rows("ai_teach_items")[0]["business_line_id"] is None


def test_same_question_same_business_still_updates(client, db):
    _item(db, business_line_id=MINE)
    r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "hours?", "reply": "24x7", "business_line_id": MINE})
    assert r.status_code == 200
    row = db.rows("ai_teach_items")[0]
    assert row["reply"] == "24x7" and row["times_taught"] == 2


def test_same_question_without_a_label_keeps_todays_behaviour(client, db):
    _item(db, business_line_id=MINE)
    r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "hours?", "reply": "24x7"})
    assert r.status_code == 200
    row = db.rows("ai_teach_items")[0]
    assert row["reply"] == "24x7" and row["business_line_id"] == MINE


# ---------------------------------------------------------------- archived label kept on an unchanged save

def test_edit_item_keeps_its_archived_label_on_an_unchanged_save(client, db):
    row = _item(db, business_line_id=ARCHIVED)
    r = client.patch(f"/api/v1/ai-teach/items/{row['id']}", json={"reply": "10 to 6", "business_line_id": ARCHIVED})
    assert r.status_code == 200
    assert db.rows("ai_teach_items")[0]["business_line_id"] == ARCHIVED


def test_edit_item_cannot_newly_pick_an_archived_label(client, db):
    row = _item(db, business_line_id=MINE)
    r = client.patch(f"/api/v1/ai-teach/items/{row['id']}", json={"business_line_id": ARCHIVED})
    assert r.status_code == 400 and r.json()["detail"] == WRONG
    assert db.rows("ai_teach_items")[0]["business_line_id"] == MINE


def test_add_item_same_question_keeps_its_archived_label(client, db):
    _item(db, business_line_id=ARCHIVED)
    r = client.post("/api/v1/ai-teach/items", json={"kind": "word", "prompt": "hours?", "reply": "8 to 4", "business_line_id": ARCHIVED})
    assert r.status_code == 200
    assert db.rows("ai_teach_items")[0]["business_line_id"] == ARCHIVED
    assert db.rows("ai_teach_items")[0]["reply"] == "8 to 4"


def test_edit_offer_keeps_its_archived_label_but_cannot_pick_one(client, db):
    kept = _offer(db, business_line_id=ARCHIVED)
    r = client.patch(f"/api/v1/ai-teach/offers/{kept['id']}", json={"title": "Pongal", "business_line_id": ARCHIVED})
    assert r.status_code == 200 and db.rows("ai_offers")[0]["business_line_id"] == ARCHIVED
    moved = _offer(db, business_line_id=MINE)
    r = client.patch(f"/api/v1/ai-teach/offers/{moved['id']}", json={"business_line_id": ARCHIVED})
    assert r.status_code == 400 and db.rows("ai_offers")[1]["business_line_id"] == MINE


def test_update_catalog_item_keeps_its_archived_label_but_cannot_pick_one(client, db):
    kept = db.add("catalog_items", tenant_id=T, name="Saree", item_type="product", status="draft",
                  business_line_id=ARCHIVED)
    r = client.patch(f"/api/v1/catalog/items/{kept['id']}", json={"name": "Silk saree", "business_line_id": ARCHIVED})
    assert r.status_code == 200 and db.rows("catalog_items")[0]["business_line_id"] == ARCHIVED
    moved = db.add("catalog_items", tenant_id=T, name="Shirt", item_type="product", status="draft",
                   business_line_id=MINE)
    r = client.patch(f"/api/v1/catalog/items/{moved['id']}", json={"business_line_id": ARCHIVED})
    assert r.status_code == 400 and db.rows("catalog_items")[1]["business_line_id"] == MINE


def test_other_tenant_label_is_refused_even_when_stored(client, db):
    row = _item(db, business_line_id=OTHER)
    r = client.patch(f"/api/v1/ai-teach/items/{row['id']}", json={"business_line_id": OTHER})
    assert r.status_code == 400


def _patch_packages_over(client, db, stored, packages, monkeypatch):
    from app.routes import app_settings
    monkeypatch.setattr(app_settings, "get_supabase", lambda: db)
    saved = {}
    with patch("app.routes.app_settings.get_intake_config", return_value={"packages": stored, "amount_paise": 0}), \
         patch("app.routes.app_settings.save_intake_config", side_effect=lambda t, c: saved.update(c)):
        r = client.patch("/api/v1/settings/intake-config", json={"packages": packages})
    return r, saved


def test_packages_keep_an_archived_label_on_the_same_package(client, db, monkeypatch):
    stored = [_pkg("books", business_line_id=ARCHIVED), _pkg("call", business_line_id=MINE)]
    sent = [_pkg("books", business_line_id=ARCHIVED, amount_paise=2000), _pkg("call", business_line_id=MINE)]
    r, saved = _patch_packages_over(client, db, stored, sent, monkeypatch)
    assert r.status_code == 200
    assert saved["packages"][0]["business_line_id"] == ARCHIVED


def test_packages_cannot_move_an_archived_label_to_another_package(client, db, monkeypatch):
    stored = [_pkg("books", business_line_id=ARCHIVED), _pkg("call", business_line_id=MINE)]
    sent = [_pkg("books", business_line_id=ARCHIVED), _pkg("call", business_line_id=ARCHIVED)]
    r, saved = _patch_packages_over(client, db, stored, sent, monkeypatch)
    assert r.status_code == 400 and r.json()["detail"] == WRONG
    assert saved == {}


# ---------------------------------------------------------------- knowledge file list (deploy safety)

def test_document_list_falls_back_when_the_column_is_missing(db, monkeypatch):
    from app.routes import knowledge
    monkeypatch.setattr(knowledge, "get_supabase", lambda: db)
    db.add("knowledge_documents", tenant_id=T, name="a.pdf", status="indexed", business_line_id=MINE)
    asked = []
    real = db.table

    def spy(name):
        q = real(name)
        if name != "knowledge_documents":
            return q
        orig = q.select

        def select(cols="*", **kw):
            asked.append(cols)
            if "business_line_id" in cols:
                raise Exception('column knowledge_documents.business_line_id does not exist')
            return orig(cols, **kw)
        q.select = select
        return q

    db.table = spy
    r = TestClient(app).get("/api/v1/knowledge/documents")
    assert r.status_code == 200 and len(r.json()["data"]) == 1
    # newest columns first, then without migration 372's, then without 369's
    assert "business_line_id" in asked[0] and "business_line_id" not in asked[-1]


def test_document_list_includes_the_label_when_the_column_exists(db, monkeypatch):
    from app.routes import knowledge
    monkeypatch.setattr(knowledge, "get_supabase", lambda: db)
    db.add("knowledge_documents", tenant_id=T, name="a.pdf", status="indexed", business_line_id=MINE)
    r = TestClient(app).get("/api/v1/knowledge/documents")
    assert r.status_code == 200 and r.json()["data"][0]["business_line_id"] == MINE
