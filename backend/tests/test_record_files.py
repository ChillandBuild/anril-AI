"""Each customer's own file (services/record_files.py) and the header built from it (services/template_header.py)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.services import record_files, template_header
from app.services.record_files import NoFile
from tests.fake_supabase import FakeStorage, FakeSupabase

T, OTHER = "t-1", "t-2"
PDF = b"%PDF-1.4\n1 0 obj\n" + b"x" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 200


@pytest.fixture
def db():
    d = FakeSupabase()
    d.storage = FakeStorage()
    d.add("leads", id="lead-k", tenant_id=T, name="Kavitha")
    d.add("leads", id="lead-r", tenant_id=T, name="Ravi")
    d.add("leads", id="lead-x", tenant_id=OTHER, name="Other shop's customer")
    d.add("deals", id="deal-1047", tenant_id=T, lead_id="lead-k")
    d.add("deals", id="deal-0991", tenant_id=T, lead_id="lead-k")
    d.add("deals", id="deal-ravi", tenant_id=T, lead_id="lead-r")
    d.add("bookings", id="book-1", tenant_id=T, lead_id="lead-k")
    return d


def _attach(db, **kw):
    kw.setdefault("lead_id", "lead-k")
    return record_files.attach(db, T, kw.pop("content", PDF), filename=kw.pop("filename", "invoice.pdf"), **kw)


# ── attach ──────────────────────────────────────────────

def test_attach_stores_privately_under_the_tenant_with_a_clean_name(db):
    f = _attach(db, deal_id="deal-1047", filename="../../etc/Kavitha invoice")
    row = db.rows("record_files")[0]
    assert row["storage_path"].startswith(f"{T}/") and row["storage_path"].endswith(".pdf")
    assert (record_files.BUCKET, row["storage_path"]) in db.storage.files
    assert f["filename"] == "Kavitha invoice.pdf" and f["kind"] == "document" and f["mime_type"] == "application/pdf"
    assert "storage_path" not in f and "sha256" not in f  # never sent to the browser
    assert len(row["sha256"]) == 64


def test_the_type_comes_from_the_bytes_not_the_name(db):
    with pytest.raises(record_files.FileError):
        _attach(db, content=b"MZ\x90\x00 not a pdf", filename="bill.pdf")
    assert db.rows("record_files") == [] and db.storage.files == {}


@pytest.mark.parametrize("kw", [
    {"lead_id": "lead-x"},                                  # another business's customer
    {"deal_id": "deal-ravi"},                               # Ravi's order on Kavitha's file
    {"booking_id": "book-nope"},
])
def test_attach_refuses_records_that_are_not_this_customers(db, kw):
    with pytest.raises(record_files.FileError):
        _attach(db, **kw)
    assert db.storage.files == {}


def test_list_and_delete_stay_inside_the_tenant(db):
    f = _attach(db, deal_id="deal-1047")
    assert [x["id"] for x in record_files.list_for(db, T, deal_id="deal-1047")] == [f["id"]]
    assert record_files.list_for(db, OTHER, lead_id="lead-k") == []
    with pytest.raises(record_files.FileError):
        record_files.delete(db, OTHER, f["id"])
    record_files.delete(db, T, f["id"])
    assert db.storage.files == {} and record_files.list_for(db, T, lead_id="lead-k") == []
    with pytest.raises(record_files.FileError):
        record_files.signed_link(db, T, f["id"])


# ── pick: which file goes with which message ────────────

def test_pick_never_sends_another_orders_file(db):
    _attach(db, deal_id="deal-0991", filename="last month.pdf")
    assert record_files.pick(db, T, lead_id="lead-k", template_name="anril_order_bill", deal_id="deal-1047") is None
    loose = _attach(db, filename="price list.pdf", template_name="anril_order_bill")
    got = record_files.pick(db, T, lead_id="lead-k", template_name="anril_order_bill", deal_id="deal-1047")
    assert got["id"] == loose["id"]


def test_pick_prefers_the_file_marked_for_this_message_then_this_order_then_newest(db):
    _attach(db, filename="old loose.pdf")
    own = _attach(db, deal_id="deal-1047", filename="invoice.pdf")
    assert record_files.pick(db, T, lead_id="lead-k", template_name="x", deal_id="deal-1047")["id"] == own["id"]
    marked = _attach(db, filename="for the bill.pdf", template_name="anril_order_bill")
    _attach(db, deal_id="deal-1047", filename="newer any message.pdf")
    assert record_files.pick(db, T, lead_id="lead-k", template_name="anril_order_bill",
                             deal_id="deal-1047")["id"] == marked["id"]
    _attach(db, filename="for another message.pdf", template_name="anril_booking_ticket")
    assert record_files.pick(db, T, lead_id="lead-k", template_name="x", deal_id="deal-1047")["filename"] == \
        "newer any message.pdf"


def test_pick_with_no_customer_is_none(db):
    _attach(db)
    assert record_files.pick(db, T, lead_id=None, template_name="x") is None


# ── Meta upload: reuse and retries ──────────────────────

@pytest.mark.asyncio
async def test_media_id_is_reused_per_number_for_29_days(db):
    _attach(db)
    row = db.rows("record_files")[0]
    up = AsyncMock(side_effect=["mid-A", "mid-B"])
    with patch("app.services.meta_cloud.upload_media_to_meta", up):
        assert await record_files.media_id_for(db, T, row, "pid-1") == "mid-A"
        assert await record_files.media_id_for(db, T, row, "pid-1") == "mid-A"
        assert await record_files.media_id_for(db, T, row, "pid-2") == "mid-B"  # another number: its own upload
    assert up.await_count == 2
    assert up.await_args_list[0].kwargs == {"phone_number_id": "pid-1", "tenant_id": T}
    old = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db.rows("record_file_media")[0]["expires_at"] = old
    with patch("app.services.meta_cloud.upload_media_to_meta", AsyncMock(return_value="mid-C")):
        assert await record_files.media_id_for(db, T, row, "pid-1") == "mid-C"


@pytest.mark.asyncio
async def test_busy_meta_is_retried_and_a_refusal_is_not(db):
    _attach(db)
    row = db.rows("record_files")[0]
    sleep = AsyncMock()
    busy = AsyncMock(side_effect=[HTTPException(503, "down"), HTTPException(429, "slow"), "mid-ok"])
    with patch("app.services.meta_cloud.upload_media_to_meta", busy):
        assert await record_files.media_id_for(db, T, row, "pid-1", sleep=sleep) == "mid-ok"
    assert [c.args[0] for c in sleep.await_args_list] == [1, 5]
    refused = AsyncMock(side_effect=HTTPException(400, "bad file"))
    db.rows("record_file_media").clear()
    with patch("app.services.meta_cloud.upload_media_to_meta", refused), pytest.raises(HTTPException):
        await record_files.media_id_for(db, T, row, "pid-1", sleep=sleep)
    assert refused.await_count == 1
    always = AsyncMock(side_effect=HTTPException(500, "down"))
    with patch("app.services.meta_cloud.upload_media_to_meta", always), pytest.raises(HTTPException):
        await record_files.media_id_for(db, T, row, "pid-1", sleep=AsyncMock())
    assert always.await_count == 4  # first try + 3 retries


# ── the year-old sweep ──────────────────────────────────

def test_sweep_deletes_only_files_past_their_year(db):
    old, new = _attach(db, filename="old.pdf"), _attach(db, filename="new.pdf")
    now = datetime.now(timezone.utc)
    for r in db.rows("record_files"):
        r["delete_after"] = (now - timedelta(days=1) if r["id"] == old["id"] else now + timedelta(days=300)).isoformat()
    db.add("record_file_media", file_id=old["id"], phone_number_id="pid-1", media_id="m", expires_at=now.isoformat())
    assert record_files.sweep_all_expired(db, now) == 1
    left = record_files.list_for(db, T, lead_id="lead-k")
    assert [f["id"] for f in left] == [new["id"]]
    assert len(db.storage.files) == 1 and db.rows("record_file_media") == []


# ── template_header.components ──────────────────────────

def _tpl(**kw):
    return {"name": "anril_order_bill", "header_media_type": "DOCUMENT",
            "header_media_url": "https://x/template-media/sample-priya.pdf", **kw}


@pytest.mark.asyncio
async def test_record_header_sends_this_customers_file_never_the_sample(db):
    _attach(db, deal_id="deal-1047", filename="Kavitha invoice.pdf")
    with patch("app.services.meta_cloud.upload_media_to_meta", AsyncMock(return_value="mid-K")):
        comps = await template_header.components(db, T, _tpl(header_source="record"), lead_id="lead-k",
                                                 deal_id="deal-1047", phone_number_id="pid-1")
    assert comps == [{"type": "header", "parameters": [
        {"type": "document", "document": {"id": "mid-K", "filename": "Kavitha invoice.pdf"}}]}]
    with pytest.raises(NoFile):
        await template_header.components(db, T, _tpl(header_source="record"), lead_id="lead-r",
                                         phone_number_id="pid-1")


@pytest.mark.asyncio
async def test_record_header_uses_the_tenants_number_when_the_sender_names_none(db):
    _attach(db, content=PNG, filename="ticket.png")
    up = AsyncMock(return_value="mid")
    with patch("app.services.meta_cloud.upload_media_to_meta", up), \
         patch("app.config_dynamic.get_setting", return_value="pid-default"):
        comps = await template_header.components(db, T, _tpl(header_media_type="IMAGE", header_source="record"),
                                                 lead_id="lead-k")
    assert up.await_args.kwargs["phone_number_id"] == "pid-default"
    assert comps[0]["parameters"][0] == {"type": "image", "image": {"id": "mid"}}  # filename only on a PDF


@pytest.mark.asyncio
async def test_fixed_and_text_headers_and_test_sends(db):
    assert await template_header.components(db, T, _tpl()) == [{"type": "header", "parameters": [
        {"type": "document", "document": {"link": "https://x/template-media/sample-priya.pdf"}}]}]
    sample = await template_header.components(db, T, _tpl(header_source="record"), test=True)
    assert sample[0]["parameters"][0]["document"]["link"].endswith("sample-priya.pdf")
    text = {"name": "t", "header_text": "Hi {{1}}"}
    assert await template_header.components(db, T, text, lead_name="Kavitha") == [
        {"type": "header", "parameters": [{"type": "text", "text": "Kavitha"}]}]
    assert await template_header.components(db, T, {"name": "t", "header_text": "Your order"}) == []
    with pytest.raises(NoFile):
        await template_header.components(db, T, _tpl(header_media_url=None))
    with pytest.raises(ValueError):
        await template_header.components(db, T, _tpl(header_source="anril"))


# ── the old header paths never ship the sample ──────────

def test_old_paths_refuse_a_per_customer_template():
    from app.services.auto_messages import media_header
    from app.services.template_params import header_components
    tpl = _tpl(header_source="record")
    assert media_header(tpl) is None
    with pytest.raises(NoFile):
        header_components(tpl, "Kavitha")
    assert header_components(_tpl(), "Kavitha")[0]["parameters"][0]["document"]["link"].endswith("priya.pdf")


def test_private_send_leaves_out_per_customer_templates():
    from app.services import private_send
    d = FakeSupabase()
    d.add("message_templates", id="a", tenant_id=T, status="APPROVED", header_source="fixed")
    d.add("message_templates", id="b", tenant_id=T, status="APPROVED", header_source="record")
    d.add("message_templates", id="c", tenant_id=T, status="APPROVED")
    assert set(private_send._approved_templates(d, T, ["a", "b", "c"])) == {"a", "c"}


# ── every column list that loads the sample link also loads header_source ──

def test_every_template_column_list_with_the_sample_link_has_header_source():
    """A select that reads header_media_url but not header_source makes a per-customer template look like an
    ordinary one, and the sample (another customer's invoice) goes out. Security review, 18 Dec 2026."""
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    missing = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                cols = node.value
                if "header_media_url" in cols and "header_media_type" in cols and "header_source" not in cols:
                    missing.append(f"{path.relative_to(root)}:{node.lineno}")
    assert missing == []


def test_a_customer_file_never_rides_along_with_a_message_about_one_order(db):
    _attach(db, filename="old loose invoice.pdf")
    assert record_files.pick(db, T, lead_id="lead-k", template_name="anril_order_bill", deal_id="deal-1047") is None
    assert record_files.pick(db, T, lead_id="lead-k", template_name="anril_offer")["filename"] == "old loose invoice.pdf"


def test_a_failed_storage_delete_is_tried_again_by_the_sweep(db):
    f = _attach(db)
    db.storage.fail_remove = True
    with pytest.raises(record_files.FileError):
        record_files.delete(db, T, f["id"])
    assert len(record_files.list_for(db, T, lead_id="lead-k")) == 1  # still listed, so still swept later


def test_lead_form_and_auto_message_pickers_leave_out_per_customer_templates():
    from app.services import meta_lead_forms
    d = FakeSupabase()
    common = dict(tenant_id=T, status="APPROVED", meta_waba_id="w", header_media_type="DOCUMENT",
                  header_media_url="https://x/template-media/s.pdf", body_text="Hi")
    d.add("message_templates", id="fixed", name="a", header_source="fixed", **common)
    d.add("message_templates", id="rec", name="b", header_source="record", **common)
    with patch("app.services.meta_lead_forms.get_setting", return_value="w"):
        assert [t["id"] for t in meta_lead_forms.sendable_templates(d, T)] == ["fixed"]
