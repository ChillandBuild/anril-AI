"""An uploaded knowledge file is extracted, flagged by the no-AI instruction check, chunked and
made searchable directly: no AI sort, no review step, no 25 MB+ upload."""
import asyncio
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.routes import knowledge
from app.services import consistency
from app.services import knowledge_docs
from app.services import knowledge_service as svc
from app.services import llm_json
from knowledge_test_helpers import T, add_doc, env  # noqa: F401  (env is a fixture)

DOC = "00000000-0000-0000-0000-0000000000d1"

RULEBOOK = "\n".join([
    "Never say any price",
    "Always reply in Tamil",
    "❌ Don't share the phone number",
    "You are Anril's assistant",
    "Do not promise a delivery date",
    "Respond in English if the customer writes in English",
    "You must not discuss competitors",
    "Avoid long messages",
    "Ask for the pincode first, you are not to guess",
    "Never guarantee results",
])


def _client(env, monkeypatch):
    monkeypatch.setattr(knowledge, "get_supabase", lambda: env.db)
    monkeypatch.setattr(knowledge_docs, "get_supabase", lambda: env.db)
    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api/v1/knowledge")
    ctx = {"tenant_id": T, "role": "owner", "user_id": "u1", "permissions": []}
    app.dependency_overrides[get_tenant_and_role] = lambda: ctx
    app.dependency_overrides[get_tenant_id] = lambda: T
    return TestClient(app)


@pytest.fixture
def pipeline(env, monkeypatch):
    """process_document with a fake database, fake extraction, and a recording indexer."""
    monkeypatch.setattr(svc, "get_supabase", lambda: env.db)
    monkeypatch.setattr(knowledge_docs, "get_supabase", lambda: env.db)
    calls = {"index": [], "check": []}

    async def fake_index(document_id, tenant_id, text, db, campaign_tag_id=None, business_line_id=None):
        calls["index"].append((str(document_id), text))
        return 1

    async def fake_check(tenant_id):
        calls["check"].append(tenant_id)

    async def no_model(*a, **kw):
        raise AssertionError("the AI sort must not run on upload")

    monkeypatch.setattr(svc, "_index_chunks", fake_index)
    monkeypatch.setattr(consistency, "run_check_safely", fake_check)
    monkeypatch.setattr(llm_json, "llm_json", no_model)

    def run(text, **kw):
        monkeypatch.setattr(svc, "extract_text_from_file", lambda *a, **k: text)
        add_doc(env.db, id=DOC)
        asyncio.run(svc.process_document(DOC, T, b"x", "a.txt", "text/plain", **kw))
        return env.db.rows("knowledge_documents")[0]

    return run, calls


def test_the_sort_pipeline_is_gone():
    import importlib.util
    for name in ("knowledge_sort", "knowledge_sort_gate", "knowledge_sections"):
        assert importlib.util.find_spec(f"app.services.{name}") is None


def test_upload_over_25mb_is_413_and_nothing_stored(env, monkeypatch):
    client = _client(env, monkeypatch)
    big = b"x" * (knowledge.MAX_UPLOAD_BYTES + 1)
    res = client.post("/api/v1/knowledge/upload-document", files={"file": ("big.pdf", big, "application/pdf")})
    assert res.status_code == 413
    assert res.json()["detail"] == "This file is over 25 MB. Split it or compress it, then upload again."
    env.db.storage.from_.assert_not_called()
    assert env.db.rows("knowledge_documents") == []


def test_exactly_25mb_is_accepted(env, monkeypatch):
    client = _client(env, monkeypatch)
    started = []

    async def fake_process(**kw):
        started.append(kw)

    monkeypatch.setattr(knowledge, "process_document", fake_process)
    ok = b"x" * knowledge.MAX_UPLOAD_BYTES
    res = client.post("/api/v1/knowledge/upload-document", files={"file": ("ok.txt", ok, "text/plain")})
    assert res.status_code == 200, res.text
    assert len(started) == 1
    assert res.json()["looks_like_instructions"] is None   # not known until processing finishes


def test_process_document_indexes_without_ai(pipeline):
    run, calls = pipeline
    row = run("Logo design costs 2999.")
    assert row["status"] == "indexed"
    assert row["full_text"] == "Logo design costs 2999."
    assert row["source_text"] == "Logo design costs 2999."
    assert row["text_truncated"] is False
    assert row["looks_like_instructions"] is False
    assert len(calls["index"]) == 1 and calls["index"][0][0] == DOC
    assert calls["check"] == [T]
    assert row.get("sort_state") is None and row.get("sorted_at") is None   # no sort bookkeeping


def test_long_file_sets_text_truncated(pipeline):
    run, calls = pipeline
    row = run("a" * 50_001)
    assert row["text_truncated"] is True
    assert len(row["full_text"]) == 50_000
    assert len(calls["index"][0][1]) == 50_000


def test_exactly_50000_characters_is_not_truncated(pipeline):
    run, _ = pipeline
    row = run("a" * 50_000)
    assert row["text_truncated"] is False


def test_rulebook_upload_sets_flag(pipeline):
    run, _ = pipeline
    row = run(RULEBOOK)
    assert row["looks_like_instructions"] is True
    assert row["instruction_lines"] > 0
    assert row["status"] == "indexed"   # flagged, never blocked


def test_embedding_failure_keeps_the_file_usable(env, monkeypatch, pipeline):
    run, calls = pipeline

    async def boom(*a, **kw):
        raise RuntimeError("jina down")

    monkeypatch.setattr(svc, "_index_chunks", boom)
    row = run("Logo design costs 2999.")
    assert row["status"] == "indexed" and row["full_text"] == "Logo design costs 2999."   # full-text fallback serves
    assert calls["check"] == [T]


def test_empty_extraction_fails_the_document(pipeline):
    run, calls = pipeline
    row = run("")
    assert row["status"] == "failed" and "No text" in row["error_message"]
    assert calls["index"] == []


def test_replacing_a_file_deletes_the_old_one_after_the_new_is_indexed(env, monkeypatch, pipeline):
    run, calls = pipeline
    old = add_doc(env.db, id="00000000-0000-0000-0000-0000000000d2", status="indexed")
    run("New price list.", replaces_document_id=old["id"])
    assert [r["id"] for r in env.db.rows("knowledge_documents")] == [DOC]


def test_a_failed_replace_delete_never_fails_the_upload(env, monkeypatch, pipeline):
    run, _ = pipeline

    def boom(*a, **kw):
        raise RuntimeError("storage down")

    monkeypatch.setattr(knowledge_docs, "delete_document_row", boom)
    row = run("New price list.", replaces_document_id="00000000-0000-0000-0000-0000000000d2")
    assert row["status"] == "indexed"


def test_a_failed_consistency_check_never_fails_the_upload(env, monkeypatch, pipeline):
    run, _ = pipeline

    async def boom(tenant_id):
        raise RuntimeError("check down")

    monkeypatch.setattr(consistency, "run_check_safely", boom)
    assert run("Prices.")["status"] == "indexed"


@pytest.mark.parametrize("method, path", [
    ("get", "/documents/x/review"),
    ("post", "/documents/x/review/apply"),
    ("post", "/documents/x/review/discard"),
    ("post", "/documents/x/resort"),
    ("get", "/documents/x/delete-preview"),
])
def test_review_routes_gone(env, monkeypatch, method, path):
    client = _client(env, monkeypatch)
    assert getattr(client, method)(f"/api/v1/knowledge{path}").status_code in (404, 405)


def test_delete_does_not_touch_description(env, monkeypatch):
    saved = []
    from app.services import knowledge_versions as kv
    monkeypatch.setattr(kv, "save_description", lambda *a, **k: saved.append(a))
    doc = add_doc(env.db, status="indexed", id=DOC)
    res = _client(env, monkeypatch).delete(f"/api/v1/knowledge/documents/{doc['id']}")
    assert res.status_code == 200, res.text
    assert res.json() == {"success": True, "description_changed": False}
    assert env.db.rows("knowledge_documents") == []
    assert saved == []


def test_delete_unknown_document_is_404(env, monkeypatch):
    assert _client(env, monkeypatch).delete(f"/api/v1/knowledge/documents/{DOC}").status_code == 404


def test_documents_list_carries_the_new_flags(env, monkeypatch):
    add_doc(env.db, status="indexed", looks_like_instructions=True, instruction_lines=7,
            text_truncated=True, notice="note")
    row = _client(env, monkeypatch).get("/api/v1/knowledge/documents").json()["data"][0]
    assert (row["looks_like_instructions"], row["instruction_lines"], row["text_truncated"], row["notice"]) == (True, 7, True, "note")
