"""Businesses on one number: knowledge search, upload and re-tagging respect the lead's business.
Deploy safety: with the feature off (or a scope of None) the RPC args are exactly what they were
before migration 369, so this code runs against a database that has not been migrated yet."""
import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.routes import knowledge
from app.services import business_lines as bl
from app.services import knowledge_service as ks_svc
from fake_supabase import FakeSupabase

T = "tenant-1"
LINE_A = "11111111-1111-1111-1111-111111111111"
LINE_B = "22222222-2222-2222-2222-222222222222"
OTHER_TENANT_LINE = "33333333-3333-3333-3333-333333333333"
DOC = "44444444-4444-4444-4444-444444444444"
BASE_ARGS = {"query_embedding": "[0.1]", "p_tenant_id": T, "match_count": 5, "p_campaign_tag_id": None}


@pytest.fixture
def db(monkeypatch):
    db = FakeSupabase()
    monkeypatch.setattr(ks_svc, "get_supabase", lambda: db)
    monkeypatch.setattr(knowledge, "get_supabase", lambda: db)
    db.calls = []

    def record(name):
        def handler(params):
            db.calls.append((name, dict(params)))
            return [{"content": "chunk text", "document_id": DOC}]
        return handler

    db.rpc_handlers["match_knowledge_chunks"] = record("match_knowledge_chunks")
    db.rpc_handlers["keyword_match_chunks"] = record("keyword_match_chunks")
    db.rpc_handlers["insert_knowledge_chunk"] = record("insert_knowledge_chunk")

    async def fake_embed_query(query, tenant_id=None):
        return [0.1]

    async def fake_embed_texts(texts, input_type=None, tenant_id=None):
        return [[0.1] for _ in texts]

    import app.services.embeddings as emb
    monkeypatch.setattr(emb, "embed_query", fake_embed_query)
    monkeypatch.setattr(emb, "embed_texts", fake_embed_texts)
    monkeypatch.setattr(emb, "to_pgvector", lambda e: "[0.1]")
    return db


def _rpc_args(db, name):
    return [p for n, p in db.calls if n == name]


def test_semantic_passes_line_id(db):
    scope = bl.LineScope(True, LINE_A, {"id": LINE_A})
    rows = asyncio.run(ks_svc._semantic_search(db, T, "price?", None, line_scope=scope))
    assert rows
    assert _rpc_args(db, "match_knowledge_chunks") == [{**BASE_ARGS, "p_line_id": LINE_A}]


def test_unpicked_passes_shared_only(db):
    scope = bl.LineScope(True, None, None)
    asyncio.run(ks_svc._semantic_search(db, T, "price?", None, line_scope=scope))
    ks_svc._keyword_search(db, T, "price?", None, line_scope=scope)
    assert _rpc_args(db, "match_knowledge_chunks") == [{**BASE_ARGS, "p_shared_only": True}]
    kw = _rpc_args(db, "keyword_match_chunks")[0]
    assert kw["p_shared_only"] is True and "p_line_id" not in kw


@pytest.mark.parametrize("scope", [None, bl.LineScope(False, None, None)])
def test_inactive_passes_neither(db, scope):
    asyncio.run(ks_svc._semantic_search(db, T, "price?", None, line_scope=scope))
    ks_svc._keyword_search(db, T, "price?", None, line_scope=scope)
    assert _rpc_args(db, "match_knowledge_chunks") == [BASE_ARGS]   # byte-for-byte pre-369
    assert _rpc_args(db, "keyword_match_chunks") == [
        {"p_query": "price?", "p_tenant_id": T, "match_count": 5, "p_campaign_tag_id": None}]


def test_get_knowledge_context_threads_the_scope(db, monkeypatch):
    monkeypatch.setattr("app.config_dynamic.get_setting", lambda *a, **k: "semantic")
    scope = bl.LineScope(True, LINE_B, {"id": LINE_B})
    out = asyncio.run(ks_svc.get_knowledge_context(T, query="price?", line_scope=scope))
    assert "chunk text" in out
    assert _rpc_args(db, "match_knowledge_chunks")[0]["p_line_id"] == LINE_B


def test_full_text_fallback_filters_other_line(db):
    db.add("knowledge_documents", tenant_id=T, status="indexed", name="A", full_text="a facts", business_line_id=LINE_A)
    db.add("knowledge_documents", tenant_id=T, status="indexed", name="B", full_text="b facts", business_line_id=LINE_B)
    db.add("knowledge_documents", tenant_id=T, status="indexed", name="S", full_text="shared facts", business_line_id=None)
    scope = bl.LineScope(True, LINE_A, {"id": LINE_A})
    out = ks_svc._full_text_context(T, db, None, line_scope=scope)
    assert "a facts" in out and "shared facts" in out and "b facts" not in out
    unpicked = ks_svc._full_text_context(T, db, None, line_scope=bl.LineScope(True, None, None))
    assert "shared facts" in unpicked and "a facts" not in unpicked and "b facts" not in unpicked
    off = ks_svc._full_text_context(T, db, None)
    assert "a facts" in off and "b facts" in off   # feature off: everything, as before


def test_full_text_does_not_ask_for_the_new_column_when_inactive(db):
    seen = []
    real = db.table

    def spy(name):
        q = real(name)
        orig = q.select
        q.select = lambda cols="*", **kw: (seen.append(cols), orig(cols, **kw))[1]
        return q

    db.table = spy
    ks_svc._full_text_context(T, db, None)
    ks_svc._full_text_context(T, db, None, line_scope=bl.LineScope(False, None, None))
    assert seen and all("business_line_id" not in c for c in seen)


def test_chunks_carry_the_line_only_when_the_document_has_one(db):
    asyncio.run(ks_svc._index_chunks(DOC, T, "some facts", db))
    asyncio.run(ks_svc._index_chunks(DOC, T, "some facts", db, business_line_id=LINE_A))
    first, second = _rpc_args(db, "insert_knowledge_chunk")
    assert "p_line_id" not in first            # byte-for-byte pre-369
    assert second["p_line_id"] == LINE_A


def _client(db, role="owner", permissions=None):
    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api/v1/knowledge")
    ctx = {"tenant_id": T, "role": role, "user_id": "u1", "permissions": permissions or []}
    app.dependency_overrides[get_tenant_and_role] = lambda: ctx
    app.dependency_overrides[get_tenant_id] = lambda: T
    return TestClient(app)


def _lines(db):
    db.add("business_lines", id=LINE_A, tenant_id=T, name="Astro", active=True)
    db.add("business_lines", id=LINE_B, tenant_id=T, name="Books", active=False)
    db.add("business_lines", id=OTHER_TENANT_LINE, tenant_id="tenant-2", name="Other", active=True)


def _upload(client, line):
    data = {} if line is None else {"business_line_id": line}
    return client.post("/api/v1/knowledge/upload-document", files={"file": ("a.txt", b"hello", "text/plain")}, data=data)


@pytest.fixture
def uploads(db, monkeypatch):
    started = []

    async def fake_process(**kw):
        started.append(kw)

    monkeypatch.setattr(knowledge, "process_document", fake_process)
    _lines(db)
    return started


@pytest.mark.parametrize("bad", [OTHER_TENANT_LINE, LINE_B, "not-a-uuid", "55555555-5555-5555-5555-555555555555"])
def test_upload_rejects_a_line_that_is_not_an_active_line_of_this_tenant(db, uploads, bad):
    res = _upload(_client(db), bad)
    assert res.status_code == 400
    assert db.rows("knowledge_documents") == [] and uploads == []


def test_upload_stores_the_line_on_the_document(db, uploads):
    res = _upload(_client(db), LINE_A)
    assert res.status_code == 200, res.text
    assert db.rows("knowledge_documents")[0]["business_line_id"] == LINE_A


@pytest.mark.parametrize("line", [None, ""])
def test_upload_without_a_line_is_shared_and_adds_no_new_column(db, uploads, line):
    res = _upload(_client(db), line)
    assert res.status_code == 200, res.text
    assert "business_line_id" not in db.rows("knowledge_documents")[0]   # unmigrated DB still works


def _doc_with_chunks(db, line=None):
    db.add("knowledge_documents", id=DOC, tenant_id=T, name="a.txt", business_line_id=line)
    db.add("knowledge_chunks", tenant_id=T, document_id=DOC, content="c1", business_line_id=line)
    db.add("knowledge_chunks", tenant_id=T, document_id=DOC, content="c2", business_line_id=line)
    other = db.add("knowledge_chunks", tenant_id="tenant-2", document_id=DOC, content="x", business_line_id=None)
    return other


def test_patch_moves_chunks(db):
    _lines(db)
    other = _doc_with_chunks(db)
    res = _client(db).patch(f"/api/v1/knowledge/documents/{DOC}/business-line", json={"business_line_id": LINE_A})
    assert res.status_code == 200, res.text
    assert db.rows("knowledge_documents")[0]["business_line_id"] == LINE_A
    mine = [c for c in db.rows("knowledge_chunks") if c["tenant_id"] == T]
    assert [c["business_line_id"] for c in mine] == [LINE_A, LINE_A]
    assert next(c for c in db.rows("knowledge_chunks") if c["id"] == other["id"])["business_line_id"] is None


def test_patch_null_moves_back_to_shared(db):
    _lines(db)
    _doc_with_chunks(db, LINE_A)
    res = _client(db).patch(f"/api/v1/knowledge/documents/{DOC}/business-line", json={"business_line_id": None})
    assert res.status_code == 200, res.text
    assert db.rows("knowledge_documents")[0]["business_line_id"] is None
    assert [c["business_line_id"] for c in db.rows("knowledge_chunks") if c["tenant_id"] == T] == [None, None]


def test_patch_rejects_bad_targets(db):
    _lines(db)
    _doc_with_chunks(db)
    c = _client(db)
    url = f"/api/v1/knowledge/documents/{DOC}/business-line"
    assert c.patch(url, json={"business_line_id": OTHER_TENANT_LINE}).status_code == 400
    assert c.patch(url, json={"business_line_id": LINE_B}).status_code == 400   # archived
    assert c.patch("/api/v1/knowledge/documents/55555555-5555-5555-5555-555555555555/business-line",
                   json={"business_line_id": LINE_A}).status_code == 404
    assert c.patch("/api/v1/knowledge/documents/not-a-uuid/business-line", json={"business_line_id": LINE_A}).status_code == 422
    assert db.rows("knowledge_documents")[0].get("business_line_id") is None


def test_patch_needs_the_manage_permission(db):
    _lines(db)
    _doc_with_chunks(db)
    res = _client(db, role="member", permissions=["knowledge.view"]).patch(
        f"/api/v1/knowledge/documents/{DOC}/business-line", json={"business_line_id": LINE_A})
    assert res.status_code == 403


def test_patch_keeps_an_archived_label_on_an_unchanged_save(db):
    _lines(db)
    _doc_with_chunks(db, LINE_B)   # LINE_B is archived
    res = _client(db).patch(f"/api/v1/knowledge/documents/{DOC}/business-line", json={"business_line_id": LINE_B})
    assert res.status_code == 200, res.text
    assert db.rows("knowledge_documents")[0]["business_line_id"] == LINE_B


def test_patch_by_a_non_owner_moves_the_file_and_leaves_every_business_text_alone(db):
    """A file can't change a business's About any more, so knowledge.manage is enough to move it."""
    _lines(db)
    line_c = "66666666-6666-6666-6666-666666666666"
    db.add("business_lines", id=line_c, tenant_id=T, name="Calls", active=True, about="Calls.")
    next(r for r in db.rows("business_lines") if r["id"] == LINE_A)["about"] = "Astro.\n- Never predict."
    db.add("knowledge_documents", id=DOC, tenant_id=T, name="a.txt", business_line_id=LINE_A,
           rule_lines=["- Never predict."])
    db.add("knowledge_chunks", tenant_id=T, document_id=DOC, content="c1", business_line_id=LINE_A)
    member = _client(db, role="member", permissions=["knowledge.view", "knowledge.manage"])
    res = member.patch(f"/api/v1/knowledge/documents/{DOC}/business-line", json={"business_line_id": line_c})
    assert res.status_code == 200, res.text
    assert db.rows("knowledge_documents")[0]["business_line_id"] == line_c
    assert db.rows("knowledge_chunks")[0]["business_line_id"] == line_c
    abouts = {r["id"]: r.get("about") for r in db.rows("business_lines")}
    assert abouts[line_c] == "Calls." and abouts[LINE_A] == "Astro.\n- Never predict."


def test_index_facts_gives_the_chunks_the_documents_line(db, monkeypatch):
    from app.services import knowledge_docs as ks
    monkeypatch.setattr(ks, "get_supabase", lambda: db)
    db.add("knowledge_documents", id=DOC, tenant_id=T, name="a.txt", business_line_id=LINE_A)
    asyncio.run(ks.index_facts(T, DOC, "facts", None))
    assert _rpc_args(db, "insert_knowledge_chunk")[0]["p_line_id"] == LINE_A
