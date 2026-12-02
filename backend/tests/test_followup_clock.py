"""Shared follow-up clock / reasons module (services/followup_clock.py)."""
from datetime import datetime, timedelta, timezone

from app.services import followup_clock as fc
from tests.fake_supabase import FakeSupabase

T0 = datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc)
T1 = T0 + timedelta(hours=3)
TEN = "t1"


def test_clock_start_three_modes():
    a, b = T0, T1
    # last_reply
    assert fc.clock_start("last_reply", a, b) == a
    assert fc.clock_start("last_reply", a, None) == a
    assert fc.clock_start("last_reply", None, b) is None
    assert fc.clock_start("last_reply", None, None) is None
    # our_last: only if t_in empty or before t_out
    assert fc.clock_start("our_last", a, b) == b
    assert fc.clock_start("our_last", b, a) is None
    assert fc.clock_start("our_last", None, b) == b
    assert fc.clock_start("our_last", a, None) is None
    assert fc.clock_start("our_last", None, None) is None
    # both: later of those present
    assert fc.clock_start("both", a, b) == b
    assert fc.clock_start("both", b, a) == b
    assert fc.clock_start("both", a, None) == a
    assert fc.clock_start("both", None, b) == b
    assert fc.clock_start("both", None, None) is None


def test_our_last_ignores_followup_messages_and_uses_broadcast_reach():
    db = FakeSupabase()
    db.add("messages", tenant_id=TEN, lead_id="L1", direction="outbound", reply_source="ai",
           created_at="2026-12-01T06:00:00+00:00")
    db.add("messages", tenant_id=TEN, lead_id="L1", direction="outbound", reply_source="reengagement",
           created_at="2026-12-01T09:00:00+00:00")
    db.add("messages", tenant_id=TEN, lead_id="L1", direction="inbound", reply_source=None,
           created_at="2026-12-01T10:00:00+00:00")
    db.add("broadcast_recipients", tenant_id=TEN, lead_id="L1", send_status="sent",
           created_at="2026-12-01T07:00:00+00:00")
    db.add("broadcast_recipients", tenant_id=TEN, lead_id="L2", send_status="sent",
           created_at="2026-12-01T05:00:00+00:00")
    db.add("broadcast_recipients", tenant_id=TEN, lead_id="L2", send_status="failed",
           created_at="2026-12-01T08:00:00+00:00")
    db.add("messages", tenant_id=TEN, lead_id="L3", direction="outbound", reply_source=None,
           created_at="2026-12-01T04:00:00+00:00")
    out = fc.our_last_message_at(db, TEN, ["L1", "L2", "L3"])
    assert out["L1"] == datetime(2026, 12, 1, 7, 0, tzinfo=timezone.utc)
    assert out["L2"] == datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc)
    assert out["L3"] == datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)
    since = datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc)
    out2 = fc.our_last_message_at(db, TEN, ["L1", "L2", "L3"], since=since)
    assert set(out2) == {"L1"}
    assert fc.leads_messaged_since(db, TEN, since) == {"L1"}


def test_lead_form_ids():
    db = FakeSupabase()
    db.add("meta_form_leads", tenant_id=TEN, lead_id="L1", form_id="F1")
    db.add("meta_form_leads", tenant_id=TEN, lead_id="L1", form_id="F2")
    db.add("meta_form_leads", tenant_id="other", lead_id="L1", form_id="F9")
    assert fc.lead_form_ids(db, TEN, ["L1", "L2"]) == {"L1": {"F1", "F2"}}


def test_form_matches_only_filters_instant_forms():
    fu = {"target_form_ids": ["F1"]}
    assert fc.form_matches(fu, "instant_forms", {"F1", "F2"}) is True
    assert fc.form_matches(fu, "instant_forms", {"F2"}) is False
    assert fc.form_matches(fu, "instant_forms", set()) is False
    assert fc.form_matches(fu, "justdial", set()) is True
    assert fc.form_matches({"target_form_ids": []}, "instant_forms", set()) is True
    assert fc.form_matches({}, "instant_forms", set()) is True


def test_stop_reason_ignores_purchases_before_the_round():
    cyc = T0
    before = (T0 - timedelta(days=1)).isoformat()
    after = (T0 + timedelta(days=1)).isoformat()
    fu = {"stop_on_booked": True, "stop_on_lost": True}
    assert fc.stop_reason(fu, {"booked_at": before}, cyc, False) is None
    assert fc.stop_reason(fu, {"booked_at": after}, cyc, False) == "bought"
    assert fc.stop_reason(fu, {"converted_at": after}, cyc, False) == "bought"
    assert fc.stop_reason(fu, {"lost_at": before}, cyc, False) is None
    assert fc.stop_reason(fu, {"lost_at": after}, cyc, False) == "lost"
    assert fc.stop_reason({"stop_on_booked": False}, {"booked_at": after}, cyc, False) is None
    assert fc.stop_reason({"stop_on_booked": False}, {"converted_at": after}, cyc, True) == "bought"
    assert fc.stop_reason({"stop_on_booked": False}, {"booked_at": after}, cyc, True) is None
    assert fc.stop_reason({"stop_on_lost": False}, {"lost_at": after}, cyc, False) is None


def _key(step=0, cyc="2026-12-01T06:30:00+00:00"):
    return {"tenant_id": TEN, "followup_id": "F", "lead_id": "L", "cycle_at": cyc, "step_index": step}


def test_record_wait_updates_only_on_reason_change():
    db = FakeSupabase()
    t = "lead_reply_followup_sends"
    fc.record_wait(db, t, _key(), "team", T0)
    rows = db.rows(t)
    assert len(rows) == 1
    assert rows[0]["status"] == "waiting" and rows[0]["reason_code"] == "team"
    stamp = rows[0]["updated_at"]
    fc.record_wait(db, t, _key(), "team", T1)          # same reason: untouched
    assert db.rows(t)[0]["updated_at"] == stamp
    fc.record_wait(db, t, _key(), "daily_cap", T1)     # changed: updated in place
    rows = db.rows(t)
    assert len(rows) == 1 and rows[0]["reason_code"] == "daily_cap" and rows[0]["updated_at"] != stamp
    # a non-waiting row is never touched; existing row found by parsed timestamp
    db.rows(t)[0]["status"] = "sent"
    fc.record_wait(db, t, _key(cyc="2026-12-01T06:30:00Z"), "team", T1)
    rows = db.rows(t)
    assert len(rows) == 1 and rows[0]["status"] == "sent" and rows[0]["reason_code"] == "daily_cap"


def test_record_wait_extra_columns():
    db = FakeSupabase()
    t = "campaign_followup_sends"
    fc.record_wait(db, t, _key(), "no_sender", T0, extra={"what": "template", "day_step": False})
    r = db.rows(t)[0]
    assert r["what"] == "template" and r["tenant_id"] == TEN and r["step_index"] == 0


def test_resolve_row_turns_waiting_into_sent_with_new_created_at():
    db = FakeSupabase()
    t = "campaign_followup_sends"
    fc.record_wait(db, t, _key(), "team", T0)
    row = {"status": "sent", "reason_code": None, "what": "template", "created_at": T1.isoformat()}
    fc.resolve_row(db, t, _key(cyc="2026-12-01T06:30:00Z"), row)
    rows = db.rows(t)
    assert len(rows) == 1
    assert rows[0]["status"] == "sent" and rows[0]["created_at"] == T1.isoformat()
    assert rows[0]["what"] == "template"
    # no waiting row: inserts
    fc.resolve_row(db, t, _key(step=1), {"status": "failed", "created_at": T1.isoformat()})
    assert len(db.rows(t)) == 2
    # already final row: left alone (duplicate = already written)
    fc.resolve_row(db, t, _key(), {"status": "failed", "created_at": T1.isoformat()})
    assert len(db.rows(t)) == 2
    assert [r for r in db.rows(t) if r["step_index"] == 0][0]["status"] == "sent"


def test_reason_words_cover_every_code():
    expected = {
        "team": "Your team has taken over this chat",
        "intake": "A booking or payment is in progress",
        "daily_cap": "Daily limit reached today",
        "day_step": "Already got a day-later follow-up today; goes tomorrow",
        "no_sender": "No WhatsApp number free right now",
        "template": "The template isn't approved yet",
        "opted_out": "Opted out",
        "blocked": "Blocked",
        "no_phone": "No phone number",
        "unreachable": "Number not on WhatsApp",
        "bought": "Bought after this follow-up started",
        "lost": "Marked Lost after this follow-up started",
        "expired": "Waited over 2 days, dropped (the rest of this round is dropped too)",
        "superseded": "A newer message started this follow-up over",
        "skipped_window": "They hadn't written in 24 hours and there's no backup template",
    }
    for code, words in expected.items():
        assert fc.reason_words(code) == words
    assert fc.reason_words("ai_off", channel="Meta Ads") == "AI replies are off for Meta Ads"
    assert fc.reason_words("taken", name="X") == "X is following up this lead"
    assert fc.reason_words("replied").startswith("They replied")
    assert fc.reason_words("mystery") == ""
    assert fc.BLOCK_CODES["whatsapp undeliverable"] == "unreachable"
