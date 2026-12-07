"""Call Report "Share tip": one bell to that call's telecaller, once per call, managers only, own team only."""
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from team_fixture import (
    A1, A1_U, B1, LEADER_CTX, MANAGER_CTX, OWNER_CTX, T1, T2, TELECALLER_CTX, X1, Harness, uid,
)

CALL_A, CALL_B, CALL_X, CALL_NO_TIP, CALL_BLANK_TIP = (uid(i) for i in range(90, 95))
LEAD = uid(96)
COACH = {"time": "02:40", "start": 160, "quote": "we can't do that", "tip": "Offer the weekend batch before saying no."}


def _evaluation(coach):
    return {"evaluation_version": 4, "group": "real_conversation", "tips": ["keep"],
            "report": {"mood": [{"mood": "positive", "time": "00:10", "start": 10, "quote": "ok"}], "coach": coach}}


def _url(call_id):
    return f"/api/v1/call-review/calls/{call_id}/share-tip"


@contextmanager
def harness(provider="telecmi"):
    with Harness() as h, patch("app.routes.call_review.notify_user") as notify, \
            patch("app.routes.call_review.get_telecalling_config", return_value={"calling_provider": provider}):
        for call_id, caller, tenant, coach in (
            (CALL_A, A1, T1, dict(COACH)), (CALL_B, B1, T1, dict(COACH)), (CALL_X, X1, T2, dict(COACH)),
            (CALL_NO_TIP, A1, T1, None), (CALL_BLANK_TIP, A1, T1, {**COACH, "tip": "  "}),
        ):
            h.db.add("call_logs", id=call_id, tenant_id=tenant, caller_id=caller, lead_id=LEAD,
                     manual_status=None, evaluation=_evaluation(coach))
        h.notify = notify
        yield h


def _call(h, call_id):
    return next(r for r in h.db.rows("call_logs") if r["id"] == call_id)


def _shares(h, call_id=None):
    return [r for r in h.db.rows("app_audit_logs") if r.get("action") == "call.tip_shared"
            and (call_id is None or r.get("target_id") == call_id)]


def _no_evaluation_write(test, h):
    """The route never writes call_logs.evaluation (the AI pipeline rewrites it as a whole)."""
    for r in h.db.rows("call_logs"):
        test.assertNotIn("shared_at", ((r.get("evaluation") or {}).get("report") or {}).get("coach") or {})


class ShareTipTests(unittest.TestCase):
    def test_owner_sends_one_bell_to_that_telecaller(self):
        with harness() as h:
            res = h.as_(OWNER_CTX).post(_url(CALL_A))
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json(), {"shared": True, "already": False, "to": "Anitha"})
            h.notify.assert_called_once()
            args, kwargs = h.notify.call_args
            self.assertEqual(args[:2], (T1, A1_U))
            self.assertEqual(kwargs["type"], "call_tip")
            self.assertEqual(kwargs["title"], "A tip from your last call")
            self.assertEqual(kwargs["message"], COACH["tip"])
            self.assertIsNone(kwargs["dedupe_lead_id"])
            self.assertTrue(kwargs["push_url"].startswith("/dashboard/"))
            self.assertEqual(_call(h, CALL_A)["evaluation"], _evaluation(dict(COACH)))
            [row] = _shares(h)
            self.assertEqual((row["tenant_id"], row["target_type"], row["target_id"]), (T1, "call_log", CALL_A))
            self.assertEqual(row["metadata"], {"caller_id": A1})

    def test_second_press_sends_nothing(self):
        with harness() as h:
            c = h.as_(OWNER_CTX)
            self.assertEqual(c.post(_url(CALL_A)).status_code, 200)
            res = c.post(_url(CALL_A))
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json(), {"shared": False, "already": True, "to": "Anitha"})
            self.assertEqual(h.notify.call_count, 1)
            self.assertEqual(len(_shares(h, CALL_A)), 1)
            _no_evaluation_write(self, h)

    def test_another_clients_share_row_does_not_count(self):
        with harness() as h:
            h.db.add("app_audit_logs", id=uid(400), tenant_id=T2, action="call.tip_shared",
                     target_type="call_log", target_id=CALL_A, metadata={})
            res = h.as_(OWNER_CTX).post(_url(CALL_A))
            self.assertEqual(res.json()["shared"], True)
            h.notify.assert_called_once()

    def test_long_numbers_in_the_tip_are_masked(self):
        with harness() as h:
            ev = _call(h, CALL_A)["evaluation"]
            ev["report"]["coach"]["tip"] = "Say the office line 98765 43210 slowly; batch code 2024 and room 12-34-567."
            h.as_(OWNER_CTX).post(_url(CALL_A))
            msg = h.notify.call_args.kwargs["message"]
            self.assertNotIn("98765 43210", msg)
            self.assertNotIn("1234567", msg.replace("-", ""))
            self.assertIn("98•••••210", msg)
            self.assertIn("batch code 2024", msg)

    def test_lead_calls_say_whether_the_tip_was_shared(self):
        with harness() as h:
            for r in h.db.rows("call_logs"):
                r["created_at"] = "2026-10-02T10:00:00+00:00"
            c = h.as_(OWNER_CTX)
            q = {"start": "2026-10-01T00:00:00+00:00", "end": "2026-10-03T00:00:00+00:00"}
            before = {r["id"]: r["tip_shared"] for r in c.get(f"/api/v1/call-review/leads/{LEAD}/calls", params=q).json()["data"]}
            self.assertFalse(before[CALL_A])
            c.post(_url(CALL_A))
            after = {r["id"]: r["tip_shared"] for r in c.get(f"/api/v1/call-review/leads/{LEAD}/calls", params=q).json()["data"]}
            self.assertTrue(after[CALL_A])
            self.assertFalse(after[CALL_NO_TIP])

    def test_telecaller_is_refused(self):
        with harness() as h:
            self.assertEqual(h.as_(TELECALLER_CTX).post(_url(CALL_A)).status_code, 403)
            h.notify.assert_not_called()
            self.assertEqual(_shares(h), [])

    def test_team_leader_only_inside_their_team(self):
        with harness() as h:
            c = h.as_(LEADER_CTX)
            self.assertEqual(c.post(_url(CALL_B)).status_code, 403)
            h.notify.assert_not_called()
            self.assertEqual(_shares(h), [])
            self.assertEqual(c.post(_url(CALL_A)).status_code, 200)
            self.assertEqual(h.notify.call_args[0][1], A1_U)

    def test_manager_with_custom_role_may_share(self):
        with harness() as h:
            self.assertEqual(h.as_(MANAGER_CTX).post(_url(CALL_B)).status_code, 200)

    def test_other_client_or_unknown_call_is_404(self):
        with harness() as h:
            c = h.as_(OWNER_CTX)
            self.assertEqual(c.post(_url(CALL_X)).status_code, 404)
            self.assertEqual(c.post(_url(uid(999))).status_code, 404)
            h.notify.assert_not_called()
            self.assertEqual(_shares(h), [])

    def test_no_tip_is_409(self):
        with harness() as h:
            c = h.as_(OWNER_CTX)
            for call_id in (CALL_NO_TIP, CALL_BLANK_TIP):
                res = c.post(_url(call_id))
                self.assertEqual(res.status_code, 409)
                self.assertEqual(res.json()["detail"], "No tip on this call")
            h.notify.assert_not_called()

    def test_sim_clients_have_no_tips(self):
        with harness(provider="sim_basic") as h:
            self.assertEqual(h.as_(OWNER_CTX).post(_url(CALL_A)).status_code, 409)
            h.notify.assert_not_called()

    def test_telecaller_without_a_login_is_409_and_not_marked(self):
        with harness() as h:
            for r in h.db.rows("callers"):
                if r["id"] == A1:
                    r["user_id"] = None
            self.assertEqual(h.as_(OWNER_CTX).post(_url(CALL_A)).status_code, 409)
            h.notify.assert_not_called()
            self.assertEqual(_shares(h), [])


if __name__ == "__main__":
    unittest.main()
