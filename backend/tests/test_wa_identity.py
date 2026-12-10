"""WhatsApp users who hide their number behind a username: Meta's WhatsApp ID (BSUID) is matched before the
phone, a phoneless lead is joined into an older lead once its phone turns up, and only WhatsApp's own
"Share my number" reply can set a lead's phone."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_supabase import FakeSupabase
from app.services import wa_identity
from app.services.wa_identity import WaSender

T = "tenant-1"
OTHER_T = "tenant-2"
LAKSHMI_ID = "IN.13491208655302741918"


def _db():
    db = FakeSupabase()
    db.joins = []

    def join(p):
        db.joins.append((p["p_from"], p["p_into"]))
        frm = next(r for r in db.rows("leads") if r["id"] == p["p_from"])
        into = next(r for r in db.rows("leads") if r["id"] == p["p_into"])
        into["wa_user_id"], frm["wa_user_id"] = frm["wa_user_id"], None
        into["wa_username"] = into.get("wa_username") or frm.get("wa_username")
        frm["deleted_at"] = "2026-12-10T00:00:00+00:00"
        return {"left_behind": db.left_behind}

    db.left_behind = []
    db.rpc_handlers["join_wa_lead"] = join
    return db


class _Live(dict):
    """A lead as stored now: reads go to the fake table's row, so writes made by the code show up."""
    def __init__(self, db, lead_id):
        super().__init__(id=lead_id)
        self._db = db

    def __getitem__(self, key):
        return next(r for r in self._db.rows("leads") if r["id"] == dict.__getitem__(self, "id"))[key]


def _lead(db, **row):
    base = {"tenant_id": T, "phone": None, "wa_user_id": None, "wa_username": None, "name": None,
            "deleted_at": None}
    base.update(row)
    return _Live(db, db.add("leads", **base)["id"])


# ---- is_bsuid ----

@pytest.mark.parametrize("value", ["IN.13491208655302741918", "US.ENT.11815799212886844830", "IN.a1"])
def test_is_bsuid_accepts_meta_ids(value):
    assert wa_identity.is_bsuid(value)


@pytest.mark.parametrize("value", ["+919876543210", "919876543210", "in.1", "IN.", "IN.1;drop", "", None,
                                   "IN." + "1" * 129])
def test_is_bsuid_rejects_everything_else(value):
    assert not wa_identity.is_bsuid(value)


# ---- sender_from ----

def test_sender_from_reads_phone_id_username_and_name():
    value = {"contacts": [{"profile": {"name": "Lakshmi", "username": "lakshmi_23"},
                           "wa_id": "919876543210", "user_id": LAKSHMI_ID}]}
    msg = {"from": "919876543210", "from_user_id": LAKSHMI_ID}
    assert wa_identity.sender_from(value, msg) == WaSender("+919876543210", LAKSHMI_ID, "lakshmi_23", "Lakshmi")


def test_sender_from_with_no_phone():
    value = {"contacts": [{"profile": {"name": "Lakshmi", "username": "lakshmi_23"}, "user_id": LAKSHMI_ID}]}
    msg = {"from_user_id": LAKSHMI_ID}
    assert wa_identity.sender_from(value, msg) == WaSender("", LAKSHMI_ID, "lakshmi_23", "Lakshmi")


def test_sender_from_takes_the_id_from_contacts_when_the_message_lacks_it():
    value = {"contacts": [{"profile": {"name": "Ravi"}, "wa_id": "919000000001", "user_id": "IN.777"}]}
    assert wa_identity.sender_from(value, {"from": "919000000001"}).user_id == "IN.777"


def test_sender_from_drops_a_malformed_id():
    assert wa_identity.sender_from({}, {"from": "919000000001", "from_user_id": "x'; drop"}).user_id == ""


def test_address_prefers_the_phone():
    assert wa_identity.address({"phone": "+911", "wa_user_id": "IN.1"}) == "+911"
    assert wa_identity.address({"phone": None, "wa_user_id": "IN.1"}) == "IN.1"
    assert wa_identity.address({}) == ""


# ---- resolve_lead ----

def test_resolve_returns_none_for_a_new_person():
    db = _db()
    assert wa_identity.resolve_lead(db, T, WaSender("", LAKSHMI_ID, "lakshmi_23", "Lakshmi"), "id") is None


def test_resolve_finds_by_id_before_phone():
    db = _db()
    by_id = _lead(db, wa_user_id=LAKSHMI_ID, phone="+919876543210")
    _lead(db, phone="+910000000000")
    got = wa_identity.resolve_lead(db, T, WaSender("+919876543210", LAKSHMI_ID, "", ""), "id")
    assert got["id"] == by_id["id"]


def test_resolve_links_the_id_onto_a_phone_lead():
    db = _db()
    lead = _lead(db, phone="+919876543210")
    got = wa_identity.resolve_lead(db, T, WaSender("+919876543210", LAKSHMI_ID, "lakshmi_23", ""), "id")
    assert got["id"] == lead["id"]
    assert lead["wa_user_id"] == LAKSHMI_ID and lead["wa_username"] == "lakshmi_23"


def test_resolve_fills_the_phone_on_an_id_lead():
    db = _db()
    lead = _lead(db, wa_user_id=LAKSHMI_ID)
    wa_identity.resolve_lead(db, T, WaSender("+919876543210", LAKSHMI_ID, "", ""), "id")
    assert lead["phone"] == "+919876543210"


def test_resolve_joins_a_phoneless_lead_into_the_phone_lead():
    db = _db()
    old = _lead(db, phone="+919876543210", name="Lakshmi")
    new = _lead(db, wa_user_id=LAKSHMI_ID, wa_username="lakshmi_23")
    got = wa_identity.resolve_lead(db, T, WaSender("+919876543210", LAKSHMI_ID, "lakshmi_23", ""), "id")
    assert db.joins == [(new["id"], old["id"])]
    assert got["id"] == old["id"] and old["wa_user_id"] == LAKSHMI_ID


def test_resolve_never_joins_two_leads_that_both_have_a_phone():
    db = _db()
    _lead(db, phone="+919876543210")
    by_id = _lead(db, wa_user_id=LAKSHMI_ID, phone="+911111111111")
    got = wa_identity.resolve_lead(db, T, WaSender("+919876543210", LAKSHMI_ID, "", ""), "id")
    assert db.joins == [] and got["id"] == by_id["id"]


def test_resolve_stays_inside_the_tenant():
    db = _db()
    _lead(db, tenant_id=OTHER_T, wa_user_id=LAKSHMI_ID, phone="+919876543210")
    assert wa_identity.resolve_lead(db, T, WaSender("+919876543210", LAKSHMI_ID, "", ""), "id") is None


def test_resolve_finds_a_hidden_lead_so_the_webhook_can_revive_it():
    db = _db()
    hidden = _lead(db, wa_user_id=LAKSHMI_ID, deleted_at="2026-12-01T00:00:00+00:00")
    got = wa_identity.resolve_lead(db, T, WaSender("", LAKSHMI_ID, "", ""), "id,deleted_at")
    assert got["id"] == hidden["id"] and got["deleted_at"]


# ---- attach (status updates, contact shares) ----

def test_attach_from_a_status_joins_the_phoneless_lead_into_the_messaged_one():
    db = _db()
    old = _lead(db, phone="+919876543210")
    new = _lead(db, wa_user_id=LAKSHMI_ID)
    assert wa_identity.attach(db, T, old["id"], LAKSHMI_ID) == old["id"]
    assert db.joins == [(new["id"], old["id"])]


def test_attach_with_a_shared_phone_joins_into_the_older_lead():
    db = _db()
    old = _lead(db, phone="+919876543210")
    new = _lead(db, wa_user_id=LAKSHMI_ID)
    assert wa_identity.attach(db, T, new["id"], LAKSHMI_ID, phone="+919876543210") == old["id"]
    assert db.joins == [(new["id"], old["id"])]


def test_attach_fills_a_shared_phone_when_nobody_has_it():
    db = _db()
    new = _lead(db, wa_user_id=LAKSHMI_ID)
    assert wa_identity.attach(db, T, new["id"], LAKSHMI_ID, phone="+919876543210") == new["id"]
    assert new["phone"] == "+919876543210" and db.joins == []


def test_attach_is_a_no_op_when_nothing_changed():
    db = _db()
    lead = _lead(db, phone="+919876543210", wa_user_id=LAKSHMI_ID)
    calls = []
    real_table = db.table
    db.table = lambda name: (calls.append(name), real_table(name))[1]
    wa_identity.attach(db, T, lead["id"], LAKSHMI_ID)
    assert calls == ["leads"]  # the one read, no write


def test_join_with_left_behind_rows_leaves_a_pinned_note_on_the_old_lead():
    db = _db()
    db.left_behind = ["deals", "call_logs"]
    old = _lead(db, phone="+919876543210")
    new = _lead(db, wa_user_id=LAKSHMI_ID)
    wa_identity.join(db, T, new["id"], old["id"])
    notes = db.rows("lead_notes")
    assert len(notes) == 1 and notes[0]["lead_id"] == old["id"] and notes[0]["tenant_id"] == T
    assert "orders" in notes[0]["content"] and "calls" in notes[0]["content"] and notes[0]["is_pinned"]


def test_join_with_nothing_left_behind_writes_no_note():
    db = _db()
    old = _lead(db, phone="+919876543210")
    new = _lead(db, wa_user_id=LAKSHMI_ID)
    wa_identity.join(db, T, new["id"], old["id"])
    assert db.rows("lead_notes") == []


# ---- shared_phone ----

def test_shared_phone_from_the_share_my_number_button():
    msg = {"type": "contacts", "contacts": [{"origin": "contact_request",
                                             "phones": [{"phone": "+91 98765 43210", "wa_id": "919876543210"}]}]}
    assert wa_identity.shared_phone(msg) == "+919876543210"


def test_shared_phone_ignores_a_forwarded_contact_card():
    msg = {"type": "contacts", "contacts": [{"origin": "other", "phones": [{"wa_id": "919000000009"}]}]}
    assert wa_identity.shared_phone(msg) == ""


def test_shared_phone_never_trusts_the_free_text_number():
    msg = {"type": "contacts", "contacts": [{"origin": "contact_request", "phones": [{"phone": "+919000000009"}]}]}
    assert wa_identity.shared_phone(msg) == ""


# ---- apply_id_change ----

def test_id_change_moves_the_lead_to_the_new_id():
    db = _db()
    lead = _lead(db, wa_user_id=LAKSHMI_ID)
    wa_identity.apply_id_change(db, T, {"type": "user_changed_user_id", "user_id": "IN.999",
                                        "previous_user_id": LAKSHMI_ID})
    assert lead["wa_user_id"] == "IN.999"


def test_number_change_sets_the_new_phone():
    db = _db()
    lead = _lead(db, wa_user_id=LAKSHMI_ID, phone="+919876543210")
    wa_identity.apply_id_change(db, T, {"type": "user_changed_number", "user_id": "IN.999",
                                        "previous_user_id": LAKSHMI_ID, "wa_id": "919111111111"})
    assert lead["wa_user_id"] == "IN.999" and lead["phone"] == "+919111111111"


def test_number_change_leaves_the_phone_when_another_lead_has_it():
    db = _db()
    lead = _lead(db, wa_user_id=LAKSHMI_ID, phone="+919876543210")
    _lead(db, phone="+919111111111")
    wa_identity.apply_id_change(db, T, {"type": "user_changed_number", "user_id": "IN.999",
                                        "previous_user_id": LAKSHMI_ID, "wa_id": "919111111111"})
    assert lead["wa_user_id"] == "IN.999" and lead["phone"] == "+919876543210"


def test_id_change_for_an_unknown_id_does_nothing():
    db = _db()
    lead = _lead(db, wa_user_id="IN.5")
    wa_identity.apply_id_change(db, T, {"user_id": "IN.999", "previous_user_id": LAKSHMI_ID})
    assert lead["wa_user_id"] == "IN.5"


# ---- link_from_status (every delivered status; one write, no read) ----

def test_status_links_the_id_onto_a_lead_without_one():
    db = _db()
    lead = _lead(db, phone="+919876543210")
    wa_identity.link_from_status(db, T, lead["id"], LAKSHMI_ID)
    assert lead["wa_user_id"] == LAKSHMI_ID


def test_status_never_overwrites_a_stored_id():
    db = _db()
    lead = _lead(db, phone="+919876543210", wa_user_id="IN.5")
    wa_identity.link_from_status(db, T, lead["id"], LAKSHMI_ID)
    assert lead["wa_user_id"] == "IN.5"


def test_status_ignores_a_malformed_id():
    db = _db()
    lead = _lead(db, phone="+919876543210")
    wa_identity.link_from_status(db, T, lead["id"], "nope")
    assert lead["wa_user_id"] is None


def test_status_whose_id_sits_on_a_phoneless_lead_joins_it():
    db = _db()
    old = _lead(db, phone="+919876543210")
    new = _lead(db, wa_user_id=LAKSHMI_ID)
    real_table = db.table

    def table(name):
        q = real_table(name)
        real_update = q.update

        def update(payload):
            if "wa_user_id" in payload and payload["wa_user_id"] == LAKSHMI_ID and not db.joins:
                raise Exception('duplicate key value violates unique constraint "uq_leads_tenant_wa_user_id"')
            return real_update(payload)
        q.update = update
        return q

    db.table = table
    wa_identity.link_from_status(db, T, old["id"], LAKSHMI_ID)
    assert db.joins == [(new["id"], old["id"])]


def test_a_failed_join_keeps_the_message_on_the_older_lead():
    db = _db()
    old = _lead(db, phone="+919876543210")
    new = _lead(db, wa_user_id=LAKSHMI_ID)

    def boom(_p):
        raise Exception("canceling statement due to statement timeout")
    db.rpc_handlers["join_wa_lead"] = boom
    got = wa_identity.resolve_lead(db, T, WaSender("+919876543210", LAKSHMI_ID, "", ""), "id")
    assert got["id"] == old["id"]
    assert new["wa_user_id"] == LAKSHMI_ID and old["wa_user_id"] is None  # nothing half-moved


def test_a_failed_join_from_a_shared_number_keeps_the_lead():
    db = _db()
    _lead(db, phone="+919876543210")
    new = _lead(db, wa_user_id=LAKSHMI_ID)
    db.rpc_handlers["join_wa_lead"] = lambda _p: (_ for _ in ()).throw(Exception("timeout"))
    assert wa_identity.attach(db, T, new["id"], LAKSHMI_ID, phone="+919876543210") == new["id"]
