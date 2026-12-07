"""v9.2 wave 4 P90: Move leads from the Call IQ Live board (core split out of the leave move + its route)."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.services import caller_leave as cl

NOW = datetime(2026, 11, 23, 6, 0, tzinfo=timezone.utc)  # 11:30 IST, 23 Nov 2026

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"
C = "33333333-3333-3333-3333-333333333333"  # on leave
D = "44444444-4444-4444-4444-444444444444"
GONE = "55555555-5555-5555-5555-555555555555"
URL = "/api/v1/call-iq/move-leads"


class _Res:
    def __init__(self, data=None):
        self.data = data


class _Q:
    """Just enough of the query builder: eq / in_ filters, update applies them, select returns rows."""

    def __init__(self, db, table):
        self.db, self.t, self.op, self.payload, self.eq_, self.in_f = db, table, "select", None, {}, None
        self.single = False

    def select(self, *a, **k):
        return self

    def update(self, p):
        self.op, self.payload = "update", p
        return self

    def insert(self, p):
        self.op, self.payload = "insert", p
        return self

    def eq(self, c, v):
        self.eq_[c] = v
        return self

    def in_(self, c, vals):
        self.in_f = (c, set(vals))
        return self

    def maybe_single(self):
        self.single = True
        return self

    def __getattr__(self, name):
        return lambda *a, **k: self

    def execute(self):
        rows = self.db.rows.setdefault(self.t, [])
        if self.op == "insert":
            self.db.inserted.setdefault(self.t, []).extend(self.payload if isinstance(self.payload, list) else [self.payload])
            return _Res([])
        hit = [r for r in rows if all(r.get(k) == v for k, v in self.eq_.items() if k != "tenant_id")]
        if self.in_f:
            hit = [r for r in hit if r.get(self.in_f[0]) in self.in_f[1]]
        if self.op == "update":
            for r in hit:
                r.update(self.payload)
            return _Res([dict(r) for r in hit])
        if self.single:
            return _Res(hit[0] if hit else None)
        return _Res([dict(r) for r in hit])


class DB:
    def __init__(self, rows):
        self.rows, self.inserted = rows, {}

    def table(self, name):
        return _Q(self, name)


def _world(n=5):
    return DB({
        "callers": [
            {"id": A, "name": "Asha", "active": True, "leave_from": None, "leave_to": None},
            {"id": B, "name": "Bala", "active": True, "leave_from": None, "leave_to": None},
            {"id": C, "name": "Chitra", "active": True, "leave_from": "2026-11-20", "leave_to": "2026-11-25"},
            {"id": D, "name": "Dev", "active": True, "leave_from": None, "leave_to": None},
            {"id": GONE, "name": "Old", "active": False, "leave_from": None, "leave_to": None},
        ],
        "leads": [{"id": f"l{i}", "assigned_to": A, "segment": "B", "score": 50, "call_status": "new"} for i in range(n)],
    })


def _pool(db, tenant_id):
    return [{"id": r["id"], "name": r["name"]} for r in db.rows["callers"] if r.get("active")]


def _open(d, t, cid):
    return [dict(r) for r in d.rows["leads"] if r["assigned_to"] == cid]


def _flaky(db, fail_from=2):
    """The 2nd (and later) lead update raises, like a database blip half way through."""
    real, calls = db.table, {"n": 0}

    def table(name):
        q = real(name)
        if name == "leads":
            orig = q.execute

            def boom():
                if q.op == "update":
                    calls["n"] += 1
                    if calls["n"] >= fail_from:
                        raise RuntimeError("db blip")
                return orig()
            q.execute = boom
        return q
    db.table = table
    return db


class _Patched(unittest.TestCase):
    def setUp(self):
        for p in (patch("app.services.assignment.eligible_callers", side_effect=_pool),
                  patch.object(cl, "_open_lead_rows", side_effect=_open)):
            p.start()
            self.addCleanup(p.stop)


class CoreTests(_Patched):
    def test_leave_move_unchanged(self):
        db = _world()
        out = cl.move_leads_of_caller_on_leave(db, "t", A, NOW)
        self.assertEqual(out["moved"], 5)
        self.assertEqual(sorted(out["to"], key=lambda x: x["name"]), [{"name": "Bala", "count": 3}, {"name": "Dev", "count": 2}])
        meta = db.inserted["lead_stage_events"][0]["metadata"]
        self.assertEqual((meta["reason"], meta["method"]), ("moved_for_leave", "leave"))
        self.assertIsNotNone(next(r for r in db.rows["callers"] if r["id"] == A).get("leave_leads_moved_at"))

    def test_leave_nothing_to_move_still_marks_handled(self):
        db = _world(0)
        out = cl.move_leads_of_caller_on_leave(db, "t", A, NOW)
        self.assertEqual((out["moved"], out["no_one_free"]), (0, False))
        self.assertIsNotNone(next(r for r in db.rows["callers"] if r["id"] == A).get("leave_leads_moved_at"))

    def test_core_does_not_mark_leave_handled(self):
        db = _world()
        cl.move_open_leads(db, "t", A, method="live_board", reason="manual", now=NOW)
        self.assertIsNone(next(r for r in db.rows["callers"] if r["id"] == A).get("leave_leads_moved_at"))

    def test_move_to_chosen_person(self):
        db = _world()
        out = cl.move_open_leads(db, "t", A, to_caller_id=D, method="live_board", reason="manual", now=NOW)
        self.assertEqual(out, {"moved": 5, "to": [{"name": "Dev", "count": 5}], "no_one_free": False, "capped": False})
        self.assertEqual({r["assigned_to"] for r in db.rows["leads"]}, {D})
        meta = db.inserted["lead_stage_events"][0]["metadata"]
        self.assertEqual((meta["reason"], meta["method"], meta["prev_caller_id"], meta["prev_caller_name"]),
                         ("manual", "live_board", A, "Asha"))

    def test_chosen_person_on_leave_moves_nothing(self):
        db = _world()
        out = cl.move_open_leads(db, "t", A, to_caller_id=C, method="live_board", reason="manual", now=NOW)
        self.assertEqual((out["moved"], out["no_one_free"]), (0, True))
        self.assertEqual({r["assigned_to"] for r in db.rows["leads"]}, {A})

    def test_share_evenly_round_robin(self):
        db = _world(4)
        out = cl.move_open_leads(db, "t", A, method="live_board", reason="manual", now=NOW)
        self.assertEqual(sorted(out["to"], key=lambda x: x["name"]), [{"name": "Bala", "count": 2}, {"name": "Dev", "count": 2}])

    def test_allowed_limits_who_gets_leads(self):
        db = _world(4)
        out = cl.move_open_leads(db, "t", A, method="live_board", reason="manual", allowed={A, B}, now=NOW)
        self.assertEqual(out["to"], [{"name": "Bala", "count": 4}])

    def test_lead_ids_limit_which_leads_move(self):
        db = _world(4)
        out = cl.move_open_leads(db, "t", A, to_caller_id=B, lead_ids=["l1", "l3", "nope"],
                                 method="live_board", reason="manual", now=NOW)
        self.assertEqual(out["moved"], 2)
        self.assertEqual({r["id"] for r in db.rows["leads"] if r["assigned_to"] == B}, {"l1", "l3"})

    def test_claimed_lead_not_moved(self):
        db = _world()
        stale = [dict(r) for r in db.rows["leads"]]
        db.rows["leads"][0]["assigned_to"] = "z"  # someone else took it after we read the list
        with patch.object(cl, "_open_lead_rows", return_value=stale):
            out = cl.move_open_leads(db, "t", A, to_caller_id=B, method="live_board", reason="manual", now=NOW)
        self.assertEqual(out["moved"], 4)
        self.assertEqual(db.rows["leads"][0]["assigned_to"], "z")
        self.assertEqual(len(db.inserted["lead_stage_events"]), 4)

    def test_partial_failure_reports_and_logs_what_moved(self):
        db = _flaky(_world())
        seen = []
        with patch.object(cl, "_CHUNK", 2), self.assertRaises(RuntimeError):
            cl.move_open_leads(db, "t", A, to_caller_id=B, method="live_board", reason="manual", now=NOW,
                               on_moved=seen.append)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["moved"], 2)
        self.assertEqual(len(db.inserted["lead_stage_events"]), 2)
        self.assertEqual(sum(r["assigned_to"] == B for r in db.rows["leads"]), 2)

    def test_more_than_max_is_capped(self):
        db = _world(5)
        with patch.object(cl, "MAX_MOVE", 3):
            out = cl.move_open_leads(db, "t", A, to_caller_id=B, method="live_board", reason="manual", now=NOW)
        self.assertEqual((out["moved"], out["capped"]), (3, True))


class RouteTests(_Patched):
    def setUp(self):
        super().setUp()
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u"}
        self._as({"tenant_id": "t", "role": "owner", "user_id": "u"})
        self.addCleanup(app.dependency_overrides.clear)
        self.db = _world()
        for p in (patch("app.routes.call_iq_reports.get_supabase", return_value=self.db),
                  patch("app.services.caller_leave.now_ist", side_effect=lambda now=None: NOW)):
            p.start()
            self.addCleanup(p.stop)
        audit = patch("app.routes.call_iq_reports.record_audit_event")
        self.audit = audit.start()
        self.addCleanup(audit.stop)

    def _as(self, ctx):
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx

    def test_owner_moves_to_chosen_person(self):
        r = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": B})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"moved": 5, "to": [{"name": "Bala", "count": 5}], "no_one_free": False, "capped": False})

    def test_share_evenly_via_route(self):
        r = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": None})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["moved"], 5)
        self.assertEqual(len(r.json()["to"]), 2)

    def test_caller_role_403(self):
        self._as({"tenant_id": "t", "role": "caller", "user_id": "u", "permissions": ["telecalling.view", "telecalling.dialer"]})
        r = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": B})
        self.assertEqual(r.status_code, 403)
        self.assertEqual({x["assigned_to"] for x in self.db.rows["leads"]}, {A})

    def test_team_view_only_403(self):
        self._as({"tenant_id": "t", "role": "caller", "user_id": "u", "permissions": ["team.view"]})
        r = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": B})
        self.assertEqual(r.status_code, 403)
        self.assertEqual({x["assigned_to"] for x in self.db.rows["leads"]}, {A})

    def test_team_leader_outside_team_403(self):
        self._as({"tenant_id": "t", "role": "caller", "user_id": "u", "permissions": ["team.manage"]})
        with patch("app.routes.call_iq_reports.caller_scope", return_value={A, B}):
            to_outside = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": D})
            from_outside = self.client.post(URL, json={"from_caller_id": D, "to_caller_id": A})
            inside = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": None})
        self.assertEqual((to_outside.status_code, from_outside.status_code), (403, 403))
        self.assertEqual(inside.status_code, 200, inside.text)
        self.assertEqual(inside.json()["to"], [{"name": "Bala", "count": 5}])  # share evenly stays inside the team

    def test_same_person_400(self):
        r = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": A})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["detail"], "Pick someone else")

    def test_unknown_or_inactive_caller_404(self):
        unknown = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": "66666666-6666-6666-6666-666666666666"})
        inactive = self.client.post(URL, json={"from_caller_id": GONE, "to_caller_id": B})
        self.assertEqual((unknown.status_code, inactive.status_code), (404, 404))

    def test_bad_id_422(self):
        r = self.client.post(URL, json={"from_caller_id": "not-a-uuid", "to_caller_id": None})
        self.assertEqual(r.status_code, 422)

    def test_audit_row_written_once(self):
        r = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": B})
        self.assertEqual(r.status_code, 200, r.text)
        self.audit.assert_called_once()
        kw = self.audit.call_args.kwargs
        self.assertEqual((kw["tenant_id"], kw["actor_user_id"], kw["actor_role"], kw["action"], kw["target_type"], kw["target_id"]),
                         ("t", "u", "owner", "leads.move", "caller", A))
        self.assertEqual(kw["metadata"], {"moved": 5, "to": [{"name": "Bala", "count": 5}], "method": "live_board"})

    def test_partial_failure_still_writes_one_audit_row(self):
        _flaky(self.db)
        with patch.object(cl, "_CHUNK", 2):
            r = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": B})
        self.assertEqual(r.status_code, 500)
        self.audit.assert_called_once()
        self.assertEqual(self.audit.call_args.kwargs["metadata"]["moved"], 2)

    def test_nothing_to_move_no_audit(self):
        self.db.rows["leads"] = []
        r = self.client.post(URL, json={"from_caller_id": A, "to_caller_id": B})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["moved"], 0)
        self.audit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
