"""Broadcasts reach leads with no phone by their WhatsApp ID (BSUID). The ID rides in the `phone` slot of the
Reach pipeline; leads with a phone behave exactly as before."""
import asyncio
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import broadcast_executor as ex
from app.services import reach_audience as ra
from tests.fake_supabase import FakeSupabase

T1 = "tenant-1"
ID = "IN.13491208655302741918"
ID2 = "IN.99999999999999999999"
PHONE = "+919000000001"


def _lead(db, lid, phone=None, wa=None, **extra):
    db.rows("leads").append({"id": lid, "tenant_id": T1, "phone": phone, "wa_user_id": wa, "name": lid,
                             "deleted_at": None, **extra})


class KeyTests(unittest.TestCase):
    def test_phone_key_and_spellings_keep_an_id(self):
        self.assertEqual(ra.phone_key(ID), ID)
        self.assertEqual(ra.phone_key(f" {ID} "), ID)
        self.assertEqual(ra._spellings([ID]), [ID])
        self.assertEqual(ra._spellings(["919000000001"]), ["+919000000001", "919000000001"])
        self.assertEqual(ra.phone_key("+91 90000 00001"), "919000000001")
        self.assertIsNone(ra.phone_key("hello"))


class GroupTests(unittest.TestCase):
    def test_group_includes_phoneless_lead_by_id_and_drops_lead_with_neither(self):
        from app.routes import leads as leads_routes  # noqa: F401
        db = FakeSupabase()
        gid = str(uuid.uuid4())
        db.rows("customer_groups").append({"id": gid, "tenant_id": T1, "name": "G", "kind": "picked"})
        for lid, phone, wa in (("ann", PHONE, None), ("bob", None, ID), ("cat", None, None)):
            db.rows("leads").append({"id": lid, "tenant_id": T1, "name": lid, "phone": phone, "wa_user_id": wa,
                                     "source": "whatsapp", "opt_in_source": "website",
                                     "created_at": "2026-01-01T00:00:00+00:00", "deleted_at": None,
                                     "opted_out": None, "whatsapp_undeliverable": None})
            db.rows("customer_group_members").append({"group_id": gid, "lead_id": lid, "tenant_id": T1})
        ctx = {"tenant_id": T1, "role": "owner", "user_id": "u1", "permissions": []}
        res = ra.resolve_group(db, ctx, gid)
        self.assertEqual(sorted(p["phone"] for p in res["people"]), sorted([PHONE, ID]))
        self.assertEqual(res["no_whatsapp"], 1)


class SkipTests(unittest.TestCase):
    def test_blocked_and_opted_out_phoneless_leads_are_skipped_by_id(self):
        db = FakeSupabase()
        _lead(db, "b", wa=ID, blocked_at="2026-11-01")
        _lead(db, "o", wa=ID2, opted_out=True)
        _lead(db, "p", phone=PHONE)
        skips = ra.send_time_skips(db, T1, [ID, ID2, PHONE])
        self.assertEqual(skips, {ID: ra.SKIP_BLOCKED, ID2: ra.SKIP_STOP_ALL})

    def test_weekly_count_reads_an_id_stored_in_recipient_phone(self):
        from datetime import datetime, timezone
        db = FakeSupabase()
        _lead(db, "w", wa=ID)
        for i in range(2):
            db.rows("broadcast_recipients").append({"id": str(i), "tenant_id": T1, "broadcast_id": f"b{i}",
                                                    "phone": ID, "send_status": "sent",
                                                    "created_at": datetime.now(timezone.utc).isoformat()})
        self.assertEqual(ra.weekly_counts(db, T1, [ID]), {ID: 2})
        self.assertEqual(ra.send_time_skips(db, T1, [ID]), {ID: ra.SKIP_WEEKLY})


class _Picker:
    def __init__(self, tenant_id, **_kw): pass
    def next(self): return {"id": "n1", "meta_phone_number_id": "pn1"}
    async def record_sent(self, sender): pass
    def numbers_used_label(self): return "+910000000000"


class ExecutorTests(unittest.TestCase):
    def test_normalizer_keeps_an_id(self):
        self.assertEqual(ex._normalize_phone(ID), ID)
        self.assertEqual(ex._normalize_phone(f" {ID} "), ID)
        self.assertEqual(ex._normalize_phone("9000000001"), "+919000000001")

    def test_send_loop_sends_to_the_id_and_records_it_with_the_lead(self):
        db = FakeSupabase()
        _lead(db, "idlead", wa=ID)
        _lead(db, "phlead", phone=PHONE)
        db.rows("message_templates").append({"tenant_id": T1, "name": "diwali", "status": "APPROVED",
                                             "language": "en", "body_text": "hi", "variations": []})
        db.rows("scheduled_broadcasts").append({
            "id": "sb1", "tenant_id": T1, "status": "pending", "template_name": "diwali",
            "leads_json": [{"phone": ID, "name": "I"}, {"phone": PHONE, "name": "P"}], "tag_id": None,
            "variable_mapping": [], "opt_in_source": "website"})
        send = AsyncMock(return_value={"messages": [{"id": "w"}]})
        with patch.object(ex, "get_supabase", return_value=db), patch.object(ex, "SenderPicker", _Picker), \
                patch.object(ex, "send_template_message", new=send), patch.object(ex, "meter"), \
                patch.object(ex, "new_lead_score_and_segment", return_value=(10, "C")):
            result = asyncio.run(ex.execute_broadcast(dict(db.rows("scheduled_broadcasts")[-1])))
        self.assertEqual(result["sent"], 2)
        self.assertEqual(sorted(c.kwargs["to_number"] for c in send.call_args_list), sorted([ID, PHONE]))
        rows = {r["phone"]: r for r in db.rows("broadcast_recipients") if r["broadcast_id"] == "sb1"}
        self.assertEqual(rows[ID]["lead_id"], "idlead")
        self.assertEqual(rows[PHONE]["lead_id"], "phlead")
        self.assertEqual(rows[ID]["send_status"], "sent")


if __name__ == "__main__":
    unittest.main()
