"""v9.2 AI report card: vs last week, team reply time, chats by result, chats to look at."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import ai_setup_report as rep
from tests.fake_supabase import FakeSupabase

T = "t1"
NOW = datetime.now(timezone.utc)
iso = lambda d: d.isoformat()


class ChatResultTests(unittest.TestCase):
    def test_order_of_results(self):
        h = {"L5"}
        self.assertEqual(rep.chat_result({"id": "L1", "converted_at": "x"}, h, NOW), "paid")
        self.assertEqual(rep.chat_result({"id": "L2", "booked_at": "x"}, h, NOW), "booked")
        self.assertEqual(rep.chat_result({"id": "L3", "lost_at": "x"}, h, NOW), "lost")
        self.assertEqual(rep.chat_result({"id": "L5"}, h, NOW), "passed")
        self.assertEqual(rep.chat_result({"id": "L6", "last_inbound_at": iso(NOW - timedelta(days=3))}, h, NOW), "quiet")
        self.assertEqual(rep.chat_result({"id": "L7", "last_inbound_at": iso(NOW - timedelta(hours=3))}, h, NOW), "talking")


class CardTests(unittest.TestCase):
    def test_card_has_the_new_parts(self):
        db = FakeSupabase()
        db.add("leads", id="L1", tenant_id=T, name="Meena", converted_at=None, won_deal_count=0, lost_at=None,
               booked_at=None, last_inbound_at=iso(NOW - timedelta(hours=1)))
        db.add("messages", id="m1", tenant_id=T, lead_id="L1", is_ai_generated=True, direction="outbound",
               created_at=iso(NOW - timedelta(hours=2)), reply_source=None)
        db.add("chat_handovers", id="h1", tenant_id=T, lead_id="L1", status="resolved",
               opened_at=iso(NOW - timedelta(hours=3)), answered_at=iso(NOW - timedelta(hours=3) + timedelta(minutes=40)), reason="x")
        db.add("ai_reply_feedback", tenant_id=T, lead_id="L1", reason="wrong", note="said COD", created_at=iso(NOW - timedelta(hours=1)))
        with patch.object(rep, "_handled", return_value={"chats": 10, "handled_by_aira": 7, "handed_over": 1, "knowledge_gaps": 0}), \
             patch.object(rep, "couldnt_answer", return_value=[]), \
             patch.object(rep, "_ai_revenue", return_value=500000), patch.object(rep, "_ai_paid_count", return_value=2):
            card = rep.report_card(db, T, 7, sees_money=True)
        self.assertEqual(card["previous"]["handled_alone_pct"], 70)
        self.assertEqual((card["handled_alone"], card["previous"]["handled_alone"]), (7, 7))
        self.assertEqual(card["previous"]["revenue_from_ai_paise"], 500000)
        self.assertEqual(card["team_reply_min"], 40)
        self.assertEqual(card["results"]["passed"], 1)
        self.assertEqual(card["paid_orders_by_ai"], 2)
        kinds = [p["kind"] for p in card["look_at"]]
        self.assertEqual(kinds, ["wrong", "slow"])
        self.assertEqual(card["look_at"][0]["name"], "Meena")

    def test_money_stays_hidden(self):
        with patch.object(rep, "_handled", return_value={"chats": 0}), patch.object(rep, "couldnt_answer", return_value=[]):
            card = rep.report_card(FakeSupabase(), T, 7, sees_money=False)
        self.assertNotIn("revenue_from_ai_paise", card["previous"])
        self.assertNotIn("paid_orders_by_ai", card)


class OnePassedNumberTests(unittest.TestCase):
    """P2-17: Reports > Team, the report card and Brain count "passed to a person" the same way."""

    def _db(self):
        db = FakeSupabase()
        # 3 distinct leads in the last 7 days (L1 twice, one resolved), 2 more between day 8 and 30,
        # and none of these chats has an inbound message (the old report-card rule dropped them).
        for i, (lead, days_ago, status) in enumerate([
                ("L1", 1, "open"), ("L1", 2, "resolved"), ("L2", 3, "resolved"), ("L3", 5, "open"),
                ("L4", 12, "resolved"), ("L5", 25, "open")]):
            db.add("chat_handovers", id=f"h{i}", tenant_id=T, lead_id=lead, status=status, reason="x",
                   opened_at=iso(datetime.now(timezone.utc) - timedelta(days=days_ago, hours=1)))
        db.add("chat_handovers", id="other", tenant_id="t2", lead_id="L9", status="open", reason="x",
               opened_at=iso(datetime.now(timezone.utc) - timedelta(days=1)))
        return db

    def test_one_passed_number_everywhere(self):
        from app.services import reports_team
        from app.services.reports_common import Flags
        db = self._db()
        for days, expected in ((30, 5), (7, 3)):
            period = rep.period_for(days)
            single = reports_team.passed_to_person(db, T, period.start, period.end)
            self.assertEqual(single, expected)
            numbers, _ = reports_team.compute(db, T, period, Flags(True, True))
            self.assertEqual(numbers["passed_to_person"], single)
            # the database counts disagree on purpose: the card must still use the one function
            with patch.object(rep, "_handled", return_value={"chats": 10, "handled_by_aira": 7, "handed_over": 99,
                                                              "knowledge_gaps": 0}),                  patch.object(rep, "couldnt_answer", return_value=[]):
                card = rep.report_card(db, T, days, sees_money=False)
            self.assertEqual(card["passed_to_person"], single)
            self.assertEqual(card["previous"]["passed_to_person"],
                             reports_team.passed_to_person(db, T, period.start - timedelta(days=days),
                                                           period.start - timedelta(days=1)))

    def test_brain_headline_uses_the_same_number(self):
        from app.services import reports_team
        from app.services.brain import headline
        db = self._db()
        now = datetime.now(headline.IST)
        headline.clear_cache()
        out = headline.build_headline(db, T, now=now)
        self.assertEqual(out["handed_over"], reports_team.passed_to_person(db, T, headline.window_start(now).date(),
                                                                          now.date()))
        self.assertEqual(out["handed_over"], 3)
        headline.clear_cache()


if __name__ == "__main__":
    unittest.main()
