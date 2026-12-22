"""A broadcast that never reached a lead keeps no hot/warm/cold score for them, and the last broadcast that
did reach them goes on being scored (services/broadcast_scores.py). The lead's own segment never changes."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import upload, webhook
from app.services import broadcast_executor as ex
from app.services import broadcast_scores, scoring_engine
from tests.fake_supabase import FakeSupabase

T1, T2 = "tenant-1", "tenant-2"
B1_SENT, B2_SENT, B3_SENT = (f"2026-12-{d}T08:00:00+00:00" for d in ("01", "14", "20"))


def _broadcast(db, bid, sent_at, *, lead="ravi", tenant=T1, segment="C", finalized_at=None, status="sent"):
    db.rows("broadcast_recipients").append({
        "id": f"r-{bid}-{lead}", "tenant_id": tenant, "broadcast_id": bid, "lead_id": lead,
        "send_status": "sent", "meta_message_id": f"wamid.{bid}.{lead}"})
    db.rows("messages").append({
        "id": f"m-{bid}-{lead}", "tenant_id": tenant, "lead_id": lead, "direction": "outbound",
        "meta_message_id": f"wamid.{bid}.{lead}", "delivery_status": status})
    db.rows("broadcast_lead_scores").append({
        "id": f"s-{bid}-{lead}", "tenant_id": tenant, "broadcast_id": bid, "lead_id": lead, "segment": segment,
        "segment_drop_count": 0, "arc_message_count": 0, "broadcast_sent_at": sent_at, "finalized_at": finalized_at})


def _db():
    """Ravi is hot from broadcast b1 (delivered). b2 went out later and closed b1's score."""
    db = FakeSupabase()
    db.rows("leads").append({"id": "ravi", "tenant_id": T1, "segment": "A", "score": 9})
    _broadcast(db, "b1", B1_SENT, segment="A", finalized_at=B2_SENT, status="read")
    _broadcast(db, "b2", B2_SENT)
    return db


def _scores(db):
    return {r["broadcast_id"]: r for r in db.rows("broadcast_lead_scores")}


def _failed(bid="b2", lead="ravi", code=131042):
    return [{"id": f"wamid.{bid}.{lead}", "status": "failed", "errors": [{"code": code, "title": "No payment method"}]}]


class FailedReceiptTests(unittest.TestCase):
    def test_failed_receipt_removes_the_score_and_reopens_the_earlier_broadcast(self):
        db = _db()
        webhook._apply_status_updates(db, T1, _failed())
        scores = _scores(db)
        self.assertEqual(list(scores), ["b1"])
        self.assertIsNone(scores["b1"]["finalized_at"])
        self.assertEqual(scores["b1"]["segment"], "A")

    def test_the_leads_own_segment_is_untouched(self):
        db = _db()
        webhook._apply_status_updates(db, T1, _failed())
        self.assertEqual(db.rows("leads"), [{"id": "ravi", "tenant_id": T1, "segment": "A", "score": 9}])

    def test_the_next_chat_is_credited_to_the_delivered_broadcast(self):
        db = _db()
        webhook._apply_status_updates(db, T1, _failed())
        with patch.object(scoring_engine, "_classify_segment", AsyncMock(return_value=("A", "asked the price"))):
            asyncio.run(scoring_engine._update_open_broadcast_score(
                db, "ravi", T1, "2026-12-18T09:00:00+00:00", "how much is it?"))
        self.assertEqual(_scores(db)["b1"]["last_inbound_at"], "2026-12-18T09:00:00+00:00")

    def test_delivered_and_read_receipts_keep_the_score(self):
        for status in ("delivered", "read"):
            db = _db()
            webhook._apply_status_updates(db, T1, [{"id": "wamid.b2.ravi", "status": status}])
            self.assertEqual(sorted(_scores(db)), ["b1", "b2"])
            self.assertEqual(_scores(db)["b1"]["finalized_at"], B2_SENT)

    def test_a_late_failure_does_not_reopen_a_score_closed_by_a_newer_broadcast(self):
        db = _db()
        _scores(db)["b2"]["finalized_at"] = B3_SENT
        _broadcast(db, "b3", B3_SENT, status="delivered")
        webhook._apply_status_updates(db, T1, _failed("b2"))
        scores = _scores(db)
        self.assertEqual(sorted(scores), ["b1", "b3"])
        self.assertEqual(scores["b1"]["finalized_at"], B2_SENT)
        self.assertIsNone(scores["b3"]["finalized_at"])

    def test_other_leads_and_other_tenants_keep_their_scores(self):
        db = _db()
        _broadcast(db, "b2", B2_SENT, lead="meena", segment="B")
        webhook._apply_status_updates(db, T2, _failed())           # another tenant's receipt: nothing happens
        self.assertEqual(len(db.rows("broadcast_lead_scores")), 3)
        webhook._apply_status_updates(db, T1, _failed())
        self.assertEqual({r["id"] for r in db.rows("broadcast_lead_scores")}, {"s-b1-ravi", "s-b2-meena"})

    def test_a_failed_message_that_was_not_a_broadcast_changes_nothing(self):
        db = _db()
        db.rows("messages").append({"id": "m9", "tenant_id": T1, "lead_id": "ravi", "meta_message_id": "wamid.chat"})
        webhook._apply_status_updates(db, T1, [{"id": "wamid.chat", "status": "failed"}])
        self.assertEqual(sorted(_scores(db)), ["b1", "b2"])

    def test_an_error_while_removing_the_score_never_breaks_the_receipt(self):
        db = _db()
        with patch.object(broadcast_scores, "drop_failed", side_effect=RuntimeError("db down")):
            webhook._apply_status_updates(db, T1, _failed())
        message = next(m for m in db.rows("messages") if m["id"] == "m-b2-ravi")
        self.assertEqual(message["delivery_status"], "failed")


    def test_two_failed_broadcasts_in_a_row_reopen_the_last_delivered_one(self):
        for order in (("b2", "b3"), ("b3", "b2")):
            db = _db()
            _scores(db)["b2"]["finalized_at"] = B3_SENT
            _broadcast(db, "b3", B3_SENT)
            for bid in order:
                webhook._apply_status_updates(db, T1, _failed(bid))
            self.assertEqual(list(_scores(db)), ["b1"], order)
            self.assertIsNone(_scores(db)["b1"]["finalized_at"], order)


class AfterTheScoresAreMadeTests(unittest.TestCase):
    """A receipt that lands between the check before the scores and the scores themselves."""

    def setUp(self):
        self.db = FakeSupabase()
        for lead in ("ravi", "meena", "kala"):
            _broadcast(self.db, "b2", B2_SENT, lead=lead, status="delivered" if lead == "kala" else "failed")
        self.rows = self.db.rows("broadcast_recipients")

    def test_failed_sends_lose_their_score_and_the_others_keep_it(self):
        broadcast_scores.drop_already_failed(self.db, T1, self.rows)
        self.assertEqual([r["lead_id"] for r in self.db.rows("broadcast_lead_scores")], ["kala"])

    def test_one_error_does_not_stop_the_others(self):
        real = broadcast_scores.drop_failed

        def flaky(db, tenant_id, message_id):
            if message_id == "wamid.b2.ravi":
                raise RuntimeError("db hiccup")
            real(db, tenant_id, message_id)

        with patch.object(broadcast_scores, "drop_failed", side_effect=flaky):
            broadcast_scores.drop_already_failed(self.db, T1, self.rows)
        self.assertEqual({r["lead_id"] for r in self.db.rows("broadcast_lead_scores")}, {"ravi", "kala"})

    def test_more_than_one_batch_of_messages_is_checked(self):
        rows = [{"lead_id": f"x{n}", "send_status": "sent", "meta_message_id": f"none.{n}"} for n in range(150)]
        self.assertEqual([r["lead_id"] for r in broadcast_scores.not_failed(self.db, T1, rows + self.rows)][-1], "kala")
        self.assertEqual(len(broadcast_scores.not_failed(self.db, T1, rows + self.rows)), 151)


class SegmentDownloadTests(unittest.TestCase):
    def test_a_failed_lead_is_not_listed_even_when_the_broadcast_was_scheduled_long_before_it_went_out(self):
        """Ravi is hot from his chats. With no score on this broadcast the download falls back to that segment,
        so it must know that his message failed whenever it was sent."""
        db = _db()
        db.rows("leads").append({"id": "meena", "tenant_id": T1, "segment": "A", "score": 9})
        _broadcast(db, "b2", B2_SENT, lead="meena", segment="A", status="read")
        db.rows("scheduled_broadcasts").append({"id": "b2", "tenant_id": T1, "template_name": "diwali",
                                                "created_at": "2026-12-12T08:00:00+00:00"})   # sent two days later
        for table in ("messages", "broadcast_recipients"):
            for r in db.rows(table):
                r.update({"created_at": B2_SENT, "name": r["lead_id"], "phone": "+91" + r["lead_id"]})
        webhook._apply_status_updates(db, T1, _failed())
        with patch.object(upload, "get_supabase", return_value=db):
            csv_text = asyncio.run(upload.download_broadcast_tag_csv(
                broadcast_id="b2", tag_id=None, segment="A", ctx={"tenant_id": T1})).body.decode()
        self.assertIn("meena", csv_text)
        self.assertNotIn("ravi", csv_text)


class _Picker:
    def __init__(self, tenant_id, **_kw): pass
    def next(self): return {"id": "n1", "meta_phone_number_id": "pn1"}
    async def record_sent(self, sender): pass
    def numbers_used_label(self): return "+910000000000"


class FailedBeforeTheScoreExistsTests(unittest.TestCase):
    def test_a_receipt_that_beats_the_score_row_still_ends_with_no_score(self):
        """The scores are written after the whole run, so WhatsApp can report a failure before they exist."""
        db = FakeSupabase()
        for n, lead in ((1, "ravi"), (2, "meena")):
            db.rows("leads").append({"id": lead, "tenant_id": T1, "phone": f"+91900000000{n}", "deleted_at": None,
                                     "segment": "A"})
        _broadcast(db, "b1", B1_SENT, segment="A", status="read")
        db.rows("message_templates").append({"tenant_id": T1, "name": "diwali", "status": "APPROVED",
                                             "language": "en", "body_text": "hi", "variations": []})
        db.rows("scheduled_broadcasts").append({
            "id": "sb1", "tenant_id": T1, "status": "pending", "template_name": "diwali",
            "leads_json": [{"phone": "+919000000001", "name": "Ravi"}, {"phone": "+919000000002", "name": "Meena"}],
            "variable_mapping": [], "opt_in_source": "website"})

        async def send(*, to_number, **_kw):
            if to_number.endswith("2"):   # Ravi's failure arrives while the run is still sending to Meena
                webhook._apply_status_updates(db, T1, [{"id": "w1", "status": "failed", "errors": [{"code": 131042}]}])
            return {"messages": [{"id": "w" + to_number[-1]}]}

        with patch.object(ex, "get_supabase", return_value=db), patch.object(ex, "SenderPicker", _Picker), \
                patch.object(ex, "send_template_message", new=send), patch.object(ex, "meter"), \
                patch.object(ex, "new_lead_score_and_segment", return_value=(2, "C")):
            result = asyncio.run(ex.execute_broadcast(dict(db.rows("scheduled_broadcasts")[0])))

        self.assertEqual(result["sent"], 2)
        open_rows = {(r["broadcast_id"], r["lead_id"]) for r in db.rows("broadcast_lead_scores")
                     if not r.get("finalized_at")}
        self.assertEqual(open_rows, {("b1", "ravi"), ("sb1", "meena")})
        self.assertNotIn(("sb1", "ravi"), {(r["broadcast_id"], r["lead_id"]) for r in db.rows("broadcast_lead_scores")})


if __name__ == "__main__":
    unittest.main()
