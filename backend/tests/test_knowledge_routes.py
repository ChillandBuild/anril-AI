"""Route-level checks for the Knowledge Base: auth context wiring, status codes and
string error details. The service logic is covered by test_knowledge_docs."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies.tenant import get_tenant_and_role, get_tenant_id
from app.routes import knowledge
from app.services import knowledge_docs
from app.services import llm_json
from knowledge_test_helpers import T, add_doc, env  # noqa: F401  (env is a fixture)


def _client(env, monkeypatch, role="owner", permissions=None):
    monkeypatch.setattr(knowledge, "get_supabase", lambda: env.db)
    monkeypatch.setattr(knowledge_docs, "get_supabase", lambda: env.db)   # index_facts (background task) lives here now
    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api/v1/knowledge")
    ctx = {"tenant_id": T, "role": role, "user_id": "u1", "permissions": permissions or []}
    app.dependency_overrides[get_tenant_and_role] = lambda: ctx
    app.dependency_overrides[get_tenant_id] = lambda: T
    return TestClient(app)


def test_every_knowledge_path_is_registered():
    paths = {(tuple(sorted(r.methods)), r.path) for r in knowledge.router.routes}
    for method, path in [
        ("PUT", "/documents/{doc_id}/facts"),
        ("DELETE", "/documents/{doc_id}"),
        ("GET", "/versions"),
        ("POST", "/versions/{version_id}/restore"),
    ]:
        assert ((method,), path) in paths, f"{method} {path} missing"


@pytest.mark.parametrize(
    "error, status",
    [(knowledge_docs.EmptyDescriptionError(), 422), (knowledge_docs.OwnerRequiredError(), 403),
     (knowledge_docs.NotFoundError(), 404), (llm_json.SortError(), 400)],
)
def test_errors_map_to_status_with_a_plain_string_detail(error, status):
    http = knowledge._http(error)
    assert http.status_code == status
    assert isinstance(http.detail, str) and http.detail


def test_list_reports_search_status_without_an_n_plus_one(env, monkeypatch):
    """indexed + chunks -> searchable; indexed + no chunks + a key -> not_indexed;
    indexed + no chunks + no key -> no_jina_key; not indexed -> not searchable, no issue."""
    client = _client(env, monkeypatch)
    monkeypatch.setattr(knowledge, "get_setting", lambda key, tenant_id=None: "a-jina-key")
    chunked = add_doc(env.db, name="chunked.docx", status="indexed")
    env.db.add("knowledge_chunks", tenant_id=T, document_id=chunked["id"], content="c")
    add_doc(env.db, name="stuck.docx", status="indexed")
    add_doc(env.db, name="processing.docx", status="processing")

    data = client.get("/api/v1/knowledge/documents").json()["data"]
    by_name = {d["name"]: (d["searchable"], d["search_issue"]) for d in data}
    assert by_name == {
        "chunked.docx": (True, None),
        "stuck.docx": (False, "not_indexed"),
        "processing.docx": (False, None),
    }


def test_list_flags_no_jina_key_when_the_tenant_has_none_configured(env, monkeypatch):
    client = _client(env, monkeypatch)
    monkeypatch.setattr(knowledge, "get_setting", lambda key, tenant_id=None: None)
    add_doc(env.db, name="stuck.docx", status="indexed")

    data = client.get("/api/v1/knowledge/documents").json()["data"]
    assert data[0]["search_issue"] == "no_jina_key"


def test_upload_rejects_a_replace_target_that_is_not_a_uuid(env, monkeypatch):
    client = _client(env, monkeypatch)
    res = client.post(
        "/api/v1/knowledge/upload-document",
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"replaces_document_id": "not-a-uuid"},
    )
    assert res.status_code == 400
    assert res.json()["detail"] == "The file you chose to replace wasn't found."
    assert env.db.rows("knowledge_documents") == []


def test_description_history_includes_the_current_text(env, monkeypatch):
    env.set_description("We are AstroTamil.")
    client = _client(env, monkeypatch)
    data = client.get("/api/v1/knowledge/versions", params={"kind": "description"}).json()["data"]
    assert [(v["reason"], v["content"]) for v in data] == [("baseline", "We are AstroTamil.")]


def test_facts_history_needs_a_document(env, monkeypatch):
    client = _client(env, monkeypatch)
    assert client.get("/api/v1/knowledge/versions", params={"kind": "facts"}).status_code == 400


def test_delete_without_a_body_still_works(env, monkeypatch):
    doc = add_doc(env.db, status="indexed", id="00000000-0000-0000-0000-0000000000aa")
    monkeypatch.setattr(knowledge, "_queue_rubric", lambda tenant_id, result: False)
    client = _client(env, monkeypatch)
    res = client.delete(f"/api/v1/knowledge/documents/{doc['id']}")
    assert res.status_code == 200, res.text
    assert env.db.rows("knowledge_documents") == []


READINESS_DESCRIPTION = "ABOUT US\nA dental clinic.\n\nHOW CUSTOMERS BUY\nBook a checkup."
HANDOVER_SECTION = "\n\nWHAT AIRA SAYS WHEN IT BRINGS IN YOUR TEAM\n"


def _readiness_items(env, monkeypatch, settings: dict) -> dict:
    from app.services import business_profile

    client = _client(env, monkeypatch, role="manager", permissions=["knowledge.view"])
    reader = lambda key, fallback=None, tenant_id=None: settings.get(key, fallback)  # noqa: E731
    monkeypatch.setattr(knowledge, "get_setting", reader)
    monkeypatch.setattr(business_profile, "get_setting", reader)
    add_doc(env.db, name="prices.docx", status="indexed", full_text="Cleaning Rs 800")
    add_doc(env.db, name="waiting.docx", status="review_pending", full_text="Q: Refund?\nA: No refunds.")
    return {i["key"]: i["ok"] for i in client.get("/api/v1/knowledge/readiness").json()["data"]}


def test_readiness_reads_description_handover_section_and_live_facts_for_a_manager(env, monkeypatch):
    settings = {"business_description": READINESS_DESCRIPTION + HANDOVER_SECTION + "Our team will reply here."}
    assert _readiness_items(env, monkeypatch, settings) == {
        "about": True, "how_to_buy": True, "prices": True, "handover": True,
        "who": False, "job": False, "never": False, "hours_contact": False, "questions": False, "voice": False,
    }


def test_readiness_falls_back_to_the_legacy_setting_when_the_description_has_no_eighth_heading(env, monkeypatch):
    settings = {"business_description": READINESS_DESCRIPTION, "handover_line": "Call 90000 12345."}
    assert _readiness_items(env, monkeypatch, settings)["handover"] is True


def test_readiness_an_emptied_eighth_section_is_not_ready_even_with_a_legacy_setting(env, monkeypatch):
    settings = {"business_description": READINESS_DESCRIPTION + HANDOVER_SECTION, "handover_line": "Call 90000 12345."}
    assert _readiness_items(env, monkeypatch, settings)["handover"] is False


# ---------- cross-tenant, version kind, upload size ----------

OTHER = "tenant-2"


def test_relabel_and_delete_of_another_tenants_file_are_404_and_change_nothing(env, monkeypatch):
    client = _client(env, monkeypatch)                      # signed in as tenant-1
    theirs = env.db.add("knowledge_documents", tenant_id=OTHER, name="theirs.pdf", business_line_id=None)
    env.db.add("knowledge_chunks", tenant_id=OTHER, document_id=theirs["id"], content="c", business_line_id=None)
    before_docs = [dict(r) for r in env.db.rows("knowledge_documents")]
    before_chunks = [dict(r) for r in env.db.rows("knowledge_chunks")]
    line = env.db.add("business_lines", tenant_id=T, id="11111111-1111-1111-1111-111111111111", name="Silks", active=True)

    relabel = client.patch(f"/api/v1/knowledge/documents/{theirs['id']}/business-line", json={"business_line_id": line["id"]})
    gone = client.delete(f"/api/v1/knowledge/documents/{theirs['id']}")

    assert relabel.status_code == 404 and gone.status_code == 404
    assert env.db.rows("knowledge_documents") == before_docs
    assert env.db.rows("knowledge_chunks") == before_chunks


def test_a_situation_version_id_sent_to_the_knowledge_restore_is_404(env, monkeypatch):
    client = _client(env, monkeypatch)
    doc = add_doc(env.db, full_text="Original facts.")
    v = env.db.add("knowledge_versions", tenant_id=T, kind="situation", teach_item_id="card-1", reason="edit",
                   document_id=doc["id"], content="WHEN: a b c\nDO: x")
    res = client.post(f"/api/v1/knowledge/versions/{v['id']}/restore")
    assert res.status_code == 404
    assert env.db.rows("knowledge_documents")[0]["full_text"] == "Original facts."      # nothing was overwritten


def test_an_oversize_upload_is_refused_from_its_declared_size_without_reading_it(env, monkeypatch):
    client = _client(env, monkeypatch)
    monkeypatch.setattr(knowledge, "MAX_UPLOAD_BYTES", 10)

    async def no_read(self, size=-1):
        raise AssertionError("the file was read before the size check")

    from starlette.datastructures import UploadFile as StarletteUploadFile   # the class the request really builds
    monkeypatch.setattr(StarletteUploadFile, "read", no_read)
    res = client.post("/api/v1/knowledge/upload-document", files={"file": ("big.txt", b"x" * 50)})
    assert res.status_code == 413 and "25 MB" in res.json()["detail"]


def test_llm_json_messages_no_longer_talk_about_sorting_files():
    for text in (llm_json.NO_MODEL_MESSAGE, llm_json.SortError.message, llm_json.UnreadableResultError.message):
        assert "sort" not in text.lower()
