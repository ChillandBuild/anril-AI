"""v9.2 wave 4 P97: Leads to call lists (self-filling) and the "give list" route."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.services import call_lists as cl
from app.services.call_rules import mask_phone

NOW = datetime(2026, 11, 23, 6, 0, tzinfo=timezone.utc)
A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"
C = "33333333-3333-3333-3333-333333333333"
OWNER = {"tenant_id": "t", "role": "owner", "user_id": "u"}


def ago(**kw):
    return (NOW - timedelta(**kw)).isoformat()


class _Res:
    def __init__(self, data=None):
        self.data = data


class _Q:
    def __init__(self, db, table):
        self.db, self.t, self.op, self.payload = db, table, "select", None
        self.f, self.neg = [], False

    def select(self, *a, **k):
        return self

    @property
    def not_(self):
        self.neg = True
        return self

    def update(self, p):
        self.op, self.payload = "update", p
        return self

    def insert(self, p):
        self.op, self.payload = "insert", p
        return self

    def eq(self, c, v):
        if c != "tenant_id":
            self.f.append(lambda r: r.get(c) == v)
        return self

    def neq(self, c, v):
        self.f.append(lambda r: r.get(c) != v)
        return self

    def in_(self, c, vals):
        vals = set(vals)
        self.f.append(lambda r: r.get(c) in vals)
        return self

    def is_(self, c, v):
        neg, self.neg = self.neg, False
        self.f.append((lambda r: r.get(c) is not None) if neg else (lambda r: r.get(c) is None))
        return self

    def gte(self, c, v):
        self.f.append(lambda r: (r.get(c) or "") >= v)
        return self

    def __getattr__(self, name):
        return lambda *a, **k: self

    def execute(self):
        rows = self.db.rows.setdefault(self.t, [])
        if self.op == "insert":
            self.db.inserted.setdefault(self.t, []).extend(self.payload if isinstance(self.payload, list) else [self.payload])
            return _Res([])
        hit = [r for r in rows if all(f(r) for f in self.f)]
        if self.op == "update":
            for r in hit:
                r.update(self.payload)
        return _Res([dict(r) for r in hit])


class DB:
    def __init__(self, rows):
        self.rows, self.inserted = rows, {}

    def table(self, name):
        return _Q(self, name)


def lead(i, **kw):
    base = {"id": f"l{i}", "name": f"Lead {i}", "phone": f"+91900000{i:04d}", "assigned_to": A, "source": "whatsapp",
            "call_status": "hot", "segment": "B", "score": 50, "created_at": ago(hours=2), "last_inbound_at": ago(hours=1),
            "deleted_at": None, "archived_at": None, "do_not_call": False, "opted_out": False, "converted_at": None,
            "lost_at": None, "blocked_at": None}
    base.update(kw)
    return base


def call(lid, when, status="completed", manual=None, lang=None):
    return {"lead_id": lid, "status": status, "manual_status": manual, "created_at": when, "preferred_language": lang}


def world(leads, calls=()):
    return DB({
        "callers": [{"id": A, "name": "Asha", "active": True, "user_id": "ua"},
                    {"id": B, "name": "Bala", "active": True, "user_id": "ub"},
                    {"id": C, "name": "Chitra", "active": True, "user_id": "uc",
                     "leave_from": "2026-11-20", "leave_to": "2026-11-25"}],
        "leads": list(leads), "call_logs": list(calls),
    })


def pool(db, tenant_id):
    return [{"id": r["id"], "name": r["name"]} for r in db.rows["callers"] if r.get("active")]


def keys(out):
    return {item["key"]: [r["lead_id"] for r in item["rows"]] for item in out["lists"]}


class Patched(unittest.TestCase):
    def setUp(self):
        for p in (patch("app.services.assignment.eligible_callers", side_effect=pool),
                  patch("app.services.call_lists.phone_mask_for", return_value=None)):
            p.start()
            self.addCleanup(p.stop)


class RuleTests(Patched):
    def run_lists(self, leads, calls=(), ctx=OWNER):
        return cl.leads_to_call(world(leads, calls), ctx, NOW)

    def test_hot_chats_boundary_15_minutes(self):
        out = self.run_lists([lead(1, created_at=ago(minutes=15)),
                              lead(2, created_at=ago(minutes=14, seconds=59))])
        self.assertEqual(keys(out)["hot_chats"], ["l1"])

    def test_hot_chats_needs_whatsapp_hot_never_called(self):
        out = self.run_lists([lead(1, source="instagram"), lead(2, call_status="warm"), lead(3)],
                             [call("l3", ago(minutes=30))])
        self.assertEqual(keys(out)["hot_chats"], [])

    def test_missed_latest_call_no_connect(self):
        calls = [call("l1", ago(days=2), status="no_answer"),
                 call("l2", ago(days=3), status="no_answer"), call("l2", ago(days=1), manual="connected"),
                 call("l3", ago(days=8), status="no_answer"),
                 call("l4", ago(days=1), manual="not_picked")]
        leads = [lead(i, call_status="warm", source="manual") for i in (1, 2, 3, 4)]
        self.assertEqual(sorted(keys(self.run_lists(leads, calls))["missed"]), ["l1", "l4"])

    def test_missed_found_even_when_not_hot_or_form(self):
        out = self.run_lists([lead(1, call_status="new", source="manual")],
                             [call("l1", ago(hours=3), status="no_answer")])
        self.assertEqual(keys(out)["missed"], ["l1"])

    def test_forms_30_day_window_and_never_called(self):
        leads = [lead(1, source="facebook", call_status="new", created_at=ago(days=30)),
                 lead(2, source="website", call_status="new", created_at=ago(days=31)),
                 lead(3, source="meta_form", call_status="new", created_at=ago(days=1)),
                 lead(4, source="instagram", call_status="new", created_at=ago(days=1))]
        out = self.run_lists(leads, [call("l4", ago(hours=5))])
        self.assertEqual(sorted(keys(out)["forms"]), ["l1", "l3"])

    def test_uploads_never_called(self):
        leads = [lead(1, source="upload", call_status="new", created_at=ago(days=90)),
                 lead(2, source="upload", call_status="new")]
        out = self.run_lists(leads, [call("l2", ago(days=40))])
        self.assertEqual(keys(out)["uploads"], ["l1"])
        self.assertEqual(out["lists"][3]["kind"], "upload")

    def test_uploads_older_than_90_days_not_shown(self):
        leads = [lead(1, source="upload", call_status="new", created_at=ago(days=91)),
                 lead(2, source="upload", call_status="new", created_at=ago(days=89))]
        out = self.run_lists(leads)
        self.assertEqual(keys(out)["uploads"], ["l2"])

    def test_calls_older_than_90_days_not_read(self):
        leads = [lead(1, source="upload", call_status="new", created_at=ago(days=10))]
        db = world(leads, [call("l1", ago(days=95))])
        members, _ = cl._build(db, OWNER, NOW)  # the fake applies gte, so only the last 90 days are read
        self.assertEqual([r["id"] for r in members["uploads"]], ["l1"])

    def test_gone_quiet_boundary_30_days(self):
        leads = [lead(1, call_status="warm", source="manual", last_inbound_at=ago(days=30), created_at=ago(days=90)),
                 lead(2, call_status="hot", source="manual", last_inbound_at=ago(days=29)),
                 lead(3, call_status="warm", source="manual", last_inbound_at=ago(days=60)),
                 lead(4, call_status="warm", source="manual", last_inbound_at=None),
                 lead(5, call_status="hot", source="manual", last_inbound_at=ago(days=45))]
        calls = [call("l3", ago(days=29, hours=23)), call("l5", ago(days=31), manual="connected")]
        out = self.run_lists(leads, calls)
        self.assertEqual(sorted(keys(out)["gone_quiet"]), ["l1", "l5"])

    def test_first_list_wins(self):
        out = self.run_lists([lead(1, last_inbound_at=ago(days=40), created_at=ago(days=40))])
        k = keys(out)
        self.assertEqual((k["hot_chats"], k["gone_quiet"]), (["l1"], []))
        self.assertEqual(sum(i["count"] for i in out["lists"]), 1)

    def test_cleaning_rules(self):
        bad = [lead(1, deleted_at="x"), lead(2, archived_at="x"), lead(3, do_not_call=True), lead(4, opted_out=True),
               lead(5, converted_at="x"), lead(6, lost_at="x"), lead(7, call_status="dnc"), lead(8, segment="D"),
               lead(9, blocked_at="x"), lead(10, call_status="converted")]
        out = self.run_lists(bad + [lead(11)])
        self.assertEqual(keys(out)["hot_chats"], ["l11"])

    def test_same_phone_keeps_newest(self):
        leads = [lead(1, phone="+919000000001", created_at=ago(days=3)),
                 lead(2, phone="91 90000 00001", created_at=ago(hours=3))]
        out = self.run_lists(leads)
        self.assertEqual(keys(out)["hot_chats"], ["l2"])

    def test_language_latest_else_any(self):
        leads = [lead(1, call_status="warm", source="manual"), lead(2), lead(3, call_status="warm", source="manual")]
        calls = [call("l1", ago(days=3), status="no_answer", lang="hindi"),
                 call("l1", ago(days=2), status="no_answer", lang="tamil"),
                 call("l1", ago(days=1), status="no_answer", lang=None),
                 call("l3", ago(days=1), status="no_answer")]
        out = self.run_lists(leads, calls)
        langs = {r["lead_id"]: r["language"] for item in out["lists"] for r in item["rows"]}
        self.assertEqual(langs, {"l1": "tamil", "l2": "Any", "l3": "Any"})

    def test_rows_top_20_oldest_first_and_count(self):
        leads = [lead(i, created_at=ago(hours=3, minutes=i)) for i in range(25)]
        item = self.run_lists(leads)["lists"][0]
        self.assertEqual((item["count"], len(item["rows"])), (25, 20))
        self.assertEqual(item["rows"][0]["lead_id"], "l24")

    def test_given_to_and_unassigned(self):
        leads = [lead(1), lead(2), lead(3, assigned_to=B), lead(4, assigned_to=None)]
        item = self.run_lists(leads)["lists"][0]
        self.assertEqual(item["unassigned"], 1)
        self.assertEqual(item["given_to"], [{"caller_id": A, "name": "Asha", "count": 2},
                                            {"caller_id": B, "name": "Bala", "count": 1}])
        self.assertEqual(item["count"], 4)


class ScopeTests(Patched):
    def test_caller_sees_own_rows_masked(self):
        leads = [lead(1, assigned_to=A), lead(2, assigned_to=B), lead(3, assigned_to=None)]
        ctx = {"tenant_id": "t", "role": "caller", "user_id": "ua", "caller_id": A, "permissions": ["telecalling.view"]}
        with patch("app.services.call_lists.phone_mask_for", return_value=mask_phone):
            out = cl.leads_to_call(world(leads), ctx, NOW)
        item = out["lists"][0]
        self.assertEqual([r["lead_id"] for r in item["rows"]], ["l1"])
        self.assertEqual((item["count"], item["unassigned"]), (1, 0))
        self.assertNotIn("9000000001", item["rows"][0]["phone"])

    def test_team_leader_sees_team_not_unassigned(self):
        leads = [lead(1, assigned_to=A), lead(2, assigned_to=B), lead(3, assigned_to=None)]
        ctx = {"tenant_id": "t", "role": "caller", "user_id": "ua", "caller_id": A, "permissions": ["team.view"]}
        with patch("app.services.call_iq_reports.caller_scope", return_value={A}), \
                patch("app.services.call_lists.caller_scope", return_value={A}):
            out = cl.leads_to_call(world(leads), ctx, NOW)
        self.assertEqual([r["lead_id"] for r in out["lists"][0]["rows"]], ["l1"])
        self.assertEqual(out["lists"][0]["unassigned"], 0)


class GuardTests(Patched):
    def test_caller_cannot_see_other_callers_missed_lead(self):
        leads = [lead(1, assigned_to=B, call_status="new", source="manual"),
                 lead(2, assigned_to=A, call_status="new", source="manual")]
        calls = [call("l1", ago(hours=3), status="no_answer"), call("l2", ago(hours=3), status="no_answer")]
        ctx = {"tenant_id": "t", "role": "caller", "user_id": "ua", "caller_id": A, "permissions": ["telecalling.view"]}
        out = cl.leads_to_call(world(leads, calls), ctx, NOW)
        self.assertEqual(keys(out)["missed"], ["l2"])

    def _give(self, db, ctx, to, allowed, **kw):
        def by_role(db_, ctx_):  # an owner sees everyone; a team leader only their team
            return None if ctx_.get("role") == "owner" else allowed
        scope = patch("app.services.call_iq_reports.caller_scope", side_effect=by_role)
        scope2 = patch("app.services.call_lists.caller_scope", side_effect=by_role)
        with scope, scope2:
            return cl.give_list(db, ctx, "hot_chats", to, allowed, NOW, **kw)

    def test_claimed_lead_not_given(self):
        db = world([lead(1, assigned_to=None), lead(2, assigned_to=None)])
        members, callers = cl._build(db, OWNER, NOW)
        db.rows["leads"][0]["assigned_to"] = C  # someone claimed it after the list was read
        with patch.object(cl, "_build", return_value=(members, callers)):
            out = cl.give_list(db, OWNER, "hot_chats", B, None, NOW)
        self.assertEqual(out["moved"], 1)
        self.assertEqual(db.rows["leads"][0]["assigned_to"], C)
        self.assertEqual(len(db.inserted["lead_stage_events"]), 1)

    TEAM_LEADER = {"tenant_id": "t", "role": "caller", "user_id": "ul", "caller_id": A, "permissions": ["team.manage"]}

    def test_team_leader_share_evenly_stays_in_team(self):
        db = world([lead(i, assigned_to=C) for i in range(1, 5)])  # C is on leave, so these are dealt
        db.rows["callers"].append({"id": "d", "name": "Outside", "active": True, "user_id": "ud"})
        out = self._give(db, self.TEAM_LEADER, None, {A, B, C})
        self.assertEqual(out["moved"], 4)
        self.assertTrue({r["assigned_to"] for r in db.rows["leads"]} <= {A, B})

    def test_team_leader_give_moves_only_team_leads(self):
        db = world([lead(1, assigned_to=A), lead(2, assigned_to="d"), lead(3, assigned_to=None)])
        db.rows["callers"].append({"id": "d", "name": "Outside", "active": True, "user_id": "ud"})
        out = self._give(db, self.TEAM_LEADER, B, {A, B})
        self.assertEqual(out["moved"], 1)
        owners = {r["id"]: r["assigned_to"] for r in db.rows["leads"]}
        self.assertEqual(owners, {"l1": B, "l2": "d", "l3": None})

    def test_share_evenly_does_not_reshuffle_active_callers(self):
        db = world([lead(1, assigned_to=A), lead(2, assigned_to=A), lead(3, assigned_to=B),
                    lead(4, assigned_to=None), lead(5, assigned_to=None), lead(6, assigned_to=C)])
        out = cl.give_list(db, OWNER, "hot_chats", None, None, NOW)
        owners = {r["id"]: r["assigned_to"] for r in db.rows["leads"]}
        self.assertEqual((owners["l1"], owners["l2"], owners["l3"]), (A, A, B))
        self.assertIn(owners["l4"], (A, B))
        self.assertIn(owners["l5"], (A, B))
        self.assertIn(owners["l6"], (A, B))  # held by someone on leave: dealt
        self.assertEqual(out["moved"], 3)

    def test_everyone_already_holds_theirs_is_kept(self):
        db = world([lead(1, assigned_to=A), lead(2, assigned_to=B)])
        out = cl.give_list(db, OWNER, "hot_chats", None, None, NOW)
        self.assertEqual((out["moved"], out["kept"], out["no_one_free"]), (0, 2, False))

    def test_cap_moves_first_max_and_says_so(self):
        db = world([lead(i, assigned_to=None, created_at=ago(hours=5, minutes=i)) for i in range(1, 5)])
        with patch("app.services.caller_leave.MAX_MOVE", 3):
            out = cl.give_list(db, OWNER, "hot_chats", B, None, NOW)
        self.assertEqual((out["moved"], out["capped"]), (3, True))

    def test_audit_once_even_if_a_later_chunk_fails(self):
        db = world([lead(i, assigned_to=None) for i in range(1, 4)])
        real = db.table
        calls = {"n": 0}

        def flaky(name):
            q = real(name)
            if name == "leads":
                orig = q.execute

                def boom():
                    if q.op == "update":
                        calls["n"] += 1
                        if calls["n"] >= 2:
                            raise RuntimeError("db blip")
                    return orig()
                q.execute = boom
            return q
        db.table = flaky
        seen = []
        with patch("app.services.caller_leave._CHUNK", 2), self.assertRaises(RuntimeError):
            cl.give_list(db, OWNER, "hot_chats", B, None, NOW, on_moved=seen.append)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["moved"], 2)
        self.assertEqual(len(db.inserted["lead_stage_events"]), 2)

    def test_form_query_bounded_in_sql(self):
        db = world([lead(1, source="facebook", call_status="new", created_at=ago(days=60))])
        out = cl.leads_to_call(db, OWNER, NOW)
        self.assertEqual(out["lists"][2]["count"], 0)


class RouteTests(Patched):
    def setUp(self):
        super().setUp()
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u"}
        self._as(OWNER)
        self.addCleanup(app.dependency_overrides.clear)
        # the routes read "now": make the fixture leads 2 hours old relative to the real clock
        two_hours = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self.db = world([lead(1, created_at=two_hours), lead(2, assigned_to=None, created_at=two_hours),
                         lead(3, assigned_to=B, created_at=two_hours)])
        for p in (patch("app.routes.call_iq_reports.get_supabase", return_value=self.db),
                  patch("app.services.caller_leave.now_ist", side_effect=lambda now=None: NOW)):
            p.start()
            self.addCleanup(p.stop)
        audit = patch("app.routes.call_iq_reports.record_audit_event")
        self.audit = audit.start()
        self.addCleanup(audit.stop)

    def _as(self, ctx):
        app.dependency_overrides[get_tenant_and_role] = lambda: ctx

    def owner_of(self, i):
        return next(r for r in self.db.rows["leads"] if r["id"] == f"l{i}")["assigned_to"]

    def test_get_lists(self):
        r = self.client.get("/api/v1/call-iq/lists")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["lists"][0]["count"], 3)

    def test_give_to_chosen_person_includes_unassigned_and_audits(self):
        r = self.client.post("/api/v1/call-iq/lists/hot_chats/give", json={"to_caller_id": B})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"moved": 2, "to": [{"name": "Bala", "count": 2}], "no_one_free": False, "capped": False, "kept": 1})
        self.assertEqual({self.owner_of(i) for i in (1, 2, 3)}, {B})
        self.assertEqual(len(self.db.inserted["lead_stage_events"]), 2)
        self.audit.assert_called_once()
        kw = self.audit.call_args.kwargs
        self.assertEqual((kw["action"], kw["target_id"], kw["metadata"]["list"], kw["metadata"]["method"]),
                         ("leads.move", "hot_chats", "hot_chats", "give_list"))

    def test_give_evenly(self):
        r = self.client.post("/api/v1/call-iq/lists/hot_chats/give", json={"to_caller_id": None})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["moved"], sum(t["count"] for t in r.json()["to"]))
        self.assertTrue({self.owner_of(i) for i in (1, 2, 3)} <= {A, B})
        self.assertNotIn(None, {self.owner_of(i) for i in (1, 2, 3)})

    def test_caller_403_and_nothing_moves(self):
        self._as({"tenant_id": "t", "role": "caller", "user_id": "u", "permissions": ["telecalling.view"]})
        r = self.client.post("/api/v1/call-iq/lists/hot_chats/give", json={"to_caller_id": B})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.owner_of(1), A)
        self.audit.assert_not_called()

    def test_team_view_only_403(self):
        self._as({"tenant_id": "t", "role": "caller", "user_id": "u", "permissions": ["team.view"]})
        r = self.client.post("/api/v1/call-iq/lists/hot_chats/give", json={"to_caller_id": B})
        self.assertEqual(r.status_code, 403)

    def test_team_leader_target_outside_team_403(self):
        self._as({"tenant_id": "t", "role": "caller", "user_id": "u", "permissions": ["team.manage"]})
        with patch("app.routes.call_iq_reports.caller_scope", return_value={A}):
            r = self.client.post("/api/v1/call-iq/lists/hot_chats/give", json={"to_caller_id": B})
        self.assertEqual(r.status_code, 403)

    def test_unknown_list_404_unknown_caller_404(self):
        self.assertEqual(self.client.post("/api/v1/call-iq/lists/nope/give", json={"to_caller_id": B}).status_code, 404)
        r = self.client.post("/api/v1/call-iq/lists/hot_chats/give",
                             json={"to_caller_id": "66666666-6666-6666-6666-666666666666"})
        self.assertEqual(r.status_code, 404)

    def test_nothing_to_give_no_audit(self):
        self.db.rows["leads"] = []
        r = self.client.post("/api/v1/call-iq/lists/hot_chats/give", json={"to_caller_id": B})
        self.assertEqual(r.status_code, 200)
        self.audit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
