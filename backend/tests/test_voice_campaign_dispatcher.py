"""Bulk Calls dispatcher: which queued call starts next, 4 at a time across the whole account.

Times: 13:30 UTC = 7:00 pm IST (inside calling hours), 17:00 UTC = 10:30 pm IST (outside).
"""
import asyncio
import copy
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.services as _services_pkg  # noqa: E402

try:  # the real client may or may not exist yet; the dispatcher only needs these two names
    from app.services import piopiy_client  # noqa: E402
except ImportError:
    piopiy_client = types.ModuleType("app.services.piopiy_client")

    class _PiopiyError(Exception):
        status = 0
        detail = ""

    async def _start_call(**_kw):
        raise NotImplementedError

    piopiy_client.PiopiyError = _PiopiyError
    piopiy_client.start_call = _start_call
    sys.modules["app.services.piopiy_client"] = piopiy_client
    _services_pkg.piopiy_client = piopiy_client

from app.config import settings  # noqa: E402
from app.services.call_rules import DEFAULT_RULES  # noqa: E402
from app.services import voice_campaign_dispatcher as disp  # noqa: E402
from app.services.voice_campaign_common import (  # noqa: E402
    CALLS, CAMPAIGNS, HEALTH, BulkCallsConfig,
)

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER = "bbbbbbbb-0000-0000-0000-000000000002"
CAMP_A = "cccccccc-0000-0000-0000-00000000000a"
CAMP_B = "cccccccc-0000-0000-0000-00000000000b"
INSIDE = datetime(2026, 11, 30, 13, 30, tzinfo=timezone.utc)
OUTSIDE = datetime(2026, 11, 30, 17, 0, tzinfo=timezone.utc)


class _Result:
    def __init__(self, data, count=None):
        self.data, self.count = data, count


class _Query:
    """The supabase query-builder calls the dispatcher makes, over plain lists of dicts."""

    def __init__(self, db, table):
        self.db, self.table = db, table
        self.filters, self.op, self.payload = [], "select", None
        self.cap, self.sort, self.want_count = None, None, False

    def select(self, *_a, count=None, **_k):
        self.want_count = bool(count)
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def _cmp(self, col, val, fn):
        self.filters.append(lambda r: r.get(col) is not None and fn(r.get(col), val))
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def neq(self, col, val):
        self.filters.append(lambda r: r.get(col) != val)
        return self

    def in_(self, col, vals):
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def is_(self, col, val):
        self.filters.append(lambda r: (r.get(col) is None) == (val == "null"))
        return self

    def lt(self, col, val):
        return self._cmp(col, val, lambda a, b: a < b)

    def gt(self, col, val):
        return self._cmp(col, val, lambda a, b: a > b)

    def gte(self, col, val):
        return self._cmp(col, val, lambda a, b: a >= b)

    def lte(self, col, val):
        return self._cmp(col, val, lambda a, b: a <= b)

    def order(self, col, desc=False, **_k):
        self.sort = (col, desc)
        return self

    def limit(self, n):
        self.cap = n
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        hit = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == "update":
            for r in hit:
                r.update(self.payload)
            return _Result([dict(r) for r in hit])
        total = len(hit)
        if self.sort:
            col, desc = self.sort
            hit.sort(key=lambda r: (r.get(col) is None, r.get(col) or ""), reverse=desc)
        if self.cap is not None:
            hit = hit[: self.cap]
        return _Result([dict(r) for r in hit], count=total if self.want_count else None)


class FakeDB:
    def __init__(self, **tables):
        self.tables = {k: copy.deepcopy(v) for k, v in tables.items()}

    def table(self, name):
        return _Query(self, name)

    def get(self, table, row_id):
        return next(r for r in self.tables[table] if r["id"] == row_id)


def _campaign(cid=CAMP_A, tenant=TENANT, started="2026-11-30T12:00:00+00:00", **over):
    row = {"id": cid, "tenant_id": tenant, "status": "running", "caller_id": "917948568665",
           "audio_url": f"https://files.example/{cid}.wav", "started_at": started,
           "stop_reason": None, "finished_at": None}
    row.update(over)
    return row


def _call(rid, cid=CAMP_A, tenant=TENANT, status="queued", n=0, **over):
    row = {"id": rid, "campaign_id": cid, "tenant_id": tenant, "phone": f"9198400000{n:02d}",
           "status": status, "result": None, "hangup_reason": None, "dialed_at": None,
           "ended_at": None, "billed_seconds": None, "piopiy_request_id": None,
           "created_at": f"2026-11-30T11:{n:02d}:00+00:00"}
    row.update(over)
    return row


class World:
    """One fake database plus a recorder for every call sent to Piopiy."""

    def __init__(self, monkeypatch, campaigns, calls, cap=2000, enabled=True, max_concurrent=4):
        self.db = FakeDB(**{CAMPAIGNS: campaigns, CALLS: calls})
        self.started, self.fail, self.extra = [], {}, {}
        self.config = BulkCallsConfig(enabled=enabled, caller_id="917948568665", monthly_answered_cap=cap)
        monkeypatch.setattr(disp, "get_supabase", lambda: self.db)
        self.config_error = {}  # tenant id -> exception raised when its settings are read
        monkeypatch.setattr(disp, "get_bulk_calls_config", self._config)
        monkeypatch.setattr(settings, "piopiy_max_concurrent", max_concurrent)
        monkeypatch.setattr(piopiy_client, "start_call", self._start_call)
        self.callbacks = []  # row ids the sweep put in the telecaller call-back list
        monkeypatch.setattr(disp, "put_in_callback_list", lambda _db, row: self.callbacks.append(row["id"]))
        self.rules, self.rule_reads = {}, []  # tenant id -> call rules; every read is recorded
        monkeypatch.setattr(disp, "get_rules", self._rules)
        self.blocked = []  # row ids the sweep marked "do not call" (a saved stop key)
        monkeypatch.setattr(disp, "mark_do_not_call", lambda _db, row: self.blocked.append(row["id"]))

    def _rules(self, _db, tenant_id):
        self.rule_reads.append(tenant_id)
        return self.rules.get(tenant_id, dict(DEFAULT_RULES))

    def _config(self, tenant_id, strict=False):
        assert strict, "the dispatcher must tell a database hiccup apart from 'switched off'"
        if tenant_id in self.config_error:
            raise self.config_error[tenant_id]
        return self.config

    async def _start_call(self, *, caller_id, to_number, audio_url, call_row_id, **extra):
        self.extra[call_row_id] = extra  # e.g. {"max_seconds": 900}; empty when the dispatcher passed nothing
        if call_row_id in self.fail:
            raise self.fail[call_row_id]
        self.started.append(call_row_id)
        return f"req-{call_row_id}"

    def run(self, now=INSIDE):
        return asyncio.run(disp.dispatch_once(now))


def _piopiy_error(status=503, detail="boom"):
    err = piopiy_client.PiopiyError.__new__(piopiy_client.PiopiyError)
    err.status, err.detail = status, detail
    return err


def test_fills_only_the_free_slots(monkeypatch):
    calls = [_call("d1", status="dialing", n=1, dialed_at=INSIDE.isoformat()),
             _call("d2", cid=CAMP_B, status="dialing", n=2, dialed_at=INSIDE.isoformat()),
             *[_call(f"q{i}", n=10 + i) for i in range(5)]]
    w = World(monkeypatch, [_campaign(), _campaign(CAMP_B)], calls)
    assert w.run() == 2
    assert len(w.started) == 2
    assert sum(1 for r in w.db.tables[CALLS] if r["status"] == "dialing") == 4


def test_takes_turns_between_campaigns(monkeypatch):
    calls = [*[_call(f"a{i}", CAMP_A, n=i) for i in range(5)],
             *[_call(f"b{i}", CAMP_B, n=20 + i) for i in range(2)]]
    camps = [_campaign(CAMP_B, started="2026-11-30T12:05:00+00:00"), _campaign(CAMP_A)]
    w = World(monkeypatch, camps, calls)
    assert w.run() == 4
    assert w.started == ["a0", "b0", "a1", "b1"]


def test_outside_hours_starts_nothing_but_still_sweeps(monkeypatch):
    stuck = _call("s1", status="dialing", n=1, dialed_at=(OUTSIDE - timedelta(minutes=10)).isoformat())
    w = World(monkeypatch, [_campaign()], [stuck, _call("q1", n=2)])
    assert w.run(OUTSIDE) == 0
    assert w.started == []
    assert w.db.get(CALLS, "s1")["status"] == "done"
    assert w.db.get(CALLS, "q1")["status"] == "queued"


def test_dispatch_skips_tenant_outside_its_hours(monkeypatch):
    """19:00 IST: A (9-21) dials, B (10-18) does not. B is still swept and reviewed, just not dialed."""
    seven_pm = datetime(2026, 11, 30, 13, 30, tzinfo=timezone.utc)
    calls = [_call("a1", CAMP_A, TENANT, n=1), _call("b1", CAMP_B, OTHER, n=2)]
    w = World(monkeypatch, [_campaign(CAMP_A, TENANT), _campaign(CAMP_B, OTHER)], calls)
    w.rules[OTHER] = {**DEFAULT_RULES, "calling_start": "10:00", "calling_end": "18:00"}
    assert w.run(seven_pm) == 1
    assert w.started == ["a1"]
    assert w.db.get(CALLS, "b1")["status"] == "queued"
    assert w.db.get(CAMPAIGNS, CAMP_B)["status"] == "running"


def test_hours_off_tenant_still_never_dials_at_night(monkeypatch):
    # Bulk AI calls stay inside 9 am-9 pm even with the business's calling hours switched off.
    w = World(monkeypatch, [_campaign()], [_call("q1", n=1)])
    w.rules[TENANT] = {**DEFAULT_RULES, "calling_hours_on": False}
    assert w.run(OUTSIDE) == 0


def test_rules_are_read_once_per_tenant_per_pass(monkeypatch):
    w = World(monkeypatch, [_campaign(CAMP_A), _campaign(CAMP_B)],
              [*[_call(f"a{i}", CAMP_A, n=i) for i in range(3)], *[_call(f"b{i}", CAMP_B, n=20 + i) for i in range(3)]])
    w.run()
    assert w.rule_reads == [TENANT]


def test_scheduled_campaign_waits_for_its_own_tenants_hours(monkeypatch):
    seven_pm = datetime(2026, 11, 30, 13, 30, tzinfo=timezone.utc)
    due = "2026-11-30T12:00:00+00:00"
    camps = [_campaign(CAMP_A, TENANT, status="scheduled", scheduled_for=due),
             _campaign(CAMP_B, OTHER, status="scheduled", scheduled_for=due)]
    w = World(monkeypatch, camps, [_call("a1", CAMP_A, TENANT, n=1), _call("b1", CAMP_B, OTHER, n=2)])
    w.rules[OTHER] = {**DEFAULT_RULES, "calling_start": "10:00", "calling_end": "18:00"}
    w.run(seven_pm)
    assert w.db.get(CAMPAIGNS, CAMP_A)["status"] == "running"
    assert w.db.get(CAMPAIGNS, CAMP_B)["status"] == "scheduled"


def test_stuck_row_becomes_done_no_answer_no_report(monkeypatch):
    old = (INSIDE - timedelta(minutes=6)).isoformat()
    fresh = (INSIDE - timedelta(minutes=1)).isoformat()
    w = World(monkeypatch, [_campaign()], [_call("s1", status="dialing", n=1, dialed_at=old),
                                           _call("f1", status="dialing", n=2, dialed_at=fresh)])
    w.run()
    row = w.db.get(CALLS, "s1")
    assert (row["status"], row["result"], row["hangup_reason"]) == ("done", "no_answer", "no_report")
    assert row["ended_at"] == INSIDE.isoformat()
    assert w.db.get(CALLS, "f1")["status"] == "dialing"


def test_campaign_with_nothing_left_becomes_done(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("x1", status="done", n=1, result="interested")])
    w.run()
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert camp["status"] == "done"
    assert camp["finished_at"] == INSIDE.isoformat()


def test_switched_off_client_is_stopped_and_queue_cancelled(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q1", n=1), _call("q2", n=2),
                                           _call("x1", status="done", n=3, result="no_answer")], enabled=False)
    assert w.run() == 0
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert (camp["status"], camp["stop_reason"]) == ("stopped", "switched_off")
    assert camp["finished_at"] == INSIDE.isoformat()
    assert [w.db.get(CALLS, i)["status"] for i in ("q1", "q2")] == ["cancelled", "cancelled"]
    assert w.db.get(CALLS, "x1")["status"] == "done"
    assert w.started == []


def test_monthly_cap_stops_the_campaign(monkeypatch):
    answered = [_call(f"m{i}", status="done", n=i, result="interested", billed_seconds=9,
                      ended_at="2026-11-02T10:00:00+00:00") for i in range(2)]
    last_month = _call("old", status="done", n=9, result="interested", billed_seconds=9,
                       ended_at="2026-10-31T18:29:00+00:00")  # 11:59 pm IST on 31 Oct: not this month
    w = World(monkeypatch, [_campaign()], [*answered, last_month, _call("q1", n=5)], cap=2)
    assert w.run() == 0
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert (camp["status"], camp["stop_reason"]) == ("stopped", "monthly_cap")
    assert w.db.get(CALLS, "q1")["status"] == "cancelled"


def test_month_start_is_india_midnight(monkeypatch):
    first = _call("m1", status="done", n=1, result="interested", billed_seconds=9,
                  ended_at="2026-10-31T18:30:00+00:00")  # 12:00 am IST on 1 Nov: counts
    w = World(monkeypatch, [_campaign()], [first, _call("q1", n=5)], cap=1)
    w.run()
    assert w.db.get(CAMPAIGNS, CAMP_A)["stop_reason"] == "monthly_cap"


def test_a_refusal_about_one_number_marks_that_row_and_the_pass_continues(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0), _call("q1", n=1)])
    w.fail["q0"] = _piopiy_error(400)
    assert w.run() == 1
    bad = w.db.get(CALLS, "q0")
    assert (bad["status"], bad["result"], bad["hangup_reason"]) == ("done", "no_answer", "start_failed:400")
    assert bad["ended_at"] == INSIDE.isoformat()
    good = w.db.get(CALLS, "q1")
    assert (good["status"], good["piopiy_request_id"]) == ("dialing", "req-q1")
    assert good["dialed_at"] == INSIDE.isoformat()


@pytest.mark.parametrize("error", [
    _piopiy_error(0, "not_configured"), _piopiy_error(0, "unreachable"),
    _piopiy_error(401), _piopiy_error(403), _piopiy_error(429),
])
def test_piopiy_not_taking_calls_burns_nobody(monkeypatch, error):
    """Regression: a missing key or a busy account used to mark every person 'no answer' within
    minutes, though nobody was phoned. Now the person keeps their place and the pass ends."""
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0), _call("q1", n=1)])
    w.fail["q0"] = w.fail["q1"] = error
    assert w.run() == 0
    for rid in ("q0", "q1"):
        row = w.db.get(CALLS, rid)
        assert (row["status"], row["result"], row["dialed_at"]) == ("queued", None, None)
    assert w.db.get(CAMPAIGNS, CAMP_A)["status"] == "running"


@pytest.mark.parametrize("error,reason", [
    (_piopiy_error(503), "start_failed:503"), (_piopiy_error(0, "network"), "start_failed:0"),
    (RuntimeError("blew up"), "start_failed:error"),
])
def test_an_unclear_failure_closes_one_row_and_stops_the_pass(monkeypatch, error, reason):
    """A timeout or a 5xx: the call may have been placed, so this person is never retried by us,
    and the rest of the list is not burned while Piopiy is unwell."""
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0), _call("q1", n=1)])
    w.fail["q0"] = error
    assert w.run() == 0
    assert w.db.get(CALLS, "q0")["hangup_reason"] == reason
    assert w.db.get(CALLS, "q1")["status"] == "queued"


@pytest.mark.parametrize("flag", [{"do_not_call": True}, {"opted_out": True}, {"call_status": "dnc"}])
@pytest.mark.parametrize("stored", ["+919840000000", "919840000000", "9840000000"])
def test_someone_who_said_stop_after_the_list_was_made_is_not_phoned(monkeypatch, flag, stored):
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0), _call("q1", n=1)])
    w.db.tables["leads"] = [{"id": "L0", "tenant_id": TENANT, "phone": stored, "deleted_at": "2026-11-29", **flag},
                            {"id": "L1", "tenant_id": OTHER, "phone": "+919840000001", "do_not_call": True}]
    assert w.run() == 1
    assert w.started == ["q1"]  # the other client's do-not-call does not block OUR q1
    gone = w.db.get(CALLS, "q0")
    assert (gone["status"], gone["result"], gone["hangup_reason"]) == ("cancelled", None, "do_not_call")


def test_unreadable_settings_do_not_stop_a_running_campaign(monkeypatch):
    """Regression: one failed database read looked like 'switched off' and cancelled the whole queue."""
    from app.config_dynamic import SettingReadError
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0)])
    w.config_error[TENANT] = SettingReadError("db down")
    assert w.run() == 0
    assert w.db.get(CAMPAIGNS, CAMP_A)["status"] == "running"
    assert w.db.get(CALLS, "q0")["status"] == "queued"


def test_one_clients_trouble_does_not_stop_another_clients_calls(monkeypatch):
    camps = [_campaign(CAMP_B, tenant=OTHER), _campaign()]
    w = World(monkeypatch, camps, [_call("b0", CAMP_B, tenant=OTHER, n=0), _call("a0", n=1)])
    w.config_error[OTHER] = RuntimeError("boom")
    assert w.run() == 1
    assert w.started == ["a0"]


def test_a_placed_call_is_not_marked_failed_when_saving_its_id_fails(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0)])
    real_table = w.db.table

    def table(name):
        q = real_table(name)
        real_execute = q.execute

        def execute():
            if q.op == "update" and "piopiy_request_id" in q.payload:
                raise RuntimeError("db hiccup")
            return real_execute()
        q.execute = execute
        return q

    monkeypatch.setattr(w.db, "table", table)
    assert w.run() == 1
    assert (w.db.get(CALLS, "q0")["status"], w.db.get(CALLS, "q0")["result"]) == ("dialing", None)


def test_row_whose_claim_returns_nothing_is_skipped(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0), _call("q1", n=1)])
    real_table = w.db.table

    def table(name):
        q = real_table(name)
        real_execute = q.execute

        def execute():
            # someone else grabs q0 right before our claim lands
            if q.op == "update" and q.payload.get("status") == "dialing":
                w.db.get(CALLS, "q0")["status"] = "dialing"
            return real_execute()
        q.execute = execute
        return q

    monkeypatch.setattr(w.db, "table", table)
    assert w.run() == 1
    assert w.started == ["q1"]


def test_overlapping_pass_returns_zero(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0)])

    async def while_locked():
        async with disp._LOCK:
            return await disp.dispatch_once(INSIDE)

    assert asyncio.run(while_locked()) == 0
    assert w.started == []
    assert w.db.get(CALLS, "q0")["status"] == "queued"
    assert w.run() == 1  # the lock is released afterwards


def _meanwhile(monkeypatch, w, when, do):
    """Run `do()` right before the first query that matches `when(query)` reaches the database:
    that is what another server (or a client's click) doing something at the same instant looks like."""
    real_table, fired = w.db.table, []

    def table(name):
        q = real_table(name)
        real_execute = q.execute

        def execute():
            if not fired and when(q):
                fired.append(1)
                do()
            return real_execute()
        q.execute = execute
        return q

    monkeypatch.setattr(w.db, "table", table)


def test_a_second_server_filling_the_lines_makes_us_hand_the_row_back(monkeypatch):
    """During a deploy two servers run for a moment and each sees 4 free lines. After claiming a
    row we count again; over the limit means the row goes back in the queue and nobody is called."""
    theirs = [_call(f"o{i}", cid=CAMP_B, tenant=OTHER, n=40 + i) for i in range(4)]
    w = World(monkeypatch, [_campaign()], [*[_call(f"q{i}", n=i) for i in range(4)], *theirs])

    def other_server_dials():
        for r in theirs:
            w.db.get(CALLS, r["id"]).update(status="dialing", dialed_at=INSIDE.isoformat())

    _meanwhile(monkeypatch, w, lambda q: q.op == "update" and q.payload.get("status") == "dialing",
               other_server_dials)
    assert w.run() == 0
    assert w.started == []
    assert [w.db.get(CALLS, f"q{i}")["status"] for i in range(4)] == ["queued"] * 4
    assert w.db.get(CALLS, "q0")["dialed_at"] is None
    assert sum(1 for r in w.db.tables[CALLS] if r["status"] == "dialing") == 4


def test_a_client_stop_at_the_same_instant_is_not_overwritten(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0)], enabled=False)

    def client_stops():
        w.db.get(CAMPAIGNS, CAMP_A).update(status="stopped", stop_reason="client", finished_at="t-client")

    _meanwhile(monkeypatch, w, lambda q: q.table == CAMPAIGNS and q.op == "update", client_stops)
    w.run()
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert (camp["stop_reason"], camp["finished_at"]) == ("client", "t-client")


def test_finishing_does_not_overwrite_a_stop(monkeypatch):
    done_row = _call("x0", status="done", n=0, result="no_answer")
    w = World(monkeypatch, [_campaign()], [done_row])

    def client_stops():
        w.db.get(CAMPAIGNS, CAMP_A).update(status="stopped", stop_reason="client")

    _meanwhile(monkeypatch, w, lambda q: q.table == CAMPAIGNS and q.op == "update", client_stops)
    w.run()
    assert w.db.get(CAMPAIGNS, CAMP_A)["status"] == "stopped"


def test_no_running_campaign_means_no_line_count(monkeypatch):
    """Most minutes nothing is running: the pass must stay at two cheap questions to the database."""
    w = World(monkeypatch, [_campaign(status="done")], [])
    asked = []
    real_table = w.db.table
    monkeypatch.setattr(w.db, "table", lambda name: (asked.append(name), real_table(name))[1])
    assert w.run() == 0
    assert asked == [CALLS, CAMPAIGNS]


# ---- live connect (migration 360): a call joined to a telecaller uses a second Piopiy line ----

def _joined(rid, n, status="ringing", minutes_ago=1, **over):
    """A call whose person pressed 1 and whose telecaller's mobile is ringing / talking."""
    return _call(rid, status="dialing", n=n, connect_status=status, digits="1",
                 dialed_at=(INSIDE - timedelta(minutes=minutes_ago)).isoformat(), **over)


def test_a_call_joined_to_a_telecaller_counts_as_two_lines(monkeypatch):
    """3 calls dialing, Ravi's is joined to Lakshmi: 3 + 1 = 4 lines in use, so nothing new starts."""
    calls = [_joined("d1", 1, "answered"), _call("d2", status="dialing", n=2, dialed_at=INSIDE.isoformat()),
             _call("d3", status="dialing", n=3, dialed_at=INSIDE.isoformat()), _call("q1", n=10)]
    w = World(monkeypatch, [_campaign()], calls)
    assert w.run() == 0
    assert w.started == []
    assert w.db.get(CALLS, "q1")["status"] == "queued"


def test_a_missed_or_empty_connect_status_costs_one_line(monkeypatch):
    calls = [_joined("d1", 1, "missed"), _joined("d2", 2, "none_free"),
             _call("d3", status="dialing", n=3, dialed_at=INSIDE.isoformat()), _call("q1", n=10)]
    w = World(monkeypatch, [_campaign()], calls)
    assert w.run() == 1  # 3 lines in use, one free
    assert w.started == ["q1"]


def test_free_lines_shrink_by_the_joined_calls(monkeypatch):
    """2 dialing, one joined = 3 lines: only 1 of the 3 queued rows starts."""
    calls = [_joined("d1", 1), _call("d2", status="dialing", n=2, dialed_at=INSIDE.isoformat()),
             *[_call(f"q{i}", n=10 + i) for i in range(3)]]
    w = World(monkeypatch, [_campaign()], calls)
    assert w.run() == 1


def test_recount_after_claim_also_counts_joined_calls(monkeypatch):
    """2 dialing + our claim = 3 lines. Before the re-count both of the others join a telecaller (+2 = 5):
    over 4, so our row goes back to the queue."""
    calls = [_call("d1", status="dialing", n=1, dialed_at=INSIDE.isoformat()),
             _call("d2", status="dialing", n=2, dialed_at=INSIDE.isoformat()),
             _call("q1", n=10)]
    w = World(monkeypatch, [_campaign()], calls)

    def two_get_joined():
        for rid in ("d1", "d2"):
            w.db.get(CALLS, rid)["connect_status"] = "ringing"

    _meanwhile(monkeypatch, w, lambda q: q.op == "update" and q.payload.get("status") == "dialing",
               two_get_joined)
    assert w.run() == 0
    assert w.started == []
    assert w.db.get(CALLS, "q1")["status"] == "queued"


def test_a_joined_call_survives_the_five_minute_sweep(monkeypatch):
    """Ravi has talked to Lakshmi for 10 minutes: not swept. At 21 minutes: swept."""
    w = World(monkeypatch, [_campaign()], [_joined("j1", 1, "answered", minutes_ago=10)])
    w.run()
    assert w.db.get(CALLS, "j1")["status"] == "dialing"
    w = World(monkeypatch, [_campaign()], [_joined("j1", 1, "answered", minutes_ago=21)])
    w.run()
    row = w.db.get(CALLS, "j1")
    assert (row["status"], row["result"], row["hangup_reason"]) == ("done", "interested", "no_report")
    assert w.callbacks == []   # they talked: no call-back


def test_other_stuck_rows_keep_the_five_minute_rule(monkeypatch):
    calls = [_joined("m1", 1, "missed", minutes_ago=6), _joined("n1", 2, "none_free", minutes_ago=6),
             _call("p1", status="dialing", n=3, dialed_at=(INSIDE - timedelta(minutes=6)).isoformat())]
    w = World(monkeypatch, [_campaign()], calls)
    w.run()
    assert [w.db.get(CALLS, r)["status"] for r in ("m1", "n1", "p1")] == ["done"] * 3


def test_connect_campaign_passes_the_longer_call_cap(monkeypatch):
    w = World(monkeypatch, [_campaign(on_interested="connect")], [_call("q1", n=1)])
    assert w.run() == 1
    assert w.extra["q1"] == {"max_seconds": 900}


def test_callback_or_old_campaign_keeps_the_default_cap(monkeypatch):
    w = World(monkeypatch, [_campaign(on_interested="callback"), _campaign(CAMP_B)],  # CAMP_B: no key at all
             [_call("a1", CAMP_A, n=1), _call("b1", CAMP_B, n=2)])
    assert w.run() == 2
    assert w.extra == {"a1": {"max_seconds": 180}, "b1": {"max_seconds": 180}}  # the 3-minute default, said out loud


# ---- a lost report must not lose someone who pressed 1 ----
# The key press reached us, so we KNOW the person answered and wants a call. If the call report never
# comes, the sweep used to close them as "no answer": no call-back, no conversation, gone.
@pytest.mark.parametrize("connect_status,minutes_ago,ends_as", [
    (None, 6, None),              # call-back campaign: Ravi pressed 1, the report was lost
    ("none_free", 6, "none_free"),  # no telecaller was free
    ("missed", 6, "missed"),      # Lakshmi did not pick up
    ("ringing", 21, "missed"),    # neither report ever came
])
def test_swept_call_whose_person_pressed_1_is_interested_and_gets_a_call_back(monkeypatch, connect_status, minutes_ago, ends_as):
    row = _call("p1", status="dialing", n=1, digits="1", connect_status=connect_status,
                dialed_at=(INSIDE - timedelta(minutes=minutes_ago)).isoformat())
    w = World(monkeypatch, [_campaign()], [row])
    w.run()
    got = w.db.get(CALLS, "p1")
    assert (got["status"], got["result"], got["hangup_reason"]) == ("done", "interested", "no_report")
    assert got["connect_status"] == ends_as
    assert w.callbacks == ["p1"]


def test_swept_call_with_another_key_or_none_stays_no_answer(monkeypatch):
    old = (INSIDE - timedelta(minutes=6)).isoformat()
    w = World(monkeypatch, [_campaign()], [_call("k2", status="dialing", n=1, digits="2", dialed_at=old),
                                           _call("k0", status="dialing", n=2, dialed_at=old)])
    w.run()
    assert [w.db.get(CALLS, r)["result"] for r in ("k2", "k0")] == ["no_answer", "no_answer"]
    assert w.callbacks == []


def test_a_report_landing_during_the_sweep_wins_and_no_call_back_is_made(monkeypatch):
    row = _call("p1", status="dialing", n=1, digits="1", dialed_at=(INSIDE - timedelta(minutes=6)).isoformat())
    w = World(monkeypatch, [_campaign()], [row])
    real_table = w.db.table

    def table(name):
        q = real_table(name)
        real_execute = q.execute

        def execute():
            if q.op == "update" and q.payload.get("hangup_reason") == "no_report":
                w.db.get(CALLS, "p1").update({"status": "done", "result": "interested"})  # the real report got there first
            return real_execute()
        q.execute = execute
        return q

    monkeypatch.setattr(w.db, "table", table)
    w.run()
    assert w.callbacks == [] and w.db.get(CALLS, "p1")["hangup_reason"] is None


# ---- scheduled campaigns start on time (migration 361) ----
# Example: "Pongal offer" is scheduled for Monday 10:00 IST (04:30 UTC). The 09:59 pass leaves it; the 10:00 pass starts it.
PONGAL_AT = datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc)


def _scheduled(cid=CAMP_A, at=PONGAL_AT, **over):
    return _campaign(cid, status="scheduled", started=None, scheduled_for=at.isoformat(), **over)


def test_a_scheduled_campaign_starts_when_its_time_comes_and_its_people_are_called(monkeypatch):
    w = World(monkeypatch, [_scheduled()], [_call("q0", n=0), _call("q1", n=1)])
    assert w.run(PONGAL_AT - timedelta(minutes=1)) == 0           # 09:59: not yet
    assert w.db.get(CAMPAIGNS, CAMP_A)["status"] == "scheduled"
    assert w.run(PONGAL_AT) == 2                                   # 10:00: exactly on time counts
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert (camp["status"], camp["started_at"]) == ("running", PONGAL_AT.isoformat())
    assert w.started == ["q0", "q1"]


def test_a_scheduled_campaign_waits_for_calling_hours(monkeypatch):
    late = datetime(2026, 12, 7, 17, 0, tzinfo=timezone.utc)       # 10:30 pm IST, scheduled for 10:00 IST
    w = World(monkeypatch, [_scheduled()], [_call("q0", n=0)])
    assert w.run(late) == 0
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert (camp["status"], camp["started_at"]) == ("scheduled", None)
    assert w.run(late + timedelta(hours=11)) == 1                  # next morning, inside hours: it starts
    assert w.db.get(CAMPAIGNS, CAMP_A)["status"] == "running"


def test_two_passes_cannot_both_start_a_scheduled_campaign(monkeypatch):
    """Another server (or a Stop) changed the campaign between our read and our update: our update matches nothing."""
    w = World(monkeypatch, [_scheduled()], [_call("q0", n=0)])
    real_table = w.db.table

    def table(name):
        query = real_table(name)
        real_update = query.update

        def update(payload):
            if name == CAMPAIGNS and payload.get("status") == "running":
                w.db.get(CAMPAIGNS, CAMP_A)["status"] = "stopped"   # the client pressed Stop at this instant
            return real_update(payload)
        query.update = update
        return query

    monkeypatch.setattr(w.db, "table", table)
    assert w.run(PONGAL_AT) == 0
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert (camp["status"], camp["started_at"]) == ("stopped", None)
    assert w.started == []


def test_a_scheduled_campaign_of_a_switched_off_client_is_handled_by_the_usual_checks(monkeypatch):
    w = World(monkeypatch, [_scheduled()], [_call("q0", n=0)], enabled=False)
    assert w.run(PONGAL_AT) == 0
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert (camp["status"], camp["stop_reason"]) == ("stopped", "switched_off")
    assert w.started == []


# ---- the health row: "calls are not going out because of a broken setting" ----
# Example: the token breaks at 10:00 -> the first failed pass writes blocked_since 10:00; the 10:01 and 10:02 passes
# keep 10:00; fixed at 10:20 -> the first call that goes out clears it.
def _health(blocked_since=None, reason=None):
    return [{"id": 1, "blocked_since": blocked_since, "reason": reason, "updated_at": None}]


def _with_health(monkeypatch, calls, **health):
    w = World(monkeypatch, [_campaign()], calls)
    w.db.tables[HEALTH] = _health(**health)
    return w


@pytest.mark.parametrize("error,reason", [
    (_piopiy_error(0, "not_configured"), "not_configured"), (_piopiy_error(401), "http_401"),
    (_piopiy_error(403), "http_403"),
])
def test_a_broken_setting_is_written_to_the_health_row(monkeypatch, error, reason):
    w = _with_health(monkeypatch, [_call("q0", n=0), _call("q1", n=1)])
    w.fail["q0"] = error
    assert w.run() == 0
    row = w.db.get(HEALTH, 1)
    assert (row["blocked_since"], row["reason"], row["updated_at"]) == (INSIDE.isoformat(), reason, INSIDE.isoformat())


def test_the_first_time_blocked_is_kept_by_later_failed_passes(monkeypatch):
    w = _with_health(monkeypatch, [_call("q0", n=0)])
    w.fail["q0"] = _piopiy_error(0, "not_configured")
    w.run(INSIDE)
    w.fail["q0"] = _piopiy_error(401)
    w.run(INSIDE + timedelta(minutes=1))
    row = w.db.get(HEALTH, 1)
    assert row["blocked_since"] == INSIDE.isoformat()
    assert (row["reason"], row["updated_at"]) == ("http_401", (INSIDE + timedelta(minutes=1)).isoformat())


@pytest.mark.parametrize("error", [_piopiy_error(0, "unreachable"), _piopiy_error(429), _piopiy_error(503),
                                   _piopiy_error(400)])
def test_passing_trouble_does_not_touch_the_health_row(monkeypatch, error):
    w = _with_health(monkeypatch, [_call("q0", n=0), _call("q1", n=1)])
    w.fail["q0"] = w.fail["q1"] = error
    w.run()
    assert w.db.get(HEALTH, 1)["blocked_since"] is None


def test_a_call_that_goes_out_clears_the_health_row(monkeypatch):
    w = _with_health(monkeypatch, [_call("q0", n=0)], blocked_since="2026-11-30T04:30:00+00:00", reason="http_401")
    assert w.run() == 1
    row = w.db.get(HEALTH, 1)
    assert (row["blocked_since"], row["reason"], row["updated_at"]) == (None, None, INSIDE.isoformat())


def test_a_healthy_pass_reads_the_health_row_once_and_never_writes_it(monkeypatch):
    w = _with_health(monkeypatch, [_call(f"q{i}", n=i) for i in range(3)])
    seen = []
    real_table = w.db.table

    def table(name):
        query = real_table(name)
        if name == HEALTH:
            seen.append(query)
            real_update = query.update
            query.update = lambda payload: (seen.append("WRITE"), real_update(payload))[1]
        return query

    monkeypatch.setattr(w.db, "table", table)
    assert w.run() == 3
    assert len(seen) == 1 and "WRITE" not in seen


def test_trouble_with_the_health_row_never_breaks_the_pass(monkeypatch, caplog):
    w = _with_health(monkeypatch, [_call("q0", n=0), _call("q1", n=1)], blocked_since="2026-11-30T04:30:00+00:00")
    real_table = w.db.table

    def table(name):
        if name == HEALTH:
            raise RuntimeError("db said +919840000000")
        return real_table(name)

    monkeypatch.setattr(w.db, "table", table)
    assert w.run() == 2                                   # success path: read fails, calls still go out
    w.fail["q0"] = _piopiy_error(0, "not_configured")
    w.db.get(CALLS, "q0").update(status="queued", dialed_at=None)
    assert w.run() == 0                                   # failure path: write fails, the person still goes back
    assert w.db.get(CALLS, "q0")["status"] == "queued"
    assert "919840000000" not in caplog.text and "RuntimeError" in caplog.text


# ---- per-person values travel with the call ----
def test_the_rows_contact_values_are_passed_to_piopiy(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q0", n=0, contact_values={"city": "Madurai"}), _call("q1", n=1)])
    assert w.run() == 2
    assert w.extra["q0"] == {"values": {"city": "Madurai"}, "max_seconds": 180}
    assert w.extra["q1"] == {"max_seconds": 180}          # no values are sent for a row without values


# ---- Piopiy said "ended" but the report never came (migration 361: live events) ----
# The live event proves the call is over, so there is no reason to hold the line for the full 5 minutes.
def _ended(minutes_ago):
    return {"live_status": "ended", "live_ended_at": (INSIDE - timedelta(minutes=minutes_ago)).isoformat()}


def test_a_call_that_ended_three_minutes_ago_with_no_report_is_closed_early(monkeypatch):
    dialed = (INSIDE - timedelta(minutes=4)).isoformat()          # younger than the 5-minute rule
    w = World(monkeypatch, [_campaign()], [_call("e1", status="dialing", n=1, dialed_at=dialed, **_ended(3)),
                                           _call("e2", status="dialing", n=2, dialed_at=dialed, **_ended(1)),
                                           _call("e3", status="dialing", n=3, dialed_at=dialed, live_status="answered")])
    w.run()
    got = w.db.get(CALLS, "e1")
    assert (got["status"], got["result"], got["hangup_reason"]) == ("done", "no_answer", "no_report")
    assert w.db.get(CALLS, "e2")["status"] == "dialing"           # ended one minute ago: the report may still come
    assert w.db.get(CALLS, "e3")["status"] == "dialing"           # still talking


def test_an_ended_joined_call_keeps_its_talk_and_makes_no_call_back(monkeypatch):
    row = _call("j1", status="dialing", n=1, digits="1", connect_status="answered",
                dialed_at=(INSIDE - timedelta(minutes=8)).isoformat(), **_ended(3))
    w = World(monkeypatch, [_campaign()], [row])
    w.run()
    got = w.db.get(CALLS, "j1")
    assert (got["status"], got["result"], got["connect_status"]) == ("done", "interested", "answered")
    assert w.callbacks == []


@pytest.mark.parametrize("over", [
    {"dialed_at": (INSIDE - timedelta(minutes=6)).isoformat()},                 # the old 5-minute rule
    {"dialed_at": (INSIDE - timedelta(minutes=4)).isoformat(), **_ended(3)},    # the new "ended" rule
])
def test_a_swept_call_uses_the_campaigns_own_keys(monkeypatch, over):
    """"Press 2 to be called later": Meena pressed 2, the report was lost. She still gets her call-back."""
    campaign = _campaign(key_actions={"2": "callback", "9": "stop"})
    w = World(monkeypatch, [campaign], [_call("m2", status="dialing", n=1, digits="2", **over),
                                        _call("a9", status="dialing", n=2, digits="9", **over)])
    w.run()
    assert (w.db.get(CALLS, "m2")["result"], w.db.get(CALLS, "a9")["result"]) == ("interested", "no_answer")
    assert w.callbacks == ["m2"]


def test_a_swept_key_never_borrows_another_clients_campaign_settings(monkeypatch):
    other = _campaign(cid=CAMP_B, tenant="other-tenant", key_actions={"2": "callback"})
    row = _call("x2", cid=CAMP_B, status="dialing", n=1, digits="2", dialed_at=(INSIDE - timedelta(minutes=6)).isoformat())
    w = World(monkeypatch, [_campaign(), other], [row])              # the row says TENANT, the campaign another client
    w.run()
    assert w.db.get(CALLS, "x2")["result"] == "no_answer" and w.callbacks == []


def test_a_swept_stop_key_still_blocks_the_person(monkeypatch):
    """Meena pressed 9 (stop), the do-not-call write was lost and the report never came. The sweep is the last
    chance to honour it. Ravi pressed 9 on a campaign where 9 means nothing: he is not blocked."""
    old = (INSIDE - timedelta(minutes=6)).isoformat()
    w = World(monkeypatch, [_campaign(key_actions={"9": "stop"}), _campaign(CAMP_B)],
              [_call("s1", status="dialing", n=1, digits="9", dialed_at=old),
               _call("s2", status="dialing", n=2, digits="9", dialed_at=old, cid=CAMP_B)])
    w.run()
    assert w.db.get(CALLS, "s1")["result"] == "no_answer" and w.db.get(CALLS, "s2")["status"] == "done"
    assert w.blocked == ["s1"] and w.callbacks == []


# The reason the results card shows while a running campaign's calls are held (worked out on read).
EVENING_9_16 = datetime(2026, 12, 2, 15, 46, tzinfo=timezone.utc)   # 9:16 pm IST, when Myphone sat waiting


def test_after_9_pm_the_reason_is_the_clock_with_the_resume_time(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q1")])
    assert disp.waiting_reason(w.db, TENANT, False, EVENING_9_16) == {
        "reason": "after_hours", "resumes_at": "2026-12-03T09:00:00+05:30"}


def test_all_lines_in_use_by_anyone_reads_as_lines_busy(monkeypatch):
    calls = [_call(f"d{i}", cid=CAMP_B, tenant=OTHER, status="dialing", n=i) for i in range(4)] + [_call("q1", n=9)]
    w = World(monkeypatch, [_campaign()], calls)
    assert disp.waiting_reason(w.db, TENANT, False, INSIDE) == {"reason": "lines_busy", "resumes_at": None}


def test_waiting_reason_resumes_at_the_tenants_own_start(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q1")])
    w.rules[TENANT] = {**DEFAULT_RULES, "calling_start": "10:00", "calling_end": "18:00"}
    assert disp.waiting_reason(w.db, TENANT, False, EVENING_9_16) == {
        "reason": "after_hours", "resumes_at": "2026-12-03T10:00:00+05:30"}


def test_a_broken_setting_reads_as_our_side(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q1")])
    assert disp.waiting_reason(w.db, TENANT, True, INSIDE) == {"reason": "our_side", "resumes_at": None}


def test_nothing_holding_calls_means_no_reason(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("d1", status="dialing"), _call("q1", n=1)])
    assert disp.waiting_reason(w.db, TENANT, False, INSIDE) is None


def test_an_unreadable_line_count_is_not_shown_as_busy(monkeypatch):
    w = World(monkeypatch, [_campaign()], [_call("q1")])
    monkeypatch.setattr(disp, "_in_flight", lambda _db: (_ for _ in ()).throw(RuntimeError("db down")))
    assert disp.waiting_reason(w.db, TENANT, False, INSIDE) is None


def test_numbers_added_while_finishing_reopen_the_campaign(monkeypatch):
    """"+ Add numbers" inserts a queued row after this pass counted 0 left but before it marks the campaign
    done: the new person must still be called, so the campaign goes back to running."""
    w = World(monkeypatch, [_campaign()], [_call("x0", status="done", n=0, result="no_answer")])

    def client_adds():
        w.db.tables[CALLS].append(_call("new1", n=1))

    _meanwhile(monkeypatch, w, lambda q: q.table == CAMPAIGNS and q.op == "update", client_adds)
    w.run()
    camp = w.db.get(CAMPAIGNS, CAMP_A)
    assert (camp["status"], camp["finished_at"]) == ("running", None)
