"""The document helpers that outlived the sort pipeline: facts edit, line lookup, delete."""
import pytest

from app.services import knowledge_docs as docs
from app.services import knowledge_versions as kv
from knowledge_sort_helpers import T, add_doc, env  # noqa: F401  (env is a fixture)


def test_update_facts_works_without_sorted_at(env):
    doc = add_doc(env.db, status="indexed", sorted_at=None, full_text="old", campaign_tag_id="c1")
    env.db.add("knowledge_chunks", tenant_id=T, document_id=doc["id"], content="old")

    result = docs.update_facts(env.db, T, doc["id"], "  x  ", "u1")

    assert result == {"facts": "x", "campaign_tag_id": "c1"}
    saved = next(d for d in env.db.rows("knowledge_documents") if d["id"] == doc["id"])
    assert saved["full_text"] == "x"
    assert [v["reason"] for v in kv.list_versions(env.db, T, "facts", doc["id"])] == ["edit"]
    assert env.db.rows("knowledge_chunks") == []


def test_update_facts_on_a_missing_document_is_not_found(env):
    with pytest.raises(docs.NotFoundError) as e:
        docs.update_facts(env.db, T, "nope", "x", None)
    assert e.value.status == 404
    assert isinstance(e.value, docs.KnowledgeError)


def test_delete_document_row_removes_the_row_and_rejects_unknown_ids(env):
    doc = add_doc(env.db, status="indexed")
    docs.delete_document_row(env.db, T, doc["id"])
    assert env.db.rows("knowledge_documents") == []
    with pytest.raises(docs.NotFoundError):
        docs.delete_document_row(env.db, T, doc["id"])


def test_doc_line_id_reads_the_documents_business(env):
    doc = add_doc(env.db, business_line_id="line-a")
    assert docs.doc_line_id(env.db, T, doc["id"]) == "line-a"
    assert docs.doc_line_id(env.db, T, "missing") is None
