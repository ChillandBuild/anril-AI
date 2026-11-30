from unittest.mock import MagicMock, patch


def _lead(**kw):
    return {"id": "lead-1", **kw}


def test_old_step_ignores_booked_and_lost():
    from app.services.reengagement_service import should_skip_for_stops
    lead = _lead(booked_at="2026-11-01T00:00:00Z", lost_at="2026-11-02T00:00:00Z")
    assert should_skip_for_stops({"id": "s"}, lead) is False
    assert should_skip_for_stops({"stop_on_booked": False, "stop_on_lost": False}, lead) is False
    assert should_skip_for_stops({"stop_on_booked": None, "stop_on_lost": None}, lead) is False


def test_stop_on_booked_skips_booked_lead():
    from app.services.reengagement_service import should_skip_for_stops
    step = {"stop_on_booked": True, "stop_on_lost": False}
    assert should_skip_for_stops(step, _lead(booked_at="2026-11-01T00:00:00Z")) is True
    assert should_skip_for_stops(step, _lead(booked_at=None)) is False
    assert should_skip_for_stops(step, _lead(lost_at="2026-11-01T00:00:00Z")) is False


def test_stop_on_lost_skips_lost_lead():
    from app.services.reengagement_service import should_skip_for_stops
    step = {"stop_on_booked": False, "stop_on_lost": True}
    assert should_skip_for_stops(step, _lead(lost_at="2026-11-01T00:00:00Z")) is True
    assert should_skip_for_stops(step, _lead(lost_at=None)) is False
    assert should_skip_for_stops(step, _lead(booked_at="2026-11-01T00:00:00Z")) is False


def _fake_db(captured):
    db = MagicMock()
    t = MagicMock()

    def _insert(row):
        captured["insert"] = row
        r = MagicMock()
        r.execute.return_value.data = [row]
        return r

    def _update(row):
        captured["update"] = row
        q = MagicMock()
        q.eq.return_value = q
        q.execute.return_value.data = [row]
        return q

    t.insert.side_effect = _insert
    t.update.side_effect = _update
    db.table.return_value = t
    return db


def test_route_saves_stop_flags():
    from app.routes import reengagement as r
    ctx = {"tenant_id": "t1"}
    cap = {}
    with patch.object(r, "get_supabase", return_value=_fake_db(cap)), \
         patch.object(r, "_validate_step_fields", return_value=None):
        r.create_step(r.ReengagementStepCreate(
            type="broadcast", broadcast_id="b1", delay_hours=24, target_segments=["A"], message_type="freeform",
            message_content="hi", stop_on_booked=True, stop_on_lost=True), ctx)
        assert cap["insert"]["stop_on_booked"] is True and cap["insert"]["stop_on_lost"] is True
        cap.clear()
        r.create_step(r.ReengagementStepCreate(
            type="broadcast", broadcast_id="b1", delay_hours=24, target_segments=["A"], message_type="freeform",
            message_content="hi"), ctx)
        assert cap["insert"]["stop_on_booked"] is False and cap["insert"]["stop_on_lost"] is False
        cap.clear()
        r.update_step("s1", r.ReengagementStepUpdate(
            delay_hours=24, target_segments=["A"], message_type="freeform",
            message_content="hi", stop_on_booked=True), ctx)
        assert cap["update"]["stop_on_booked"] is True
        assert "stop_on_lost" not in cap["update"]  # left out = keep what is saved


def test_stop_on_booked_also_stops_came_or_paid_lead():
    from app.services.reengagement_service import should_skip_for_stops
    on = {"stop_on_booked": True}
    off = {"stop_on_booked": False}
    assert should_skip_for_stops(on, _lead(converted_at="2026-11-01T00:00:00Z")) is True
    assert should_skip_for_stops(off, _lead(converted_at="2026-11-01T00:00:00Z")) is False
    assert should_skip_for_stops({}, _lead(converted_at="2026-11-01T00:00:00Z")) is False
    assert should_skip_for_stops(on, _lead(converted_at=None, booked_at=None)) is False


async def _run_hour_step(step_flag, lead_kw):
    from datetime import datetime, timezone
    from unittest.mock import patch
    from app.services import reengagement_service as svc
    from tests.fake_supabase import FakeSupabase
    now = datetime(2026, 11, 23, 6, 30, tzinfo=timezone.utc)
    db = FakeSupabase()
    db.add("reengagement_steps", tenant_id="t1", type="broadcast", broadcast_id="b1", delay_hours=2,
           target_segments=["Hot"], message_type="template", template_name="promo", stop_on_booked=step_flag)
    lead = db.add("leads", tenant_id="t1", name="L", phone="9100", segment="Hot",
                  last_inbound_at="2026-11-20T00:00:00+00:00", **lead_kw)
    db.add("broadcast_recipients", tenant_id="t1", broadcast_id="b1", lead_id=lead["id"], send_status="sent",
           created_at="2026-11-20T00:00:00+00:00")
    seen = []

    async def fake_send(_db, _t, lead, _step):
        seen.append(lead["name"])
        return True

    with patch.object(svc, "get_supabase", return_value=db), patch.object(svc, "utcnow", return_value=now), \
         patch.object(svc, "_send_reengagement", new=fake_send), \
         patch.object(svc, "_already_processed_lead_ids", return_value=set(), create=True):
        await svc.process_due_reengagements()
    return seen


import pytest


@pytest.mark.asyncio
async def test_hour_step_with_flag_on_does_not_send_to_booked_or_paid_lead():
    assert await _run_hour_step(True, {"converted_at": "2026-11-21T00:00:00+00:00"}) == []
    assert await _run_hour_step(True, {"booked_at": "2026-11-21T00:00:00+00:00"}) == []
    assert await _run_hour_step(True, {}) == ["L"]
