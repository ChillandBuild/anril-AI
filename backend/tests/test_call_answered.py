"""One "answered" rule (phone talk time first) and the Operator Console dialer's day view."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import operator
from app.services import call_wrapup as cw
from tests.fake_supabase import FakeSupabase


def row(secs=None, tap=None, status=None):
    return {"duration_seconds": secs, "manual_status": tap, "status": status}


@pytest.mark.parametrize("log, answered", [
    (row(secs=40), True),                                    # talk time, never tapped
    (row(secs=40, tap="not_picked"), True),                  # the phone wins over the tap
    (row(secs=0, tap="connected"), False),                   # the phone says nobody talked
    (row(tap="connected"), True),                            # no talk time record: trust the tap
    (row(tap="connected", status="completed"), True),        # cloud record without seconds
    (row(tap="connected", status="no_answer"), False),       # cloud says missed
    (row(status="completed"), False),
    (row(), False),                                          # just dialled
    (row(secs=45, status="no_answer"), False),               # a missed call never counts
    # SIM call the phone has not synced: the length was typed on the form, so the tap decides.
    ({**row(secs=0, tap="connected"), "provider": "sim_basic", "call_sid": None}, True),
    ({**row(secs=60, tap="not_picked"), "provider": "sim_basic", "call_sid": None}, False),
    ({**row(secs=0, tap="connected"), "provider": "sim_basic", "call_sid": "p1"}, False),
])
def test_is_answered(log, answered):
    assert cw.is_answered(log) is answered


def test_connect_rate_is_answered_over_all_calls():
    assert cw.connect_rate([row(secs=60), row(secs=0, tap="busy"), row()]) == 0.3333
    assert cw.connect_rate([]) == 0.0


# 22 Dec 2026, 10:00 IST
NOW = datetime(2026, 12, 22, 4, 30, tzinfo=timezone.utc)


def _db():
    db = FakeSupabase()
    db.add("tenants", id="t1")

    def call(n, at, **extra):
        base = {"id": f"c{n:05d}", "tenant_id": "t1", "created_at": at, "duration_seconds": 0, "manual_status": None,
                "outcome": None, "notes": None, "next_action_at": None, "status": "completed",
                "leads": {"name": "Ravi", "phone": "919000000001"}, "callers": {"name": "Kaviya"}}
        db.add("call_logs", **{**base, **extra})

    return db, call


def _get(db, **kwargs):
    with patch.object(operator, "get_supabase", return_value=db), \
         patch("app.services.call_dialer.now_utc", return_value=NOW):
        return operator.client_dashboard_telecalling(tenant_id="t1", section="dialer", _admin={}, **kwargs)


def test_day_edges_are_indian_midnight():
    db, call = _db()
    call(1, "2026-12-20T18:29:59+00:00")   # 20 Dec 23:59 IST
    call(2, "2026-12-20T18:30:00+00:00")   # 21 Dec 00:00 IST
    call(3, "2026-12-21T18:29:59+00:00")   # 21 Dec 23:59 IST
    call(4, "2026-12-21T18:30:00+00:00")   # 22 Dec 00:00 IST
    out = _get(db, from_date="2026-12-21", to_date="2026-12-21")
    assert [c["id"] for c in out["recent_calls"]] == ["c00003", "c00002"]
    assert "calls_today" not in out
    today = _get(db)
    assert [c["id"] for c in today["recent_calls"]] == ["c00004"]
    assert today["calls_today"] == 1 and today["from_date"] == today["to_date"] == "2026-12-22"


def test_summary_counts_the_whole_range_not_the_page():
    db, call = _db()
    start = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
    for n in range(1205):
        call(n, (start + timedelta(seconds=n)).isoformat(), duration_seconds=130 if n < 5 else (20 if n < 600 else 0),
             manual_status="connected" if n < 600 else None)
    out = _get(db, from_date="2026-12-21", to_date="2026-12-21", page=2)
    assert out["summary"] == {"total": 1205, "answered": 600, "connect_rate": 49.8, "two_min_plus": 5, "no_result": 605}
    assert out["page"] == 2 and out["page_size"] == 100 and len(out["recent_calls"]) == 100
    assert out["recent_calls"][0]["id"] == "c01104"
    assert len(_get(db, from_date="2026-12-21", to_date="2026-12-21", page=13)["recent_calls"]) == 5


def test_row_has_what_the_report_needs():
    db, call = _db()
    call(1, "2026-12-21T05:00:00+00:00", duration_seconds=75, manual_status="connected", outcome="call_later",
         notes="after salary", next_action_at="2026-12-23T05:00:00+00:00")
    call(2, "2026-12-21T04:00:00+00:00", manual_status="not_picked", leads=None, callers=None)
    first, second = _get(db, from_date="2026-12-21", to_date="2026-12-21")["recent_calls"]
    assert first == {
        "id": "c00001", "created_at": "2026-12-21T05:00:00+00:00", "lead_id": None, "lead_name": "Ravi",
        "lead_phone": "919000000001", "caller_name": "Kaviya", "talk_seconds": 75, "answered": True,
        "result": "Call later (customer asked)", "note": "after salary",
        "callback_at": "2026-12-23T05:00:00+00:00",
    }
    assert (second["lead_name"], second["answered"], second["result"]) == (None, False, "Not picked")


def test_other_tenants_calls_stay_out():
    db, call = _db()
    call(1, "2026-12-22T03:00:00+00:00", tenant_id="t2")
    assert _get(db)["summary"]["total"] == 0


@pytest.mark.parametrize("dates", [
    {"from_date": "2026-12-21"},
    {"from_date": "21-12-2026", "to_date": "2026-12-21"},
    {"from_date": "2026-12-21", "to_date": "2026-12-20"},
    {"from_date": "2026-09-01", "to_date": "2026-12-21"},
])
def test_bad_dates_are_refused(dates):
    db, _ = _db()
    with pytest.raises(HTTPException) as err:
        _get(db, **dates)
    assert err.value.status_code == 400


def test_typed_length_on_an_unsynced_sim_call_is_not_talk_time():
    db, call = _db()
    call(1, "2026-12-22T03:00:00+00:00", provider="sim_basic", call_sid=None,
         duration_seconds=180, manual_status="not_picked")
    call(2, "2026-12-22T03:01:00+00:00", provider="sim_basic", call_sid="p2", duration_seconds=180)
    out = _get(db)
    assert out["summary"]["answered"] == 1 and out["summary"]["two_min_plus"] == 1
    assert [c["talk_seconds"] for c in out["recent_calls"]] == [180, None]
