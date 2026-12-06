"""The document helpers that outlived the sort pipeline: facts edit, line lookup, delete."""
import pytest

from app.services import knowledge_docs as docs
from app.services import knowledge_versions as kv
from knowledge_test_helpers import T, add_doc, env  # noqa: F401  (env is a fixture)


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


# ─── restore ──────────────────────────────────────────────────────────────────

def test_restoring_a_description_writes_a_new_version(env):
    env.set_description("First")
    first = kv.current_description_version(env.db, T)
    kv.save_description(env.db, T, "Second", "edit", None)

    result = docs.restore_version(env.db, T, first["id"], user_id="u1", is_owner=True)
    assert result["description_changed"] is True
    assert env.description() == "First"
    assert [v["reason"] for v in kv.list_versions(env.db, T, "description")] == ["restore", "edit", "baseline"]


def test_restoring_an_empty_version_or_as_a_non_owner_is_refused(env):
    empty = kv.current_description_version(env.db, T)
    kv.save_description(env.db, T, "Now filled", "edit", None)
    with pytest.raises(docs.EmptyDescriptionError):
        docs.restore_version(env.db, T, empty["id"], user_id=None, is_owner=True)

    filled = kv.save_description(env.db, T, "Newer", "edit", None)
    kv.save_description(env.db, T, "Newest", "edit", None)
    with pytest.raises(docs.OwnerRequiredError):
        docs.restore_version(env.db, T, filled["id"], user_id=None, is_owner=False)


def test_restoring_facts_rewrites_a_document_that_was_never_sorted(env):
    doc = add_doc(env.db, status="indexed", full_text="old")
    docs.update_facts(env.db, T, doc["id"], "Price 49.", None)
    old = kv.list_versions(env.db, T, "facts", doc["id"])[0]
    docs.update_facts(env.db, T, doc["id"], "Price 59.", None)

    result = docs.restore_version(env.db, T, old["id"], user_id=None, is_owner=False)
    assert result == {"kind": "facts", "document_id": doc["id"], "facts": "Price 49.", "campaign_tag_id": None}
    saved = next(d for d in env.db.rows("knowledge_documents") if d["id"] == doc["id"])
    assert saved["full_text"] == "Price 49."


def test_restoring_an_unknown_version_is_not_found(env):
    with pytest.raises(docs.NotFoundError):
        docs.restore_version(env.db, T, "missing", user_id=None, is_owner=True)
