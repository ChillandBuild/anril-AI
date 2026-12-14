"""GET /api/v1/developer/logs: stored webhook and page failures, repeats grouped, no customer data."""
import asyncio
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import developer_logs, scheduler_console
from app.services.hide_people import hide_people

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
ASTRO, KELIR = "t-astro", "t-kelir"


def ago(**kw):
    return (NOW - timedelta(**kw)).isoformat()


class _Query:
    """Filters like the real client and stops at 1,000 rows like the real server."""

    def __init__(self, rows): self.rows, self.cols = rows, None
    def select(self, cols, **_k): self.cols = [c.strip() for c in cols.split(",")]; return self
    def eq(self, c, v): self.rows = [r for r in self.rows if r.get(c) == v]; return self
    def in_(self, c, vs): self.rows = [r for r in self.rows if r.get(c) in vs]; return self
    def gt(self, c, v): self.rows = [r for r in self.rows if r.get(c) > v]; return self
    def gte(self, c, v): self.rows = [r for r in self.rows if r.get(c) >= v]; return self
    def lte(self, c, v): self.rows = [r for r in self.rows if r.get(c) <= v]; return self
    def order(self, *_a, **_k): return self
    def range(self, a, b): self.rows = self.rows[a:b + 1]; return self
    def limit(self, n): self.rows = self.rows[:n]; return self

    def execute(self):
        rows = [{c: r.get(c) for c in self.cols} for r in self.rows[:1000]]
        return type("Res", (), {"data": rows, "count": len(rows)})()


class _DB:
    def __init__(self, broken=(), **tables):
        self.broken = broken
        self.tables = {"tenants": [{"id": ASTRO, "name": "AstroTamil"}, {"id": KELIR, "name": "kelirsm"}], **tables}

    def table(self, name):
        if name in self.broken:
            raise RuntimeError("connection lost")
        return _Query(list(self.tables.get(name, [])))


def run(days=7, **kw):
    return developer_logs.recent(_DB(**kw), days, NOW)


class DeveloperLogsTests(unittest.TestCase):
    def test_nothing_stored_is_an_empty_list(self):
        self.assertEqual(run(), {"days": 7, "items": [], "unavailable": []})

    def test_a_payment_webhook_that_never_finished(self):
        rows = [
            {"event_id": "a", "tenant_id": ASTRO, "event": "payment_link.paid", "status": "processing", "claimed_at": ago(minutes=30), "received_at": ago(minutes=30)},
            {"event_id": "b", "tenant_id": ASTRO, "event": "payment_link.paid", "status": "processing", "claimed_at": ago(seconds=30), "received_at": ago(seconds=30)},
            {"event_id": "c", "tenant_id": ASTRO, "event": "refund.created", "status": "done", "claimed_at": ago(minutes=30), "received_at": ago(minutes=30)},
        ]
        items = run(razorpay_webhook_events=rows)["items"]
        self.assertEqual(len(items), 1)  # still running and finished ones are not failures
        self.assertEqual((items[0]["source"], items[0]["level"], items[0]["count"]), ("payments", "error", 1))
        self.assertEqual(items[0]["business"], "AstroTamil")
        self.assertIn("payment_link.paid", items[0]["detail"])

    def test_otp_updates_we_could_not_deliver(self):
        base = {"tenant_id": KELIR, "event": "delivered", "attempts": 5}
        rows = [
            {**base, "id": 1, "status": "failed", "last_error": "Status URL answered HTTP 500", "created_at": ago(hours=3)},
            {**base, "id": 2, "status": "failed", "last_error": "Status URL answered HTTP 500", "created_at": ago(hours=1)},
            {**base, "id": 3, "status": "pending", "attempts": 2, "last_error": "Could not reach the status URL (ConnectError)", "created_at": ago(minutes=5)},
            {**base, "id": 4, "status": "pending", "attempts": 0, "last_error": None, "created_at": ago(minutes=1)},
            {**base, "id": 5, "status": "delivered", "last_error": None, "created_at": ago(hours=1)},
        ]
        items = run(otp_status_events=rows)["items"]
        self.assertEqual([(i["level"], i["count"]) for i in items], [("error", 2), ("warning", 1)])
        self.assertEqual(items[0]["last_at"], ago(hours=1))
        self.assertEqual(items[0]["detail"], "Status URL answered HTTP 500")

    def test_sms_reports_without_our_sms_are_information_and_counted_past_1000(self):
        rows = [{"id": f"{i:05}", "tenant_id": ASTRO, "status": "Delivered", "matched": False, "received_at": ago(hours=2)} for i in range(1400)]
        rows.append({"id": "99999", "tenant_id": ASTRO, "status": "Delivered", "matched": False, "received_at": ago(minutes=3)})  # the 15-minute matcher may still find it
        rows.append({"id": "99998", "tenant_id": ASTRO, "status": "Failed", "matched": True, "received_at": ago(hours=2)})
        items = run(sms_delivery_events=rows)["items"]
        self.assertEqual([(i["source"], i["level"], i["count"]) for i in items], [("sms", "info", 1400)])

    def test_page_crashes_and_dead_channel_tokens(self):
        got = run(
            client_error_reports=[{"id": 1, "tenant_id": KELIR, "path": "/dashboard/templates/new", "digest": "123", "created_at": ago(days=1)}],
            incidents=[
                {"id": 1, "tenant_id": ASTRO, "type": "token_invalid", "detail": {"channel": "instagram", "error": "The session is invalid"}, "created_at": ago(days=2)},
                {"id": 2, "tenant_id": ASTRO, "type": "quality_red", "detail": {"number": "+919999999999"}, "created_at": ago(days=1)},
            ])["items"]
        self.assertEqual({i["source"] for i in got}, {"pages", "channels"})
        page = next(i for i in got if i["source"] == "pages")
        self.assertIn("/dashboard/templates/new", page["detail"])
        self.assertIn("123", page["detail"])
        token = next(i for i in got if i["source"] == "channels")
        self.assertIn("instagram", token["detail"].lower())

    def test_only_the_chosen_days(self):
        rows = [{"id": i, "tenant_id": KELIR, "path": "/dashboard/x", "digest": str(i), "created_at": ago(days=d)} for i, d in enumerate((0.5, 5, 20))]
        self.assertEqual([len(run(days, client_error_reports=rows)["items"]) for days in (1, 7, 30)], [1, 2, 3])

    def test_errors_come_first_then_the_newest(self):
        got = run(
            sms_delivery_events=[{"id": "1", "tenant_id": ASTRO, "status": "Delivered", "matched": False, "received_at": ago(hours=1)}],
            client_error_reports=[{"id": 1, "tenant_id": KELIR, "path": "/a", "digest": None, "created_at": ago(days=3)},
                                  {"id": 2, "tenant_id": KELIR, "path": "/b", "digest": None, "created_at": ago(days=1)}])["items"]
        self.assertEqual([i["detail"][:2] for i in got[:2]], ["/b", "/a"])
        self.assertEqual(got[-1]["level"], "info")

    def test_one_broken_source_is_named_and_the_rest_still_show(self):
        got = run(broken=("razorpay_webhook_events",),
                  client_error_reports=[{"id": 1, "tenant_id": KELIR, "path": "/a", "digest": None, "created_at": ago(days=1)}])
        self.assertEqual(got["unavailable"], ["payments"])
        self.assertEqual(len(got["items"]), 1)
        # names missing is not a reason to hide the failures
        self.assertEqual(len(run(broken=("tenants",), client_error_reports=[{"id": 1, "tenant_id": KELIR, "path": "/a", "digest": None, "created_at": ago(days=1)}])["items"]), 1)

    def test_no_phone_numbers_or_message_contents_leave(self):
        got = run(
            sms_delivery_events=[{"id": "1", "tenant_id": ASTRO, "status": "Failed", "matched": False, "received_at": ago(hours=1), "phone": "9876543210", "payload": {"message": "secret words"}}],
            otp_status_events=[{"id": 1, "tenant_id": ASTRO, "event": "failed", "status": "failed", "attempts": 5, "last_error": "No status URL set", "created_at": ago(hours=1), "payload": {"phone": "9876543210"}}])
        text = json.dumps(got)
        self.assertEqual(len(got["items"]), 2)
        self.assertNotIn("9876543210", text)
        self.assertNotIn("secret words", text)

    def test_two_clients_with_the_same_name_stay_apart(self):
        rows = [{"id": i, "tenant_id": t, "path": "/a", "digest": None, "created_at": ago(days=1)} for i, t in enumerate(("gone-1", "gone-2"))]
        got = run(client_error_reports=rows)["items"]
        self.assertEqual({i["tenant_id"] for i in got}, {"gone-1", "gone-2"})

    def test_a_failed_otp_update_without_a_stored_reason(self):
        got = run(otp_status_events=[{"id": 1, "tenant_id": ASTRO, "status": "failed", "attempts": 5, "last_error": None, "created_at": ago(hours=1)}])
        self.assertEqual(got["items"][0]["detail"], "No reason stored")


class HidePeopleTests(unittest.TestCase):
    def test_numbers_emails_and_copied_rows_are_hidden(self):
        for raw, gone in (
            ("duplicate key: Key (phone)=(+919876543210) already exists", "9876543210"),
            ("recipient +91 98765 43210 not allowed", "98765"),
            ("recipient 98765 43210 not allowed", "43210"),
            ("bad number 919876543210", "919876543210"),
            ("no mailbox for asha.k@example.com", "asha"),
            ("call 98 7654 3210 back", "3210"),
            ("call 9876-543-210 back", "543"),
            ("call 91 98765-43210 back", "43210"),
            ("1 validation error [type=x, input_value='my father is ill', input_type=str]", "father"),
            ("bad byte \x00 here", "\x00"),
            ("{'message': 'null value', 'details': 'Failing row contains (7, Asha, my father is ill).'}", "father"),
            ("Key (name)=(Asha Kumar) already exists", "Asha"),
            ("Key (name)=(Asha (Sr) Kumar) already exists", "Kumar"),
        ):
            with self.subTest(raw=raw):
                self.assertNotIn(gone, hide_people(raw))

    def test_useful_text_survives(self):
        for raw in ("worker died mid-run", "The read operation timed out", "Server error 503 at 2026-12-14 08:36:47", "took 9 of 12 tries, 800 ms", None):
            self.assertEqual(hide_people(raw), raw)
        self.assertIn("duplicate key", hide_people("duplicate key: Key (phone)=(1) already exists"))
        self.assertLessEqual(len(hide_people("x" * 2000)), 300)

    def test_the_schedulers_page_hides_people_in_both_places(self):
        bad = "recipient 919876543210 not allowed"
        db = MagicMock()
        db.table.return_value.select.return_value.in_.return_value.order.return_value.limit.return_value.execute.return_value.data = [
            {"job_id": "sms-send", "status": "error", "ran_at": ago(hours=1), "error": bad}]
        with patch("app.services.scheduler_console.get_supabase", return_value=db), \
             patch("app.services.scheduler_console.build_jobs", AsyncMock(return_value=[{"id": "sms-send", "last_error": bad}, {"id": "ok", "last_error": None}])):
            out = asyncio.run(scheduler_console.health())
        self.assertNotIn("919876543210", json.dumps(out))
        self.assertIn("not allowed", out["jobs"][0]["last_error"])
        self.assertIn("not allowed", out["recent_failures"][0]["error"])


if __name__ == "__main__":
    unittest.main()
