"""Journey definitions: validation, versions, list (docs/plans/journeys-engine-step-1.md, section C)."""
from unittest.mock import patch

import pytest

from app.services import journeys as j
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"


@pytest.fixture
def db():
    d = FakeSupabase()
    d.add("booking_services", id="11111111-1111-1111-1111-111111111111", tenant_id=T, name="Facial")
    d.add("booking_services", id="22222222-2222-2222-2222-222222222222", tenant_id=OTHER, name="Theirs")
    return d


@pytest.fixture(autouse=True)
def _approved():
    with patch.object(j, "template_status",
                      side_effect=lambda db, tenant_id, name: "APPROVED" if name in ("thanks", "come_back") else "PENDING"):
        yield


def step(**kw):
    s = {"delay_minutes": 60, "message_type": "text", "message_content": "Thank you for coming!",
         "fallback_template_name": "thanks"}
    s.update(kw)
    return s


def payload(**kw):
    p = {"name": "After the visit", "trigger": "booking_came", "steps": [step()]}
    p.update(kw)
    return p


def test_valid_journey_is_cleaned(db):
    out = j.validate(db, T, payload(name="  After the visit  ", trigger_filter={
        "service_ids": ["11111111-1111-1111-1111-111111111111"]},
        steps=[step(message_content="  Thanks!  ", skip_if_sent={"template_name": "feedback_ask", "hours": 48}),
               step(delay_minutes=180 * 24 * 60, message_type="template", template_name="come_back",
                    can_wait=True)]))
    assert out["name"] == "After the visit"
    assert out["trigger_filter"] == {"service_ids": ["11111111-1111-1111-1111-111111111111"]}
    assert out["stop_on_reply"] is False and out["stop_on_booked"] is True and out["enabled"] is False
    first, second = out["steps"]
    assert first["message_content"] == "Thanks!" and first["can_wait"] is True
    assert first["skip_if_sent"] == {"template_name": "feedback_ask", "hours": 48}
    assert second["template_name"] == "come_back" and second["message_content"] is None
    assert second["template_variables"] == [] and second["skip_if_sent"] is None


@pytest.mark.parametrize("bad,words", [
    (payload(trigger="fee_paid"), "start"),
    (payload(name="   "), "name"),
    (payload(name="x" * 81), "name"),
    (payload(steps=[]), "at least one step"),
    (payload(steps=[step()] * 6), "up to 5 steps"),
    (payload(steps=[step(delay_minutes=400 * 24 * 60 + 1)]), "400 days"),
    (payload(steps=[step(delay_minutes=-1)]), "400 days"),
    (payload(steps=[step(message_type="voice")]), "your text, a template or a call"),
    (payload(steps=[step(message_type="ai")]), "your text, a template or a call"),
    (payload(steps=[step(message_content="  ")]), "needs a message"),
    (payload(steps=[step(message_type="template", template_name="")]), "approved template"),
    (payload(steps=[step(message_type="template", template_name="draft_one")]), "approved template"),
    (payload(steps=[step(fallback_template_name="draft_one")]), "backup"),
    (payload(steps=[step(fallback_template_name="")]), "backup template"),
    (payload(steps=[step(skip_if_sent={"template_name": "", "hours": 48})]), "template"),
    (payload(steps=[step(skip_if_sent={"template_name": "feedback_ask", "hours": 0})]), "hours"),
    (payload(trigger_filter={"service_ids": ["22222222-2222-2222-2222-222222222222"]}), "your own services"),
    (payload(trigger_filter={"service_ids": ["not-a-uuid"]}), "your own services"),
])
def test_rejects_bad_journeys_in_plain_words(db, bad, words):
    with pytest.raises(j.JourneyError) as e:
        j.validate(db, T, bad)
    assert words in str(e.value)


def test_rejects_unknown_trigger(db):
    with pytest.raises(j.JourneyError):
        j.validate(db, T, payload(trigger="anniversary"))


def test_rejects_zero_or_six_steps(db):
    for steps in ([], [step()] * 6):
        with pytest.raises(j.JourneyError):
            j.validate(db, T, payload(steps=steps))


def test_rejects_wait_over_400_days(db):
    with pytest.raises(j.JourneyError):
        j.validate(db, T, payload(steps=[step(delay_minutes=400 * 24 * 60 + 1)]))
    assert j.validate(db, T, payload(steps=[step(delay_minutes=400 * 24 * 60)]))


def test_template_step_needs_template_name(db):
    with pytest.raises(j.JourneyError):
        j.validate(db, T, payload(steps=[step(message_type="template")]))


def test_create_starts_off_and_names_are_unique_per_business(db):
    row = j.create_journey(db, T, payload(enabled=True), user_id="u1")
    assert row["enabled"] is True and row["version"] == 1 and row["tenant_id"] == T
    with pytest.raises(j.JourneyError) as e:
        j.create_journey(db, T, payload(), user_id="u1")
    assert "already" in str(e.value)
    assert j.create_journey(db, OTHER, payload(), user_id="u2")["tenant_id"] == OTHER
    assert j.create_journey(db, T, payload(name="Second"), user_id="u1")["enabled"] is False


def test_changing_steps_bumps_version_renaming_does_not(db):
    row = j.create_journey(db, T, payload(), user_id="u1")
    renamed = j.update_journey(db, T, row["id"], payload(name="Renamed"))
    assert renamed["version"] == 1 and renamed["name"] == "Renamed"
    changed = j.update_journey(db, T, row["id"], payload(name="Renamed", steps=[step(delay_minutes=120)]))
    assert changed["version"] == 2


def test_other_business_journey_is_not_found(db):
    row = j.create_journey(db, T, payload(), user_id="u1")
    for call in (lambda: j.get_journey(db, OTHER, row["id"]),
                 lambda: j.update_journey(db, OTHER, row["id"], payload()),
                 lambda: j.delete_journey(db, OTHER, row["id"])):
        with pytest.raises(j.JourneyNotFound):
            call()
    assert j.get_journey(db, T, row["id"])["id"] == row["id"]


def test_list_shows_only_this_business_with_customers_in_it_now(db):
    a = j.create_journey(db, T, payload(), user_id="u1")
    j.create_journey(db, OTHER, payload(), user_id="u2")
    db.add("journey_runs", tenant_id=T, journey_id=a["id"], lead_id="l1", status="running", test_phone=None)
    db.add("journey_runs", tenant_id=T, journey_id=a["id"], lead_id="l2", status="finished", test_phone=None)
    db.add("journey_runs", tenant_id=T, journey_id=a["id"], lead_id=None, status="running", test_phone="9198")
    rows = j.list_journeys(db, T)
    assert [r["id"] for r in rows] == [a["id"]] and rows[0]["in_it_now"] == 1


def test_delete_removes_it(db):
    row = j.create_journey(db, T, payload(), user_id="u1")
    j.delete_journey(db, T, row["id"])
    assert j.list_journeys(db, T) == []


def test_migration_lets_chat_rows_say_journey():
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "supabase/migrations/408_journeys.sql").read_text(encoding="utf-8")
    assert "messages_reply_source_check" in sql and "'journey'" in sql
    undo = (Path(__file__).resolve().parents[1] / "supabase/migrations/undo/408_journeys_undo.sql").read_text(encoding="utf-8")
    assert "messages_reply_source_check" in undo


# ── more starts (docs/plans/journeys-more-starts.md, D1) ─────────

@pytest.mark.parametrize("trigger", ["booking_paid", "order_paid", "order_delivered", "order_date_moved",
                                     "item_asked", "cart_left", "birthday"])
def test_new_starts_are_accepted(db, trigger):
    assert j.validate(db, T, payload(trigger=trigger))["trigger"] == trigger


def test_services_only_for_booking_starts(db):
    service = {"service_ids": ["11111111-1111-1111-1111-111111111111"]}
    assert j.validate(db, T, payload(trigger="booking_paid", trigger_filter=service))["trigger_filter"] == service
    with pytest.raises(j.JourneyError, match="booking starts"):
        j.validate(db, T, payload(trigger="order_paid", trigger_filter=service))


@pytest.mark.parametrize("trigger,default", [
    ("order_paid", True), ("order_delivered", True), ("item_asked", True), ("cart_left", True),
    ("booking_came", False), ("booking_paid", False), ("birthday", False), ("order_date_moved", False)])
def test_stop_on_ordered_defaults_per_start(db, trigger, default):
    assert j.validate(db, T, payload(trigger=trigger))["stop_on_ordered"] is default
    assert j.validate(db, T, payload(trigger=trigger, stop_on_ordered=not default))["stop_on_ordered"] is (not default)


def test_call_step_needs_no_message_and_never_waits(db):
    [s] = j.validate(db, T, payload(steps=[{"delay_minutes": 0, "message_type": "call", "note": "  Ask about the fit  ",
                                            "can_wait": True}]))["steps"]
    assert s["message_type"] == "call" and s["note"] == "Ask about the fit" and s["can_wait"] is False
    assert s["message_content"] is None and s["template_name"] is None and s["fallback_template_name"] is None


def test_call_note_is_capped(db):
    with pytest.raises(j.JourneyError, match="200"):
        j.validate(db, T, payload(steps=[{"delay_minutes": 0, "message_type": "call", "note": "x" * 201}]))


# ── the ready-made journeys of 2026-12-22 (frontend journeysLogic.ts PRESETS) ────

DAY = 24 * 60
_template = dict(message_type="template", template_name="come_back", message_content=None, fallback_template_name=None)


@pytest.mark.parametrize("ready_made", [
    dict(name="Next-day check-in", trigger="booking_came", stop_on_booked=False,
         steps=[step(delay_minutes=DAY, skip_if_sent={"template_name": "feedback_ask", "hours": 24})]),
    dict(name="Next visit reminder", trigger="next_visit_due", stop_on_booked=True, steps=[step(delay_minutes=0, **_template)]),
    dict(name="Aftercare tips", trigger="booking_came", stop_on_booked=False, steps=[step(delay_minutes=180)]),
    dict(name="6-month recall", trigger="booking_came", stop_on_booked=True, steps=[step(delay_minutes=180 * DAY, **_template)]),
    dict(name="Exchange window", trigger="order_delivered", stop_on_booked=False, stop_on_ordered=False,
         steps=[step(delay_minutes=5 * DAY, **_template)]),
], ids=lambda p: p["name"])
def test_each_ready_made_journey_is_accepted_and_keeps_its_stops(db, ready_made):
    out = j.validate(db, T, payload(**ready_made))
    assert (out["trigger"], out["stop_on_booked"], out["stop_on_ordered"]) == (
        ready_made["trigger"], ready_made["stop_on_booked"], False)
    assert out["steps"][0]["delay_minutes"] == ready_made["steps"][0]["delay_minutes"]


def test_next_visit_can_be_limited_to_services(db):
    service = {"service_ids": ["11111111-1111-1111-1111-111111111111"]}
    assert j.validate(db, T, payload(trigger="next_visit_due", trigger_filter=service))["trigger_filter"] == service
