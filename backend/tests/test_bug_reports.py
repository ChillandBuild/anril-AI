"""The Developer console's bug list: the two admin buttons, failed jobs, and what a developer may change."""
import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

from app.dependencies.auth import get_current_user
from app.main import app
from app.queue.safety import STALLED_NOTE
from app.services import bug_reports

SHOP, OTHER = "00000000-0000-0000-0000-0000000000a1", "00000000-0000-0000-0000-0000000000a2"
LEAD, REPLY, TYPED, ASKED, BUG = (f"00000000-0000-0000-0000-0000000000{n}" for n in ("b1", "c1", "c2", "c3", "d1"))
ADMIN = f"/api/v1/operator/clients/{SHOP}"
BUGS = "/api/v1/developer/bugs"


class _Query:
    def __init__(self, db, name):
        self.db, self.rows, self.patch, self.single = db, list(db.tables[name]), None, False

    def select(self, *_a, **_k): return self
    def order(self, *_a, **_k): return self
    def limit(self, *_a): return self
    def maybe_single(self): self.single = True; return self
    def eq(self, col, value): self.rows = [r for r in self.rows if r.get(col) == value]; return self
    def in_(self, col, values): self.rows = [r for r in self.rows if r.get(col) in values]; return self
    def range(self, a, b): self.db.ranges.append((a, b)); self.page = (a, b + 1); return self
    def update(self, patch): self.patch = patch; return self

    def execute(self):
        if self.patch is not None:
            if self.db.conflict:
                raise APIError({"code": "23505", "message": "duplicate key"})
            for r in self.rows:
                r.update(self.patch)
        if self.single:
            return MagicMock(data=self.rows[0]) if self.rows else None
        total = len(self.rows)
        return MagicMock(data=self.rows[slice(*getattr(self, "page", (0, None)))], count=total)


class _DB:
    def __init__(self):
        self.calls, self.ranges, self.conflict = [], [], False
        self.tables = {
            "system_admins": [{"user_id": "admin"}],
            "developers": [{"user_id": "dev"}],
            "tenants": [{"id": SHOP}, {"id": OTHER}],
            "messages": [
                {"id": REPLY, "tenant_id": SHOP, "lead_id": LEAD, "direction": "outbound", "is_ai_generated": True},
                {"id": TYPED, "tenant_id": SHOP, "lead_id": LEAD, "direction": "outbound", "is_ai_generated": False},
                {"id": ASKED, "tenant_id": SHOP, "lead_id": LEAD, "direction": "inbound", "is_ai_generated": False},
            ],
            "bug_reports": [],
        }

    def table(self, name): return _Query(self, name)

    def rpc(self, name, args):
        self.calls.append((name, args))
        return MagicMock(execute=lambda: MagicMock(data=BUG))


class _Base(unittest.TestCase):
    def setUp(self):
        self.db, self.client = _DB(), TestClient(app)
        for target in ("app.dependencies.system_admin", "app.dependencies.developer", "app.routes.operator_bugs", "app.routes.developer"):
            p = patch(f"{target}.get_supabase", return_value=self.db)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(app.dependency_overrides.pop, get_current_user, None)

    def call(self, method, path, body=None, user="admin"):
        app.dependency_overrides[get_current_user] = lambda: {"user_id": user, "email": f"{user}@x.test"}
        return self.client.request(method, path, json=body)


class AdminReportTests(_Base):
    def test_a_problem_is_filed_with_the_page_and_who_said_it(self):
        res = self.call("POST", f"{ADMIN}/bug-reports", {"note": "  SMS says off\nbut it is on  ", "section": "modules"})
        self.assertEqual((res.status_code, res.json()), (201, {"id": BUG}))
        [(name, args)] = self.db.calls
        self.assertEqual(name, "record_bug_report")
        self.assertEqual(args, {
            "p_source": "admin_report", "p_title": "SMS says off", "p_tenant_id": SHOP,
            "p_detail": {"note": "SMS says off\nbut it is on", "section": "modules", "reported_by": "admin@x.test"},
        })  # no fingerprint: two people's words are never merged

    def test_phone_numbers_and_emails_are_hidden_before_saving_and_a_long_note_is_kept(self):
        note = "Asha +91 98765 43210 asha@example.com " + "x" * 1500
        self.call("POST", f"{ADMIN}/bug-reports", {"note": note, "section": "modules"})
        saved = json.dumps(self.db.calls)
        self.assertNotIn("98765", saved)
        self.assertNotIn("asha@", saved)
        self.assertIn("x" * 1500, saved)
        self.assertLessEqual(len(self.db.calls[0][1]["p_title"]), 120)

    def test_hiding_numbers_never_cuts_the_end_of_a_long_note(self):
        note = "9876543210 " * 180 + "THE END"
        self.call("POST", f"{ADMIN}/bug-reports", {"note": note, "section": "modules"})
        self.assertTrue(self.db.calls[0][1]["p_detail"]["note"].endswith("THE END"))

    def test_bad_input_files_nothing(self):
        for path, body, code in (
            (f"{ADMIN}/bug-reports", {"note": "   ", "section": "modules"}, 422),
            (f"{ADMIN}/bug-reports", {"note": "x" * 2001, "section": "modules"}, 422),
            (f"{ADMIN}/bug-reports", {"note": "x", "section": "<b>"}, 422),
            ("/api/v1/operator/clients/nope/bug-reports", {"note": "x", "section": "modules"}, 422),
            (f"/api/v1/operator/clients/{LEAD}/bug-reports", {"note": "x", "section": "modules"}, 404),
        ):
            with self.subTest(path=path, body=str(body)[:40]):
                self.assertEqual(self.call("POST", path, body).status_code, code)
        self.assertEqual(self.db.calls, [])

    def test_only_admins_may_report(self):
        for user in ("dev", "owner"):
            for path, body in ((f"{ADMIN}/bug-reports", {"note": "x", "section": "modules"}),
                               (f"{ADMIN}/leads/{LEAD}/wrong-reply", {"note": "x", "message_id": REPLY})):
                with self.subTest(user=user, path=path):
                    self.assertEqual(self.call("POST", path, body, user=user).status_code, 403)
        self.assertEqual(self.db.calls, [])


class WrongReplyTests(_Base):
    def test_the_row_points_at_the_reply_and_holds_no_chat_text(self):
        res = self.call("POST", f"{ADMIN}/leads/{LEAD}/wrong-reply", {"note": "Should say closed on Sunday", "message_id": REPLY})
        self.assertEqual(res.status_code, 201)
        self.assertEqual(self.db.calls[0][1], {
            "p_source": "wrong_ai_reply", "p_title": "Should say closed on Sunday", "p_tenant_id": SHOP,
            "p_detail": {"note": "Should say closed on Sunday", "lead_id": LEAD, "message_id": REPLY, "reported_by": "admin@x.test"},
        })

    def test_only_an_anril_reply_to_that_lead_of_that_client(self):
        stranger = "00000000-0000-0000-0000-0000000000b9"
        for path, message in (
            (f"{ADMIN}/leads/{LEAD}/wrong-reply", TYPED),
            (f"{ADMIN}/leads/{LEAD}/wrong-reply", ASKED),
            (f"{ADMIN}/leads/{stranger}/wrong-reply", REPLY),
            (f"/api/v1/operator/clients/{OTHER}/leads/{LEAD}/wrong-reply", REPLY),
        ):
            with self.subTest(path=path, message=message):
                self.assertEqual(self.call("POST", path, {"note": "x", "message_id": message}).status_code, 404)
        self.assertEqual(self.db.calls, [])


class JobFailureTests(unittest.TestCase):
    def test_the_same_error_with_other_numbers_is_the_same_bug(self):
        a = bug_reports.job_failure("sms-send", "Timeout after 31s for 0b1c2d3e-0000-4000-8000-00000000aaaa")
        b = bug_reports.job_failure("sms-send", "Timeout after 45s for ffffffff-0000-4000-8000-00000000bbbb")
        self.assertEqual(a["fingerprint"], b["fingerprint"])
        self.assertNotEqual(a["fingerprint"], bug_reports.job_failure("sms-send", "Meta said no")["fingerprint"])
        self.assertNotEqual(a["fingerprint"], bug_reports.job_failure("otp-sweep", "Timeout after 31s")["fingerprint"])
        self.assertEqual((a["source"], a["severity"], a["title"]), ("health_check", "warning", "Background job failing: sms-send"))

    def test_a_server_stop_is_one_quiet_line_for_every_job(self):
        a, b = bug_reports.job_failure("sms-send", STALLED_NOTE), bug_reports.job_failure("otp-sweep", STALLED_NOTE)
        self.assertEqual(a, b)
        self.assertEqual(a["severity"], "info")

    def test_people_are_hidden_and_the_table_limits_hold(self):
        bug = bug_reports.job_failure("j" * 60, "recipient 919876543210 " + "é" * 3000)
        self.assertNotIn("919876543210", str(bug))
        self.assertLessEqual(len(bug["fingerprint"]), 200)
        self.assertLessEqual(len(bug["title"]), 200)
        self.assertTrue(bug_reports.job_failure("sms-send", "")["detail"]["error"])


class DeveloperBugsTests(_Base):
    def bug(self, n, **over):
        row = {"id": f"00000000-0000-0000-0000-{n:012d}", "source": "admin_report", "title": f"Bug {n}", "detail": {"note": "n"},
               "status": "new", "severity": "warning", "pr_url": None, "occurrences": 1, "tenants": {"name": "Demo Shop"},
               "created_at": "2026-12-14T00:00:00+00:00", "last_seen_at": "2026-12-14T00:00:00+00:00", **over}
        self.db.tables["bug_reports"].append(row)
        return row

    def test_the_list_by_view_with_counts(self):
        self.bug(1); self.bug(2, status="needs_human"); self.bug(3, status="pr_open"); self.bug(4, status="merged")
        self.bug(5, status="dismissed", tenants=None)
        body = self.call("GET", BUGS, user="dev").json()
        self.assertEqual([b["title"] for b in body["items"]], ["Bug 1", "Bug 2", "Bug 3"])
        self.assertEqual(body["counts"], {"open": 3, "fixed": 1, "dismissed": 1})
        self.assertEqual(body["items"][0]["business"], "Demo Shop")
        self.assertIsNone(self.call("GET", f"{BUGS}?view=dismissed", user="dev").json()["items"][0]["business"])
        self.assertEqual(self.call("GET", f"{BUGS}?view=all", user="dev").status_code, 422)

    def test_the_list_is_paged_by_the_server(self):
        for n in range(30):
            self.bug(n)
        body = self.call("GET", f"{BUGS}?page=2", user="dev").json()
        self.assertEqual((len(body["items"]), body["counts"]["open"], self.db.ranges), (5, 30, [(25, 49)]))

    def test_a_developer_can_move_a_bug(self):
        bug = self.bug(1)
        for status in ("needs_human", "merged", "dismissed", "new"):
            res = self.call("PATCH", f"{BUGS}/{bug['id']}", {"status": status}, user="dev")
            self.assertEqual((res.status_code, bug["status"]), (200, status))

    def test_agent_states_and_other_columns_cannot_be_set_by_hand(self):
        bug = self.bug(1)
        for body in ({"status": "pr_open"}, {"status": "diagnosing"}, {"status": "new", "pr_url": "https://github.com/x"}):
            self.assertEqual(self.call("PATCH", f"{BUGS}/{bug['id']}", body, user="dev").status_code, 422)
        self.assertEqual((bug["status"], bug["pr_url"]), ("new", None))

    def test_an_unknown_bug_and_one_that_came_back(self):
        self.assertEqual(self.call("PATCH", f"{BUGS}/{BUG}", {"status": "new"}, user="dev").status_code, 404)
        bug = self.bug(1, status="merged")
        self.db.conflict = True
        res = self.call("PATCH", f"{BUGS}/{bug['id']}", {"status": "new"}, user="dev")
        self.assertEqual(res.status_code, 409)
        self.assertIn("newer line", res.json()["detail"])

    def test_admins_do_not_get_the_list(self):
        self.assertEqual(self.call("GET", BUGS).status_code, 403)
        self.assertEqual(self.call("PATCH", f"{BUGS}/{BUG}", {"status": "new"}).status_code, 403)


class MigrationTests(unittest.TestCase):
    def test_the_code_and_the_table_agree(self):
        sql = (Path(__file__).resolve().parents[1] / "supabase/migrations/399_bug_reports.sql").read_text()
        statuses = set(re.findall(r"'(\w+)'", re.search(r"CHECK \(status IN \(([^)]*)\)", sql).group(1)))
        self.assertEqual(set().union(*bug_reports.VIEWS.values()), statuses)
        self.assertIn("ENABLE ROW LEVEL SECURITY", sql)
        self.assertIn("REVOKE ALL ON TABLE public.bug_reports FROM PUBLIC, anon, authenticated", sql)


if __name__ == "__main__":
    unittest.main()
