"""Bulk Calls live connect: which telecaller's mobile rings when someone presses 1.

7:00 pm IST = 13:30 UTC. Shift is the default 9-19 unless a test says otherwise.
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import assignment  # noqa: E402
from app.services import voice_campaign_connect as vcc  # noqa: E402
from app.services.voice_campaign_common import CALLS  # noqa: E402

TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
NOON_IST = datetime(2026, 11, 30, 6, 30, tzinfo=timezone.utc)   # 12:00 pm IST
LATE_IST = datetime(2026, 11, 30, 14, 30, tzinfo=timezone.utc)  # 8:00 pm IST


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, rows):
        self.rows, self.filters = rows, []

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def in_(self, col, vals):
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def execute(self):
        return _Result([dict(r) for r in self.rows if all(f(r) for f in self.filters)])


class FakeDB:
    def __init__(self, phones=None, bulk_calls=None):
        self.phones = phones or {}
        self.bulk_calls = bulk_calls or []
        self.queries = []

    def table(self, name):
        self.queries.append(name)
        if name == "callers":
            return _Query([{"id": k, "phone": v, "tenant_id": TENANT} for k, v in self.phones.items()])
        assert name == CALLS
        return _Query(self.bulk_calls)


def _caller(cid, name, status="active", **over):
    return {"id": cid, "name": name, "status": status, "shift_start_hour": None, "shift_end_hour": None, **over}


def _world(monkeypatch, pool, phones, *, on_call=(), open_leads=None, bulk_calls=None, cfg=None):
    db = FakeDB(phones=phones, bulk_calls=bulk_calls)
    monkeypatch.setattr(assignment, "eligible_callers", lambda _db, _t: list(pool))
    monkeypatch.setattr(assignment, "get_telecalling_config",
                        lambda _t, _db=None: cfg or {"shift_mode": "common", "shift_start_hour": 9, "shift_end_hour": 19})
    monkeypatch.setattr(assignment, "is_caller_on_call", lambda _db, cid, _t: cid in on_call)
    monkeypatch.setattr(assignment, "_open_lead_count", lambda _db, _t, cid: (open_leads or {}).get(cid, 0))
    return db


def test_free_telecaller_is_returned_with_a_normalized_phone(monkeypatch):
    db = _world(monkeypatch, [_caller("c1", "Lakshmi", user_id="user-lakshmi")], {"c1": "+91 98400 11223"})
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST) == {
        "id": "c1", "name": "Lakshmi", "phone": "919840011223", "user_id": "user-lakshmi"}  # login: for the bell alert


def test_telecaller_on_break_is_not_picked(monkeypatch):
    pool = [_caller("c1", "Priya", status="break"), _caller("c2", "Arun", status="logged_out")]
    db = _world(monkeypatch, pool, {"c1": "9840011223", "c2": "9840011224"})
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST) is None


def test_telecaller_outside_their_shift_is_not_picked(monkeypatch):
    db = _world(monkeypatch, [_caller("c1", "Lakshmi")], {"c1": "9840011223"})
    assert vcc.pick_free_telecaller(db, TENANT, now=LATE_IST) is None  # 8 pm, shift ends at 7 pm


def test_invalid_phone_is_not_picked_and_not_counted(monkeypatch):
    pool = [_caller("c1", "Lakshmi"), _caller("c2", "Priya"), _caller("c3", "Arun")]
    db = _world(monkeypatch, pool, {"c1": "abc", "c2": "044 2345 6789", "c3": None})
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST) is None
    assert vcc.count_ready_telecallers(db, TENANT, now=NOON_IST) == {
        "with_mobile": 0, "free_now": 0, "free_names": []}


def test_telecaller_on_a_dashboard_call_is_not_picked(monkeypatch):
    db = _world(monkeypatch, [_caller("c1", "Lakshmi")], {"c1": "9840011223"}, on_call={"c1"})
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST) is None


def test_telecaller_live_on_another_bulk_call_is_not_picked(monkeypatch):
    live = [{"tenant_id": TENANT, "status": "dialing", "connect_status": "answered", "connect_caller_id": "c1"}]
    db = _world(monkeypatch, [_caller("c1", "Lakshmi"), _caller("c2", "Priya")],
                {"c1": "9840011223", "c2": "9840011224"}, bulk_calls=live)
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST)["id"] == "c2"


def test_finished_or_missed_bulk_calls_do_not_block(monkeypatch):
    old = [{"tenant_id": TENANT, "status": "done", "connect_status": "answered", "connect_caller_id": "c1"},
           {"tenant_id": TENANT, "status": "dialing", "connect_status": "missed", "connect_caller_id": "c1"},
           {"tenant_id": "other", "status": "dialing", "connect_status": "ringing", "connect_caller_id": "c1"}]
    db = _world(monkeypatch, [_caller("c1", "Lakshmi")], {"c1": "9840011223"}, bulk_calls=old)
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST)["id"] == "c1"


def test_preferred_telecaller_wins_when_free(monkeypatch):
    pool = [_caller("c1", "Lakshmi"), _caller("c2", "Priya")]
    db = _world(monkeypatch, pool, {"c1": "9840011223", "c2": "9840011224"}, open_leads={"c1": 0, "c2": 9})
    assert vcc.pick_free_telecaller(db, TENANT, prefer_caller_id="c2", now=NOON_IST)["id"] == "c2"


def test_preferred_telecaller_is_ignored_when_busy(monkeypatch):
    pool = [_caller("c1", "Lakshmi"), _caller("c2", "Priya")]
    db = _world(monkeypatch, pool, {"c1": "9840011223", "c2": "9840011224"}, on_call={"c2"})
    assert vcc.pick_free_telecaller(db, TENANT, prefer_caller_id="c2", now=NOON_IST)["id"] == "c1"


def test_fewest_open_leads_wins_and_ties_keep_pool_order(monkeypatch):
    pool = [_caller("c1", "Lakshmi"), _caller("c2", "Priya"), _caller("c3", "Arun")]
    phones = {"c1": "9840011223", "c2": "9840011224", "c3": "9840011225"}
    db = _world(monkeypatch, pool, phones, open_leads={"c1": 5, "c2": 2, "c3": 2})
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST)["id"] == "c2"


def test_empty_pool_gives_none_and_zeros(monkeypatch):
    db = _world(monkeypatch, [], {})
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST) is None
    assert vcc.count_ready_telecallers(db, TENANT, now=NOON_IST) == {
        "with_mobile": 0, "free_now": 0, "free_names": []}
    assert db.queries == []  # nothing to look up


def test_counts_split_with_mobile_from_free_and_cap_names_at_three(monkeypatch):
    pool = [_caller(f"c{i}", f"T{i}") for i in range(1, 5)] + [_caller("c5", "Busy"), _caller("c6", "Break", "break")]
    phones = {f"c{i}": f"98400112{i:02d}" for i in range(1, 7)}
    db = _world(monkeypatch, pool, phones, on_call={"c5"})
    assert vcc.count_ready_telecallers(db, TENANT, now=NOON_IST) == {
        "with_mobile": 6, "free_now": 4, "free_names": ["T1", "T2", "T3"]}


def test_a_telecaller_another_call_just_took_is_skipped(monkeypatch):
    # Lakshmi has fewer open leads, so she is first choice; Meena's call took her a blink ago.
    pool = [_caller("c1", "Lakshmi"), _caller("c2", "Priya")]
    db = _world(monkeypatch, pool, {"c1": "9840011223", "c2": "9840011224"}, open_leads={"c1": 1, "c2": 5})
    assert vcc.pick_free_telecaller(db, TENANT, now=NOON_IST)["name"] == "Lakshmi"
    assert vcc.pick_free_telecaller(db, TENANT, exclude={"c1"}, now=NOON_IST)["name"] == "Priya"
    assert vcc.pick_free_telecaller(db, TENANT, exclude={"c1", "c2"}, now=NOON_IST) is None
    assert vcc.pick_free_telecaller(db, TENANT, prefer_caller_id="c1", exclude={"c1"}, now=NOON_IST)["name"] == "Priya"
