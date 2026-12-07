"""Campaign follow-ups (migration 358): round planning, the engine, and how it holds leads from Lead Reply.
Design: docs/superpowers/specs/2026-12-01-campaign-followups-design.md"""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import campaign_followups as cf
from app.services import lead_reply_followups as lr
from app.services import lead_sources
from app.services import reengagement_service as reng
from tests.fake_supabase import FakeSupabase

T = "t1"
NOW = datetime(2026, 12, 1, 6, 30, tzinfo=timezone.utc)   # Tuesday 12:00 IST
S = NOW - timedelta(hours=3)                               # 09:00 IST: when the broadcast went out
H = timedelta(hours=1)
M = timedelta(minutes=1)
D = timedelta(days=1)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def _step(minutes, kind="template", **kw):
    return {"delay_minutes": minutes, "message_type": kind,
            "message_content": kw.get("message_content", "Did you see our offer?" if kind == "text" else None),
            "template_name": kw.get("template_name", "promo" if kind == "template" else None),
            "template_variables": [], "fallback_template_name": kw.get("fallback_template_name"),
            "fallback_template_variables": []}


def _fu_dict(steps, clock="our_last", after="hand_back", enabled_at=S - D):
    return {"id": "f1", "steps": steps, "clock": clock, "after_done": after, "enabled_at": iso(enabled_at)}


def _row(k, cycle, at, status="sent"):
    return {"step_index": k, "cycle_at": iso(cycle), "created_at": iso(at), "status": status}


# ── Task 3: pure round planning ──────────────────────────────────────────────────────────────────

def test_step_one_due_its_wait_after_the_clock():
    r = cf.plan_round(_fu_dict([_step(60), _step(120)]), S, None, [], S + 30 * M)
    assert r.next_index == 0 and r.due_at == S + 60 * M and r.live and r.cycle_at == S


def test_next_step_waits_from_the_step_before():
    t = S + 70 * M
    r = cf.plan_round(_fu_dict([_step(60), _step(120)]), S, None, [_row(0, S, t)], S + 2 * H)
    assert r.next_index == 1 and r.due_at == t + 120 * M and r.live


def test_all_steps_handled_is_finished():
    t1, t2 = S + 61 * M, S + 3 * H
    r = cf.plan_round(_fu_dict([_step(60), _step(120)]), S, None, [_row(0, S, t1), _row(1, S, t2)], S + 4 * H)
    assert r.next_index is None and not r.live and r.ended_at == t2


def test_old_broadcast_round_does_not_count():
    fu = _fu_dict([_step(60)], enabled_at=NOW)
    assert cf.plan_round(fu, NOW - 10 * D, None, [], NOW) is None


def test_round_due_shortly_before_switch_on_counts():
    fu = _fu_dict([_step(60)], enabled_at=NOW)
    r = cf.plan_round(fu, NOW - D, None, [], NOW)
    assert r.live and r.due_at == NOW - D + H and r.due_at < NOW


def test_expired_round_lets_go():
    fu = _fu_dict([_step(60)], enabled_at=NOW - 10 * D)
    r = cf.plan_round(fu, NOW - 3 * D - H, None, [], NOW)
    assert not r.live and r.due_at == NOW - 3 * D and r.ended_at == r.due_at + lr.SLACK


def test_new_reply_starts_a_new_round_with_restart():
    fu = _fu_dict([_step(60)], clock="last_reply", after="restart")
    r = cf.plan_round(fu, S, S + 5 * H, [_row(0, S, S + H)], NOW)
    assert r.cycle_at == S + 5 * H and r.next_index == 0 and r.live


def test_hand_back_never_starts_a_second_round():
    fu = _fu_dict([_step(60)], clock="last_reply", after="hand_back")
    assert cf.plan_round(fu, S, S + 5 * H, [_row(0, S, S + H)], NOW) is None


def test_a_round_that_only_skipped_does_not_use_up_hand_back():
    fu = _fu_dict([_step(60, "text")], clock="last_reply", after="hand_back")
    r = cf.plan_round(fu, S, S + 5 * H, [_row(0, S, S + H, status="skipped_window")], NOW)
    assert r.cycle_at == S + 5 * H and r.next_index == 0 and r.live


def test_hand_back_moved_to_a_newer_broadcast_starts_fresh():
    fu = _fu_dict([_step(60)], clock="last_reply", after="hand_back")
    old_round = S - 5 * D
    r = cf.plan_round(fu, S, S + H, [_row(0, old_round, old_round + H)], NOW)
    assert r.live and r.cycle_at == S + H


def test_horizon_is_every_wait_plus_a_slack_per_step():
    assert cf.horizon([_step(60), _step(120)]) == timedelta(minutes=180) + lr.SLACK * 3


# ── Task 4: the run ──────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def db():
    lead_sources._PLATFORM.clear()
    cf._HOLDS.clear()
    lr._UNLOGGED.clear()
    return FakeSupabase()


@pytest.fixture
def settings():
    return {}


@pytest.fixture
def sends():
    m = MagicMock()
    m.template = AsyncMock(return_value="wamid.t")
    m.whatsapp = AsyncMock(return_value="wamid.w")
    m.nudge = AsyncMock(return_value="Still keen on the offer?")
    m.meter = MagicMock()
    yield m


@pytest.fixture(autouse=True)
def _patched(sends, settings):
    with patch.object(lr, "utcnow", return_value=NOW), \
         patch.object(lr, "ai_replies_allowed", return_value=True), \
         patch.object(lr, "get_setting", side_effect=lambda key, fallback=None, tenant_id=None: settings.get(key, fallback)), \
         patch.object(reng, "send_followup_template", new=sends.template), \
         patch("app.services.ai_reply.send_whatsapp", new=sends.whatsapp), \
         patch("app.services.ai_reply.generate_silence_nudge", new=sends.nudge), \
         patch("app.services.ai_reply.get_last_send_error", return_value="(#131026) Message undeliverable"), \
         patch("app.services.entitlements.check_quota", return_value=True), \
         patch("app.services.entitlements.meter", new=sends.meter):
        yield


def _broadcast(db, lead_ids, sent_at=S, bid="b1", tenant=T):
    db.add("scheduled_broadcasts", id=bid, tenant_id=tenant, template_name="promo", status="done", fire_at=iso(sent_at))
    for lid in lead_ids:
        db.add("broadcast_recipients", tenant_id=tenant, broadcast_id=bid, lead_id=lid, send_status="sent",
               created_at=iso(sent_at))


def _lead(db, wrote=None, tenant=T, **kw):
    row = dict(tenant_id=tenant, name="Asha", phone="919800000001", segment="C", source="upload",
               last_inbound_at=iso(wrote) if wrote else None, created_at=iso(S - D),
               opted_out=False, whatsapp_undeliverable=False, ai_enabled=True)
    row.update(kw)
    return db.add("leads", **row)


def _fu(db, steps, bid="b1", clock="our_last", after="hand_back", enabled_at=S - D, created=S - D, **kw):
    row = dict(tenant_id=T, name="Chase", enabled=True, enabled_at=iso(enabled_at), created_at=iso(created),
               broadcast_id=bid, clock=clock, after_done=after, target_segments=["A", "B", "C"],
               target_sources=[], target_group_id=None, stop_on_booked=True, stop_on_lost=True, steps=steps)
    row.update(kw)
    return db.add("campaign_followups", **row)


async def run(db, now=NOW):
    cf._HOLDS.clear()
    with patch.object(lr, "utcnow", return_value=now):
        return await cf.process_due(db)


def rows(db):
    return db.rows("campaign_followup_sends")


@pytest.mark.asyncio
async def test_our_last_sends_step_one_its_wait_after_the_broadcast(db, sends):
    lead = _lead(db)                               # never replied
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(600)])
    assert await run(db, S + 599 * M) == 0
    assert await run(db, S + 600 * M) == 1
    sends.template.assert_awaited_once()
    assert rows(db)[0]["cycle_at"] == iso(S) and rows(db)[0]["status"] == "sent"


@pytest.mark.asyncio
async def test_last_reply_clock_waits_from_the_reply_and_restarts_on_a_new_one(db, sends):
    lead = _lead(db, wrote=S + 2 * H)
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60, "text")], clock="last_reply", after="restart")
    assert await run(db, S + 2 * H + 59 * M) == 0
    assert await run(db, S + 3 * H) == 1
    sends.whatsapp.assert_awaited_once()
    db.rows("leads")[0]["last_inbound_at"] = iso(S + 5 * H)      # she writes again
    assert await run(db, S + 5 * H + 30 * M) == 0
    assert await run(db, S + 6 * H) == 1
    assert [r["cycle_at"] for r in rows(db)] == [iso(S + 2 * H), iso(S + 5 * H)]


@pytest.mark.asyncio
async def test_non_replier_gets_backup_or_skipped_window_row(db, sends):
    a = _lead(db)
    b = _lead(db, phone="919800000002")
    _broadcast(db, [a["id"]], bid="b1")
    _broadcast(db, [b["id"]], bid="b2")
    _fu(db, [_step(60, "text", fallback_template_name="nudge")], bid="b1", created=S - D)
    _fu(db, [_step(60, "text")], bid="b2", created=S - D + M)
    assert await run(db, S + 2 * H) == 1
    by_lead = {r["lead_id"]: r for r in rows(db)}
    assert by_lead[a["id"]]["status"] == "sent_fallback" and by_lead[a["id"]]["what"] == "nudge"
    assert by_lead[b["id"]]["status"] == "skipped_window"
    sends.whatsapp.assert_not_awaited()


@pytest.mark.asyncio
async def test_older_follow_up_keeps_a_lead_mid_ladder(db, sends):
    lead = _lead(db)
    _broadcast(db, [lead["id"]], bid="b1", sent_at=S)
    _broadcast(db, [lead["id"]], bid="b2", sent_at=S - 20 * D)
    old = _fu(db, [_step(60), _step(300)], bid="b1", created=S - D)
    _fu(db, [_step(60)], bid="b2", created=NOW - H, enabled_at=NOW - H)   # newer, on an old broadcast
    assert await run(db, S + 2 * H) == 1
    assert await run(db, S + 2 * H + 300 * M) == 1
    assert [r["followup_id"] for r in rows(db) if r["status"] == "sent"] == [old["id"], old["id"]]
    taken = [r for r in rows(db) if r["status"] == "skipped"]
    assert taken and all(r["reason_code"] == "taken" and r["followup_id"] != old["id"] for r in taken)


@pytest.mark.asyncio
async def test_new_follow_up_on_old_broadcast_sends_nothing(db, sends):
    lead = _lead(db, wrote=S - 20 * D + H)
    _broadcast(db, [lead["id"]], sent_at=S - 20 * D)
    _fu(db, [_step(60)], clock="last_reply", enabled_at=NOW - H, created=NOW - H)
    assert await run(db) == 0 and rows(db) == []
    assert cf.campaign_holds(db, T, NOW) == {}


@pytest.mark.asyncio
async def test_reaches_recipients_past_the_first_1000(db, sends):
    ids = [_lead(db, phone=f"91980{i:07d}")["id"] for i in range(1001)]
    _broadcast(db, ids)
    _fu(db, [_step(60)])
    assert await run(db, S + 2 * H) == 1001
    assert len({r["lead_id"] for r in rows(db)}) == 1001


@pytest.mark.asyncio
async def test_message_hours_and_daily_limit_shared_with_lead_reply(db, sends, settings):
    lead = _lead(db)
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60)])
    settings[lr.DAILY_CAP_KEY] = "2"
    for _ in range(2):
        db.add("lead_reply_followup_sends", tenant_id=T, followup_id="lr1", lead_id=lead["id"], step_index=0,
               cycle_at=iso(S), status="sent", day_step=False, created_at=iso(NOW - H))
    assert await run(db) == 0
    settings[lr.DAILY_CAP_KEY] = "3"
    night = datetime(2026, 12, 1, 17, 30, tzinfo=timezone.utc)   # 23:00 IST, outside the default message hours
    assert await run(db, night) == 0
    assert await run(db) == 1


@pytest.mark.asyncio
async def test_sent_row_stores_the_whatsapp_message_id(db, sends):
    lead = _lead(db)
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60)])
    assert await run(db) == 1
    assert rows(db)[0]["meta_message_id"] == "wamid.t"


@pytest.mark.asyncio
async def test_holds_lists_live_and_released_leads(db, sends):
    live = _lead(db, phone="919800000001")
    done = _lead(db, phone="919800000002")
    hot_only = _lead(db, phone="919800000003", segment="D")
    _broadcast(db, [live["id"], done["id"], hot_only["id"]])
    fu = _fu(db, [_step(60)])
    finished_at = S + 61 * M
    db.add("campaign_followup_sends", tenant_id=T, followup_id=fu["id"], lead_id=done["id"], step_index=0,
           cycle_at=iso(S), status="sent", day_step=False, created_at=iso(finished_at))
    holds = cf.campaign_holds(db, T, S + 30 * M)
    assert holds[live["id"]] is None
    assert lr._ts(holds[done["id"]]) == finished_at or holds[done["id"]] == finished_at
    assert hot_only["id"] not in holds


@pytest.mark.asyncio
async def test_booked_lead_is_released_from_the_campaigns_last_act_not_held(db, sends):
    lead = _lead(db, booked_at=iso(S + 30 * M))
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60), _step(300)])
    holds = cf.campaign_holds(db, T, S + 2 * H)
    assert holds[lead["id"]] == S                      # the round's start: no step went yet
    cf._HOLDS.clear()
    assert cf.campaign_holds(db, T, S + 3 * H)[lead["id"]] == S   # stays put, not "now" each run


@pytest.mark.asyncio
async def test_old_follow_up_past_its_horizon_reads_no_leads(db, sends):
    lead = _lead(db)
    _broadcast(db, [lead["id"]], sent_at=S - 30 * D)
    _fu(db, [_step(60)], enabled_at=S - 31 * D, created=S - 31 * D)
    with patch.object(cf, "_history", wraps=cf._history) as spy:
        assert await run(db) == 0
    spy.assert_not_called()        # nobody wrote or got a message from us within the horizon

@pytest.mark.asyncio
async def test_one_bad_tenant_does_not_stop_the_others(db, sends):
    lead = _lead(db)
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60)])
    db.add("campaign_followups", tenant_id="t2", name="Bad", enabled=True, enabled_at="not a date",
           created_at=iso(NOW), broadcast_id="b9", clock="broadcast", after_done="hand_back",
           target_segments=["A"], target_sources=[], steps=None)
    orig = cf._run_tenant

    async def flaky(db_, tenant_id, fus, now):
        if tenant_id == "t2":
            raise RuntimeError("boom")
        return await orig(db_, tenant_id, fus, now)

    with patch.object(cf, "_run_tenant", new=flaky):
        assert await run(db) == 1


# ── Task 5: campaign follow-ups win over Lead Reply ──────────────────────────────────────────────

def _lr_fu(db, steps):
    return db.add("lead_reply_followups", tenant_id=T, name="Lead Reply", enabled=True, enabled_at=iso(S - D),
                  created_at=iso(S - D), target_segments=["A", "B", "C"], target_sources=[],
                  target_group_id=None, stop_on_booked=True, stop_on_lost=True, steps=steps)


async def run_lr(db, now):
    cf._HOLDS.clear()
    with patch.object(lr, "utcnow", return_value=now):
        return await lr.process_due(db)


@pytest.mark.asyncio
async def test_lead_reply_waits_while_a_campaign_holds_the_lead(db, sends):
    lead = _lead(db, wrote=S + 30 * M)
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60), _step(300)], clock="both")
    _lr_fu(db, [_step(60, "text")])
    assert await run(db, S + 2 * H) == 1                 # campaign step 1
    assert await run_lr(db, S + 2 * H) == 0              # Lead Reply's step was due at S+90m: held
    assert [(r["status"], r["reason_code"]) for r in db.rows("lead_reply_followup_sends")] == [("skipped", "taken")]


@pytest.mark.asyncio
async def test_after_the_campaign_lead_reply_only_answers_newer_messages(db, sends):
    lead = _lead(db, wrote=S + 30 * M)                    # replied during a broadcast-clock ladder
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60)], clock="both")
    _lr_fu(db, [_step(60, "text")])
    assert await run(db, S + 2 * H) == 1                 # the campaign's only step: it lets go now
    assert await run_lr(db, S + 3 * H) == 0              # her reply was the campaign's
    db.rows("leads")[0]["last_inbound_at"] = iso(S + 4 * H)
    assert await run_lr(db, S + 5 * H + M) == 1          # a newer message is Lead Reply's
    assert db.rows("lead_reply_followup_sends")[0]["cycle_at"] == iso(S + 4 * H)


@pytest.mark.asyncio
async def test_job_runs_campaign_before_lead_reply():
    order = []

    def rec(name, n):
        async def f(*_a, **_k):
            order.append(name)
            return n
        return f

    with patch.object(reng, "get_supabase", return_value=MagicMock()), \
         patch.object(reng, "_process_due_steps", new=rec("campaign_reply", 1)), \
         patch.object(cf, "process_due", new=rec("campaign", 2)), \
         patch.object(lr, "process_due", new=rec("lead_reply", 4)):
        assert await reng.process_due_reengagements() == 7
    assert order == ["campaign_reply", "campaign", "lead_reply"]


@pytest.mark.asyncio
async def test_group_limits_a_campaign_follow_up(db, sends):
    inside = _lead(db, phone="919800000001")
    outside = _lead(db, phone="919800000002")
    _broadcast(db, [inside["id"], outside["id"]])
    _fu(db, [_step(60)], target_group_id="g1")
    with patch.object(reng, "_group_member_ids", return_value={str(inside["id"])}):
        assert await run(db, S + 2 * H) == 1
    assert [r["lead_id"] for r in rows(db)] == [inside["id"]]


# ── three clocks, stops, reasons (2026-12-02) ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_our_last_only_non_repliers_last_reply_only_repliers_both_everyone(db, sends):
    quiet = _lead(db, phone="919800000001")
    talker = _lead(db, phone="919800000002", wrote=S + 30 * M)
    _broadcast(db, [quiet["id"], talker["id"]])
    for clock, expect in (("our_last", {quiet["id"]}), ("last_reply", {talker["id"]}),
                          ("both", {quiet["id"], talker["id"]})):
        db.tables.pop("campaign_followups", None)
        db.tables.pop("campaign_followup_sends", None)
        _fu(db, [_step(60)], clock=clock)
        assert await run(db, S + 2 * H) == len(expect), clock
        assert {r["lead_id"] for r in rows(db)} == expect, clock


@pytest.mark.asyncio
async def test_buyer_before_broadcast_still_followed_up(db, sends):
    lead = _lead(db, converted_at=iso(S - 5 * D), booked_at=iso(S - 5 * D))
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60), _step(1440)])
    assert await run(db, S + 2 * H) == 1
    assert await run(db, S + 2 * H + D) == 1


@pytest.mark.asyncio
async def test_purchase_during_the_round_stops_it(db, sends):
    lead = _lead(db)
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60), _step(300)])
    assert await run(db, S + 2 * H) == 1
    db.rows("leads")[0]["converted_at"] = iso(S + 3 * H)
    assert await run(db, S + 2 * H + 300 * M) == 0
    assert [(r["status"], r.get("reason_code")) for r in rows(db)] == [("sent", None), ("skipped", "bought")]


@pytest.mark.asyncio
async def test_waiting_then_sent(db, sends):
    lead = _lead(db, ai_enabled=False)
    _broadcast(db, [lead["id"]])
    _fu(db, [_step(60)])
    assert await run(db, S + 2 * H) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("waiting", "team")]
    db.rows("leads")[0]["ai_enabled"] = True
    assert await run(db, S + 3 * H) == 1
    assert [r["status"] for r in rows(db)] == ["sent"] and rows(db)[0]["meta_message_id"] == "wamid.t"


@pytest.mark.asyncio
async def test_weekday_hours_hold_a_saturday_noon_step_and_off_sends(db, sends):
    import json
    from app.services.message_hours import SETTING_KEY
    sat = datetime(2026, 12, 5, 6, 30, tzinfo=timezone.utc)   # Saturday 12:00 IST
    lead = _lead(db)
    _broadcast(db, [lead["id"]], sat - 3 * H)
    _fu(db, [_step(60)])
    db.add("app_settings", tenant_id=T, key=SETTING_KEY,
                 value=json.dumps({"on": True, "days": [0, 1, 2, 3, 4], "start": "10:00", "end": "18:00"}))
    assert await run(db, sat) == 0 and rows(db) == []
    db.rows("app_settings")[0]["value"] = json.dumps({"on": False, "days": [0], "start": "10:00", "end": "18:00"})
    assert await run(db, sat) == 1


def _weekday_hours(db):
    import json
    from app.services.message_hours import SETTING_KEY
    db.add("app_settings", tenant_id=T, key=SETTING_KEY,
           value=json.dumps({"on": True, "days": [0, 1, 2, 3, 4], "start": "10:00", "end": "18:00"}))


@pytest.mark.asyncio
async def test_weekend_wait_is_not_expired_it_goes_monday(db, sends):
    fri = datetime(2026, 12, 4, 12, 30, tzinfo=timezone.utc)      # Fri 18:00 IST; step due 19:00 IST
    lead = _lead(db)
    _broadcast(db, [lead["id"]], fri)
    _fu(db, [_step(60)], enabled_at=fri - D)
    _weekday_hours(db)
    assert await run(db, datetime(2026, 12, 7, 4, 35, tzinfo=timezone.utc)) == 1   # Mon 10:05 IST
    assert [r["status"] for r in rows(db)] == ["sent"]


@pytest.mark.asyncio
async def test_step_whose_first_allowed_time_is_over_two_days_old_still_expires(db, sends):
    fri = datetime(2026, 12, 4, 12, 30, tzinfo=timezone.utc)
    lead = _lead(db)
    _broadcast(db, [lead["id"]], fri)
    _fu(db, [_step(60)], enabled_at=fri - D)
    _weekday_hours(db)
    assert await run(db, datetime(2026, 12, 9, 4, 35, tzinfo=timezone.utc)) == 0   # Wed 10:05 IST
    assert [r.get("reason_code") for r in rows(db)] == ["expired"]
