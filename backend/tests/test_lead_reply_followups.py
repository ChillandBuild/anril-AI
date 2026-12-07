"""Lead Reply follow-ups (migration 355): the ladder engine and its API.
Design: docs/superpowers/specs/2026-11-30-lead-reply-followups-design.md"""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.dependencies.tenant import get_tenant_and_role
from app.routes import lead_reply_followups as routes
from app.services import lead_reply_followups as svc
from app.services import lead_sources
from app.services import reengagement_service as reng
from tests.fake_supabase import FakeSupabase

T, OTHER = "t1", "t2"
NOW = datetime(2026, 11, 30, 6, 30, tzinfo=timezone.utc)          # Monday 12:00 IST
SUNDAY_NOON = datetime(2026, 11, 29, 6, 30, tzinfo=timezone.utc)   # Sunday 12:00 IST
NIGHT = datetime(2026, 11, 30, 17, 30, tzinfo=timezone.utc)        # Monday 23:00 IST


def iso(dt: datetime) -> str:
    return dt.isoformat()


@pytest.fixture
def db():
    lead_sources._PLATFORM.clear()
    return FakeSupabase()


@pytest.fixture
def settings():
    return {}


@pytest.fixture
def sends():
    """Patch every outside effect; returns the mocks."""
    m = MagicMock()
    m.template = AsyncMock(return_value="wamid.t")
    m.whatsapp = AsyncMock(return_value="wamid.w")
    m.nudge = AsyncMock(return_value="Still keen on the 2BHK?")
    m.meter = MagicMock()
    yield m


@pytest.fixture(autouse=True)
def _patched(sends, settings):
    with patch.object(svc, "utcnow", return_value=NOW), \
         patch.object(svc, "ai_replies_allowed", return_value=True) as allowed, \
         patch.object(svc, "get_setting", side_effect=lambda key, fallback=None, tenant_id=None: settings.get(key, fallback)), \
         patch.object(reng, "send_followup_template", new=sends.template), \
         patch("app.services.ai_reply.send_whatsapp", new=sends.whatsapp), \
         patch("app.services.ai_reply.generate_silence_nudge", new=sends.nudge), \
         patch("app.services.ai_reply.get_last_send_error", return_value="(#131026) Message undeliverable"), \
         patch("app.services.entitlements.check_quota", return_value=True), \
         patch("app.services.entitlements.meter", new=sends.meter):
        sends.allowed = allowed
        yield


def _fu(db, steps, tenant=T, created=NOW - timedelta(days=5), **kw):
    row = dict(tenant_id=tenant, name="Follow-up", enabled=True, enabled_at=iso(created), created_at=iso(created),
               target_segments=["A", "B", "C"], target_sources=[], target_group_id=None,
               stop_on_booked=True, stop_on_lost=True, steps=steps)
    row.update(kw)
    return db.add("lead_reply_followups", **row)


def _step(minutes, kind="text", **kw):
    return {"delay_minutes": minutes, "message_type": kind,
            "message_content": kw.get("message_content", "Still need help?" if kind == "text" else None),
            "template_name": kw.get("template_name", "promo" if kind == "template" else None),
            "template_variables": [], "fallback_template_name": kw.get("fallback_template_name"),
            "fallback_template_variables": []}


def _lead(db, wrote=NOW - timedelta(hours=3), tenant=T, **kw):
    row = dict(tenant_id=tenant, name="Asha", phone="919800000001", segment="A", source="whatsapp",
               last_inbound_at=iso(wrote) if wrote else None, created_at=iso(NOW - timedelta(days=1)),
               opted_out=False, whatsapp_undeliverable=False, ai_enabled=True)
    row.update(kw)
    return db.add("leads", **row)


async def run(db, now=NOW):
    with patch.object(svc, "utcnow", return_value=now):
        return await svc.process_due(db)


def rows(db):
    return db.rows("lead_reply_followup_sends")


# ── the ladder ───────────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_step_one_goes_its_wait_after_the_last_message(db, sends):
    _fu(db, [_step(120)])
    _lead(db, wrote=NOW - timedelta(minutes=119))
    assert await run(db) == 0
    _lead(db, wrote=NOW - timedelta(minutes=121), phone="919800000002")
    assert await run(db) == 1
    sends.whatsapp.assert_awaited_once()
    assert rows(db)[0]["status"] == "sent" and rows(db)[0]["step_index"] == 0 and rows(db)[0]["what"] == "Your text"


@pytest.mark.asyncio
async def test_each_next_step_waits_from_the_step_before(db, sends):
    _fu(db, [_step(60), _step(60)])
    _lead(db, wrote=NOW - timedelta(minutes=150))
    assert await run(db) == 1                              # step 1 (due at 60 min, sent now)
    assert await run(db, NOW + timedelta(minutes=59)) == 0  # step 2 waits 60 min from step 1
    assert await run(db, NOW + timedelta(minutes=60)) == 1
    assert [r["step_index"] for r in rows(db)] == [0, 1]
    assert await run(db, NOW + timedelta(hours=5)) == 0     # ladder finished


@pytest.mark.asyncio
async def test_a_new_message_starts_the_ladder_over(db, sends):
    fu = _fu(db, [_step(60)])
    _lead(db, wrote=NOW - timedelta(minutes=90))
    assert await run(db) == 1
    assert await run(db, NOW + timedelta(hours=2)) == 0      # done for that cycle
    db.rows("leads")[0]["last_inbound_at"] = iso(NOW + timedelta(hours=2))  # the lead wrote again
    assert await run(db, NOW + timedelta(hours=3, minutes=1)) == 1
    assert len(rows(db)) == 2 and rows(db)[1]["cycle_at"] != rows(db)[0]["cycle_at"]
    assert all(r["followup_id"] == fu["id"] for r in rows(db))


@pytest.mark.asyncio
async def test_conversations_before_it_was_switched_on_are_left_alone(db, sends):
    _fu(db, [_step(60)], created=NOW - timedelta(hours=1))
    _lead(db, wrote=NOW - timedelta(hours=2))
    assert await run(db) == 0 and rows(db) == []


@pytest.mark.asyncio
async def test_any_day_of_the_week(db, sends):
    _fu(db, [_step(60)], created=SUNDAY_NOON - timedelta(days=3))
    _lead(db, wrote=SUNDAY_NOON - timedelta(hours=2))
    assert await run(db, SUNDAY_NOON) == 1


# ── who ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_lead_fitting_two_follow_ups_gets_only_the_newest(db, sends):
    older = _fu(db, [_step(60)], created=NOW - timedelta(days=5), name="Old")
    newer = _fu(db, [_step(60)], created=NOW - timedelta(days=2), name="New")
    _lead(db, wrote=NOW - timedelta(hours=2))
    assert await run(db) == 1
    sent = [r for r in rows(db) if r["status"] == "sent"]
    assert [r["followup_id"] for r in sent] == [newer["id"]] and newer["id"] != older["id"]
    assert [r["reason_code"] for r in rows(db) if r["followup_id"] == older["id"]] == ["taken"]


@pytest.mark.asyncio
async def test_sources_tell_meta_and_google_ads_apart(db, sends):
    db.add("ad_campaigns", id="c-meta", tenant_id=T, platform="whatsapp")
    db.add("ad_campaigns", id="c-google", tenant_id=T, platform="google")
    _fu(db, [_step(60)], target_sources=["meta_ads"])
    meta = _lead(db, wrote=NOW - timedelta(hours=2), ad_campaign_id="c-meta")
    _lead(db, wrote=NOW - timedelta(hours=2), ad_campaign_id="c-google", phone="919800000002")
    _lead(db, wrote=NOW - timedelta(hours=2), phone="919800000003")  # plain WhatsApp
    assert await run(db) == 1
    assert rows(db)[0]["lead_id"] == meta["id"]
    assert sends.allowed.call_args.args[3] is True  # the Meta Ads row of Auto-Reply is checked


@pytest.mark.asyncio
async def test_a_form_lead_who_never_wrote_starts_when_it_came_in_but_an_upload_never(db, sends):
    _fu(db, [_step(120, "template")])
    form = _lead(db, wrote=None, source="meta_form", created_at=iso(NOW - timedelta(hours=3)))
    _lead(db, wrote=None, source="upload", created_at=iso(NOW - timedelta(hours=3)), phone="919800000002")
    assert await run(db) == 1
    assert rows(db)[0]["lead_id"] == form["id"] and rows(db)[0]["what"] == "promo"


@pytest.mark.asyncio
async def test_lead_type_and_group(db, sends):
    _fu(db, [_step(60)], target_segments=["A"], target_group_id="g1")
    inside = _lead(db, wrote=NOW - timedelta(hours=2))
    _lead(db, wrote=NOW - timedelta(hours=2), phone="919800000002")                 # not in the group
    _lead(db, wrote=NOW - timedelta(hours=2), phone="919800000003", segment="C")    # wrong lead type
    with patch.object(reng, "_group_member_ids", return_value={str(inside["id"])}):
        assert await run(db) == 1
    assert rows(db)[0]["lead_id"] == inside["id"]


# ── when it waits (no row) ───────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_message_hours_hold_everything_until_switched_off(db, sends, settings):
    _fu(db, [_step(60)])
    _lead(db, wrote=NIGHT - timedelta(hours=2))
    assert await run(db, NIGHT) == 0 and rows(db) == []    # default hours are 09:00-21:00
    _set_hours(db, on=False)
    assert await run(db, NIGHT) == 1


SATURDAY_NOON = datetime(2026, 12, 5, 6, 30, tzinfo=timezone.utc)   # 12:00 IST


def _set_hours(db, **over):
    import json
    from app.services.message_hours import SETTING_KEY
    value = {"on": True, "days": [0, 1, 2, 3, 4], "start": "10:00", "end": "18:00", **over}
    db.add("app_settings", tenant_id=T, key=SETTING_KEY, value=json.dumps(value))


@pytest.mark.asyncio
async def test_weekday_hours_hold_a_saturday_noon_step_and_off_sends(db, sends):
    _fu(db, [_step(60)])
    _lead(db, wrote=SATURDAY_NOON - timedelta(hours=2))
    _set_hours(db)
    assert await run(db, SATURDAY_NOON) == 0 and rows(db) == []
    db.rows("app_settings")[0]["value"] = '{"on": false, "days": [0], "start": "10:00", "end": "18:00"}'
    assert await run(db, SATURDAY_NOON) == 1


FRI_EVENING_WROTE = datetime(2026, 12, 4, 12, 30, tzinfo=timezone.utc)   # Fri 18:00 IST; step 1 due 19:00 IST
MONDAY_1005 = datetime(2026, 12, 7, 4, 35, tzinfo=timezone.utc)          # Mon 10:05 IST
WEDNESDAY_1005 = datetime(2026, 12, 9, 4, 35, tzinfo=timezone.utc)       # 2 days + 5 min after Mon 10:00


@pytest.mark.asyncio
async def test_weekend_wait_is_not_expired_it_goes_monday(db, sends):
    _fu(db, [_step(60, "template")])   # a template may go outside WhatsApp's 24-hour window
    _lead(db, wrote=FRI_EVENING_WROTE)
    _set_hours(db)
    assert await run(db, MONDAY_1005) == 1
    assert [r["status"] for r in rows(db)] == ["sent"]


@pytest.mark.asyncio
async def test_step_whose_first_allowed_time_is_over_two_days_old_still_expires(db, sends):
    _fu(db, [_step(60)])
    _lead(db, wrote=FRI_EVENING_WROTE)
    _set_hours(db)
    assert await run(db, WEDNESDAY_1005) == 0
    assert [r.get("reason_code") for r in rows(db)] == ["expired"]


@pytest.mark.asyncio
async def test_message_hours_are_read_once_per_tenant_per_run(db, sends):
    _fu(db, [_step(60)])
    _fu(db, [_step(60)], name="Second")
    with patch.object(svc, "get_message_hours", wraps=svc.get_message_hours) as g:
        await run(db)
    assert g.call_count == 1


@pytest.mark.asyncio
async def test_daily_limit_per_lead_across_follow_ups(db, sends, settings):
    settings[svc.DAILY_CAP_KEY] = "1"
    _fu(db, [_step(30), _step(30)])
    _lead(db, wrote=NOW - timedelta(hours=3))
    assert await run(db) == 1
    assert await run(db, NOW + timedelta(hours=1)) == 0      # step 2 is due, the limit holds it
    assert [(r["status"], r.get("reason_code")) for r in rows(db)] == [("sent", None), ("waiting", "daily_cap")]


@pytest.mark.asyncio
@pytest.mark.parametrize("change, code", [
    ({"opted_out": True}, "opted_out"), ({"blocked_at": "2026-11-01T00:00:00+00:00"}, "blocked"),
    ({"ai_enabled": False}, "team"), ({"needs_human_attention": True}, "team"),
])
async def test_lead_blockers_wait_with_the_reason(db, sends, change, code):
    _fu(db, [_step(60)])
    _lead(db, wrote=NOW - timedelta(hours=2), **change)
    assert await run(db) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("waiting", code)]
    sends.whatsapp.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("field, code", [("booked_at", "bought"), ("converted_at", "bought"), ("lost_at", "lost")])
async def test_booked_or_lost_after_the_round_started_skips_it(db, sends, field, code):
    _fu(db, [_step(60), _step(60)])
    _lead(db, wrote=NOW - timedelta(hours=2), **{field: iso(NOW - timedelta(hours=1))})
    assert await run(db) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("skipped", code)]
    assert await run(db, NOW + timedelta(hours=2)) == 0 and len(rows(db)) == 1   # the round is over


@pytest.mark.asyncio
async def test_a_buyer_from_before_the_round_gets_every_step(db, sends):
    _fu(db, [_step(60), _step(1440, "template")])
    _lead(db, wrote=NOW - timedelta(hours=2), converted_at="2026-11-20T00:00:00+00:00",
          booked_at="2026-11-20T00:00:00+00:00")
    assert await run(db) == 1
    assert await run(db, NOW + timedelta(days=1, minutes=1)) == 1
    assert [r["status"] for r in rows(db)] == ["sent", "sent"]


@pytest.mark.asyncio
async def test_open_handover_or_booking_in_progress_waits(db, sends):
    _fu(db, [_step(60)])
    lead = _lead(db, wrote=NOW - timedelta(hours=2))
    db.add("chat_handovers", lead_id=lead["id"], tenant_id=T, status="pending")
    assert await run(db) == 0
    db.rows("chat_handovers")[0]["status"] = "resolved"
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("waiting", "team")]
    db.add("intake_sessions", lead_id=lead["id"], tenant_id=T, status="awaiting_payment")
    assert await run(db) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("waiting", "intake")]   # same row, new reason
    db.rows("intake_sessions")[0]["status"] = "done"
    assert await run(db, NOW + timedelta(minutes=5)) == 1
    assert [r["status"] for r in rows(db)] == ["sent"]                                   # the row became sent
    assert rows(db)[0]["created_at"] == iso(NOW + timedelta(minutes=5))


@pytest.mark.asyncio
async def test_ai_replies_off_waits(db, sends):
    _fu(db, [_step(60)])
    _lead(db, wrote=NOW - timedelta(hours=2))
    sends.allowed.return_value = False
    assert await run(db) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("waiting", "ai_off")]


@pytest.mark.asyncio
async def test_no_number_free_waits_without_a_row(db, sends):
    _fu(db, [_step(60, "template")])
    _lead(db, wrote=NOW - timedelta(hours=2))
    sends.template.side_effect = reng.NoSenderAvailable()
    assert await run(db) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("waiting", "no_sender")]
    sends.template.side_effect = reng.NoSenderAvailable("template")
    assert await run(db) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("waiting", "template")]


@pytest.mark.asyncio
async def test_a_step_a_day_in_skips_people_who_bought(db, sends):
    _fu(db, [_step(1440, "template")])
    _lead(db, wrote=NOW - timedelta(hours=25), converted_at="2026-11-29T12:00:00+00:00")
    assert await run(db) == 0


# ── what goes ────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_text_past_24_hours_sends_the_backup_or_is_skipped(db, sends):
    _fu(db, [_step(60, fallback_template_name="promo")])
    _lead(db, wrote=NOW - timedelta(hours=25))
    assert await run(db) == 1
    assert rows(db)[0]["status"] == "sent_fallback"
    sends.whatsapp.assert_not_awaited()

    db.tables["lead_reply_followup_sends"] = []
    db.rows("lead_reply_followups")[0]["steps"] = [_step(60)]
    assert await run(db) == 0
    assert rows(db)[0]["status"] == "skipped_window"


@pytest.mark.asyncio
async def test_ai_step_writes_with_business_hours_and_counts_an_ai_reply(db, sends):
    _fu(db, [_step(60, "ai")])
    lead = _lead(db, wrote=NOW - timedelta(hours=2))
    assert await run(db) == 1
    sends.nudge.assert_awaited_once()
    assert sends.nudge.call_args.kwargs["include_open_hours"] is True
    assert sends.whatsapp.call_args.args[1] == "Still keen on the 2BHK?"
    sends.meter.assert_called_once()
    msg = db.rows("messages")[0]
    assert msg["lead_id"] == lead["id"] and msg["reply_source"] == "reengagement" and msg["is_ai_generated"]
    assert rows(db)[0]["what"] == "AI message"


@pytest.mark.asyncio
async def test_a_failed_send_is_recorded_with_its_reason(db, sends):
    _fu(db, [_step(60)])
    _lead(db, wrote=NOW - timedelta(hours=2))
    sends.whatsapp.return_value = None
    assert await run(db) == 0
    assert rows(db)[0]["status"] == "failed" and rows(db)[0]["reason"]


@pytest.mark.asyncio
async def test_one_bad_tenant_does_not_stop_the_others(db, sends):
    _fu(db, [_step(60)], tenant=OTHER)
    _fu(db, [_step(60)])
    _lead(db, wrote=NOW - timedelta(hours=2))
    _lead(db, wrote=NOW - timedelta(hours=2), tenant=OTHER, phone="919800000009")
    real = svc._run_tenant

    async def flaky(db_, tenant_id, fus, now):
        if tenant_id == OTHER:
            raise RuntimeError("boom")
        return await real(db_, tenant_id, fus, now)

    with patch.object(svc, "_run_tenant", new=flaky):
        assert await run(db) == 1


# ── API ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(routes.router, prefix="/api/v1/lead-reply-followups")
    app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": T, "role": "owner", "permissions": []}
    with patch.object(routes, "get_supabase", return_value=db), \
         patch.object(routes, "template_status", side_effect=lambda _db, _t, name: "APPROVED" if name == "promo" else "PENDING"), \
         patch.object(routes, "save_setting") as saved:
        c = TestClient(app)
        c.saved = saved
        yield c


URL = "/api/v1/lead-reply-followups"


def _body(**kw):
    body = {"name": "Instant forms · 2 messages", "enabled": True, "target_segments": ["A", "B"],
            "target_sources": ["instant_forms"], "target_group_id": None, "stop_on_booked": True,
            "stop_on_lost": True, "steps": [_step(120, "ai"), _step(120)]}
    body.update(kw)
    return body


def test_create_and_list_newest_first(client, db):
    first = client.post(URL, json=_body(name="First"))
    assert first.status_code == 200, first.text
    with patch.object(svc, "utcnow", return_value=NOW + timedelta(minutes=1)):
        client.post(URL, json=_body(name="Second"))
    db.add("lead_reply_followup_sends", tenant_id=T, followup_id=first.json()["id"], lead_id="l1", step_index=0,
           cycle_at=iso(NOW), status="sent", created_at=iso(NOW))
    r = client.get(URL)
    assert [f["name"] for f in r.json()["data"]] == ["Second", "First"]
    assert r.json()["data"][1]["sent_count"] == 1
    assert r.json()["settings"] == {"daily_cap": 3}
    saved = db.rows("lead_reply_followups")[0]
    assert saved["target_sources"] == ["instant_forms"] and saved["steps"][0]["message_type"] == "ai"
    assert saved["steps"][0]["message_content"] is None  # only the fields that kind uses are kept


@pytest.mark.parametrize("change, detail", [
    ({"steps": [_step(1440)]}, "Step 1 goes 24 hours or more after their last message or ours (whichever came last), so it needs an approved template"),
    ({"steps": [_step(720), _step(720, "ai")]}, "Step 2 goes 24 hours or more after their last message or ours (whichever came last), so it needs an approved template"),
    ({"steps": [_step(60, message_content="  ")]}, "Step 1 needs a message"),
    ({"steps": [_step(60, "template", template_name="draft")]}, "Step 1: pick an approved template"),
    ({"steps": [_step(60, fallback_template_name="draft")]}, "Step 1: the backup must be an approved template"),
    ({"steps": [_step(0)]}, "Step 1: each wait must be from 1 minute to 30 days"),
    ({"steps": [_step(60)] * 6}, "A follow-up can have up to 5 steps"),
    ({"steps": []}, "Add at least one step"),
    ({"target_segments": []}, "Pick at least one lead type"),
    ({"target_sources": ["fax"]}, "Unknown lead source"),
    ({"name": "  "}, "Give the follow-up a name"),
])
def test_create_refuses_in_plain_words(client, change, detail):
    r = client.post(URL, json=_body(**change))
    assert r.status_code == 400 and r.json()["detail"] == detail


def test_a_day_template_step_is_fine(client):
    assert client.post(URL, json=_body(steps=[_step(60), _step(1440, "template")])).status_code == 200


def test_switching_back_on_only_follows_new_conversations(client, db):
    fid = client.post(URL, json=_body(enabled=False)).json()["id"]
    with patch.object(svc, "utcnow", return_value=NOW + timedelta(days=1)):
        r = client.put(f"{URL}/{fid}", json=_body(enabled=True))
    assert r.status_code == 200
    assert db.rows("lead_reply_followups")[0]["enabled_at"] == iso(NOW + timedelta(days=1))


def test_another_businesss_follow_up_is_not_found(client, db):
    theirs = _fu(db, [_step(60)], tenant=OTHER)
    assert client.put(f"{URL}/{theirs['id']}", json=_body()).status_code == 404
    assert client.delete(f"{URL}/{theirs['id']}").status_code == 404
    assert client.get(f"{URL}/{theirs['id']}/history").status_code == 404


def test_history_is_25_a_page_newest_first(client, db):
    fu = _fu(db, [_step(60), _step(60)])
    lead = _lead(db, segment="B", source="meta_form")
    for i in range(30):
        db.add("lead_reply_followup_sends", tenant_id=T, followup_id=fu["id"], lead_id=lead["id"], step_index=i % 2,
               cycle_at=iso(NOW), status="sent", what="Your text", created_at=iso(NOW + timedelta(minutes=i)))
    p1 = client.get(f"{URL}/{fu['id']}/history").json()
    assert p1["total"] == 30 and p1["per_page"] == 25 and len(p1["data"]) == 25
    first = p1["data"][0]
    assert first["sent_at"] == iso(NOW + timedelta(minutes=29)) and first["step_number"] == 2
    assert (first["lead_name"], first["lead_segment"], first["source_label"]) == ("Asha", "B", "Instant forms")
    assert len(client.get(f"{URL}/{fu['id']}/history?page=2").json()["data"]) == 5


def test_settings_save_and_refuse(client):
    ok = client.put(f"{URL}/settings", json={"daily_cap": 2})
    assert ok.status_code == 200
    assert {c.args[0]: c.args[1] for c in client.saved.call_args_list} == {svc.DAILY_CAP_KEY: "2"}
    assert client.put(f"{URL}/settings", json={"daily_cap": 11}).status_code == 400


def test_settings_ignore_old_quiet_fields_from_a_stale_page(client):
    """An old browser tab may still send quiet_*: they are dropped, never saved."""
    ok = client.put(f"{URL}/settings", json={"quiet_enabled": False, "quiet_start": "22:00", "quiet_end": "08:00",
                                             "daily_cap": 2})
    assert ok.status_code == 200
    assert [c.args[0] for c in client.saved.call_args_list] == [svc.DAILY_CAP_KEY]


def test_delete_removes_the_follow_up(client, db):
    fu = _fu(db, [_step(60)])
    assert client.delete(f"{URL}/{fu['id']}").json() == {"deleted": True}
    assert db.rows("lead_reply_followups") == []


@pytest.mark.asyncio
async def test_a_step_whose_history_row_fails_is_not_sent_again(db, sends):
    _fu(db, [_step(60)])
    _lead(db, wrote=NOW - timedelta(hours=2))
    svc._UNLOGGED.clear()
    real_table = db.table

    def broken(name):
        q = real_table(name)
        if name == "lead_reply_followup_sends":
            orig = q.insert
            def insert(payload):
                raise RuntimeError("connection reset")
            q.insert = insert
        return q

    with patch.object(db, "table", side_effect=broken):
        assert await run(db) == 1
        assert await run(db, NOW + timedelta(minutes=1)) == 0
    assert sends.whatsapp.await_count == 1
    svc._UNLOGGED.clear()


@pytest.mark.asyncio
async def test_reaches_people_past_the_first_1000(db, sends):
    """PostgREST answers at most 1000 rows; every page of leads must be read."""
    db.max_rows = 1000
    _fu(db, [_step(60)], target_segments=["A"])
    for i in range(1205):
        _lead(db, wrote=NOW - timedelta(hours=2), phone=f"91{i:08d}")
    _lead(db, wrote=NOW - timedelta(hours=2), phone="9100", segment="C")
    seen = []

    async def fake_send(db_, tenant_id, fu, k, off, lead, cycle, key, settings, now):
        seen.append(lead["phone"])
        return True

    with patch.object(svc, "_send_step", new=fake_send):
        assert await run(db) == 1205
    assert "9100" not in seen


# ── shared pieces (also used by campaign follow-ups) ─────────────────────────────────────────────

_REAL_SEND_TEMPLATE = reng.send_followup_template


def _chat_insert_fails(db):
    """db.table that raises on any insert into `messages`."""
    real_table = db.table

    def broken(name):
        q = real_table(name)
        if name == "messages":
            def insert(payload):
                raise Exception("Server disconnected")
            q.insert = insert
        return q

    return patch.object(db, "table", side_effect=broken)


@pytest.mark.asyncio
async def test_template_accepted_then_chat_row_fails_counts_as_sent(db, sends):
    _fu(db, [_step(60, "template")])
    _lead(db, wrote=NOW - timedelta(hours=2))
    svc._UNLOGGED.clear()
    sender = MagicMock()
    sender.next.return_value = {"meta_phone_number_id": "pn1"}
    accepted = AsyncMock(return_value={"messages": [{"id": "wamid.x"}]})
    with patch.object(reng, "send_followup_template", new=_REAL_SEND_TEMPLATE), \
         patch.object(reng, "template_status", return_value="APPROVED"), \
         patch.object(reng, "_header_component", return_value=None), \
         patch.object(reng, "SenderPicker", return_value=sender), \
         patch.object(reng, "send_template_message", new=accepted), \
         _chat_insert_fails(db):
        assert await run(db) == 1
        assert await run(db, NOW + timedelta(minutes=1)) == 0
    assert accepted.await_count == 1
    assert len(rows(db)) == 1 and rows(db)[0]["status"] == "sent"
    svc._UNLOGGED.clear()


@pytest.mark.asyncio
async def test_text_accepted_then_chat_row_fails_counts_as_sent(db, sends):
    _fu(db, [_step(60)])
    _lead(db, wrote=NOW - timedelta(hours=2))
    svc._UNLOGGED.clear()
    with _chat_insert_fails(db):
        assert await run(db) == 1
        assert await run(db, NOW + timedelta(minutes=1)) == 0
    assert sends.whatsapp.await_count == 1
    assert len(rows(db)) == 1 and rows(db)[0]["status"] == "sent"
    svc._UNLOGGED.clear()


@pytest.mark.asyncio
async def test_daily_limit_counts_campaign_sends(db, sends, settings):
    settings[svc.DAILY_CAP_KEY] = "3"
    _fu(db, [_step(60)])
    lead = _lead(db, wrote=NOW - timedelta(hours=2))
    for _ in range(3):
        db.add("campaign_followup_sends", tenant_id=T, lead_id=lead["id"], status="sent",
               day_step=False, created_at=iso(NOW - timedelta(minutes=30)))
    assert await run(db) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("waiting", "daily_cap")]
    sends.whatsapp.assert_not_awaited()


# ── three clocks, forms, rounds (2026-12-02) ─────────────────────────────────────────────────────

def _ours(db, lead, at, source=None):
    db.add("messages", tenant_id=T, lead_id=lead["id"], direction="outbound", reply_source=source,
           content="hi", created_at=iso(at))


@pytest.mark.asyncio
async def test_our_last_follows_up_people_who_never_replied(db, sends):
    _fu(db, [_step(120, "template")], clock="our_last")
    quiet = _lead(db, wrote=None, phone="919800000001", source="upload")
    talker = _lead(db, wrote=NOW - timedelta(minutes=150), phone="919800000002", source="upload")
    _ours(db, quiet, NOW - timedelta(hours=3))
    _ours(db, talker, NOW - timedelta(hours=3))
    _ours(db, quiet, NOW - timedelta(hours=4), source="reengagement")   # follow-ups never move the clock
    assert await run(db) == 1
    assert [r["lead_id"] for r in rows(db)] == [quiet["id"]]
    assert rows(db)[0]["cycle_at"] == iso(NOW - timedelta(hours=3))


@pytest.mark.asyncio
async def test_both_counts_from_whichever_came_last(db, sends):
    _fu(db, [_step(60)], clock="both")
    lead = _lead(db, wrote=NOW - timedelta(minutes=90))     # "hi"
    _ours(db, lead, NOW - timedelta(minutes=89), source="ai")  # the AI answered: not "our last message"
    assert await run(db) == 1
    assert rows(db)[0]["cycle_at"] == iso(NOW - timedelta(minutes=90))   # counts from her "hi"


@pytest.mark.asyncio
async def test_both_counts_from_our_template_when_it_came_after_her_message(db, sends):
    _fu(db, [_step(60, "template")], clock="both")
    lead = _lead(db, wrote=NOW - timedelta(hours=4))
    _ours(db, lead, NOW - timedelta(hours=2))                # our template, after her last message
    assert await run(db) == 1
    assert rows(db)[0]["cycle_at"] == iso(NOW - timedelta(hours=2))
    assert await run(db, NOW + timedelta(hours=3)) == 0      # one round, not two


@pytest.mark.asyncio
async def test_a_lead_who_writes_drops_the_our_last_round(db, sends):
    _fu(db, [_step(60, "template"), _step(120, "template")], clock="our_last")
    lead = _lead(db, wrote=None, source="upload")
    _ours(db, lead, NOW - timedelta(hours=2))
    assert await run(db) == 1
    db.rows("leads")[0]["last_inbound_at"] = iso(NOW + timedelta(minutes=10))   # she replies
    assert await run(db, NOW + timedelta(hours=3)) == 0
    assert [(r["status"], r.get("reason_code")) for r in rows(db)] == [("sent", None), ("skipped", "replied")]


@pytest.mark.asyncio
async def test_new_message_supersedes_a_waiting_row(db, sends):
    _fu(db, [_step(60)])
    lead = _lead(db, wrote=NOW - timedelta(hours=2))
    db.add("chat_handovers", lead_id=lead["id"], tenant_id=T, status="pending")
    assert await run(db) == 0                                    # waiting / team
    db.rows("chat_handovers")[0]["status"] = "resolved"
    db.rows("leads")[0]["last_inbound_at"] = iso(NOW + timedelta(minutes=5))   # she writes again
    assert await run(db, NOW + timedelta(minutes=30)) == 0       # new round, step 1 not due yet
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("skipped", "superseded")]
    assert await run(db, NOW + timedelta(minutes=66)) == 1
    assert [r["status"] for r in rows(db)] == ["skipped", "sent"]


@pytest.mark.asyncio
async def test_instant_form_filter(db, sends):
    _fu(db, [_step(60)], target_sources=["instant_forms", "whatsapp"], target_form_ids=["F1"])
    a = _lead(db, wrote=NOW - timedelta(hours=2), phone="919800000001", source="meta_form")
    b = _lead(db, wrote=NOW - timedelta(hours=2), phone="919800000002", source="meta_form")
    c = _lead(db, wrote=NOW - timedelta(hours=2), phone="919800000003", source="whatsapp")
    db.add("meta_form_leads", tenant_id=T, lead_id=a["id"], form_id="F1")
    db.add("meta_form_leads", tenant_id=T, lead_id=b["id"], form_id="F2")
    assert await run(db) == 2
    assert sorted(r["lead_id"] for r in rows(db)) == sorted([a["id"], c["id"]])


@pytest.mark.asyncio
async def test_our_last_candidates_past_the_first_1000(db, sends):
    _fu(db, [_step(60, "template")], clock="our_last")
    for i in range(1001):
        lead = _lead(db, wrote=None, phone=f"91980{i:07d}", source="upload")
        _ours(db, lead, NOW - timedelta(hours=2))
    assert await run(db) == 1001


@pytest.mark.asyncio
async def test_expired_step_is_skipped_and_ends_the_round(db, sends):
    _fu(db, [_step(60), _step(60)])
    _lead(db, wrote=NOW - timedelta(hours=2), ai_enabled=False)
    assert await run(db) == 0                                    # waiting / team
    db.rows("leads")[0]["ai_enabled"] = True
    later = NOW + timedelta(days=3)
    assert await run(db, later) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("skipped", "expired")]
    assert await run(db, later + timedelta(hours=3)) == 0 and len(rows(db)) == 1


def test_clock_and_forms_are_validated_and_forms_list_is_tenant_scoped(client, db):
    db.add("meta_lead_forms", tenant_id=T, form_id="f1", name="Old", status="ACTIVE", meta_created_at=iso(NOW - timedelta(days=9)))
    db.add("meta_lead_forms", tenant_id=T, form_id="f2", name="New", status="PAUSED", meta_created_at=iso(NOW - timedelta(days=1)))
    db.add("meta_lead_forms", tenant_id=OTHER, form_id="f9", name="Theirs", status="ACTIVE", meta_created_at=iso(NOW))
    forms = client.get(f"{URL}/forms")
    assert forms.status_code == 200
    assert forms.json()["data"] == [{"form_id": "f2", "name": "New", "status": "PAUSED"},
                                    {"form_id": "f1", "name": "Old", "status": "ACTIVE"}]
    r = client.post(URL, json=_body(clock="our_last", target_form_ids=["f1"]))
    assert r.status_code == 200, r.text
    assert (r.json()["clock"], r.json()["target_form_ids"]) == ("our_last", ["f1"])
    assert client.post(URL, json=_body()).json()["clock"] == "both"
    r = client.post(URL, json=_body(target_form_ids=["f9"]))
    assert r.status_code == 400 and r.json()["detail"] == "Pick one of your own forms"
    r = client.post(URL, json=_body(target_sources=["whatsapp"], target_form_ids=["f1"]))
    assert r.status_code == 200 and r.json()["target_form_ids"] == []
    assert client.post(URL, json=_body(clock="broadcast")).status_code == 422


def test_changing_the_clock_while_on_restarts_enabled_at(client, db):
    with patch.object(svc, "utcnow", return_value=NOW):
        fid = client.post(URL, json=_body(clock="last_reply")).json()["id"]
    later = NOW + timedelta(days=1)
    with patch.object(svc, "utcnow", return_value=later):
        client.put(f"{URL}/{fid}", json=_body(clock="last_reply", name="Renamed"))
    assert db.rows("lead_reply_followups")[0]["enabled_at"] != iso(later)
    with patch.object(svc, "utcnow", return_value=later):
        client.put(f"{URL}/{fid}", json=_body(clock="our_last"))
    assert db.rows("lead_reply_followups")[0]["enabled_at"] == iso(later)


def test_history_shows_waiting_and_skipped_with_words(client, db):
    fu = _fu(db, [_step(60)])
    lead = _lead(db, source="meta_form", ai_enabled=False)

    def send(i, status, code=None, reason=None):
        db.add("lead_reply_followup_sends", tenant_id=T, followup_id=fu["id"], lead_id=lead["id"], step_index=i,
               cycle_at=iso(NOW), status=status, reason_code=code, reason=reason, what="Your text",
               created_at=iso(NOW + timedelta(minutes=i)))
    send(0, "waiting", "ai_off")
    send(1, "skipped", "lost")
    send(2, "skipped_window", reason="old")
    send(3, "failed", reason="opted_out")
    send(4, "sent")
    rows = {r["step_number"]: r for r in client.get(f"{URL}/{fu['id']}/history").json()["data"]}
    assert (rows[1]["status"], rows[1]["why"]) == ("waiting", "AI replies are off for Instant forms")
    assert (rows[2]["status"], rows[2]["why"]) == ("skipped", "Marked Lost after this follow-up started")
    assert rows[3]["status"] == "skipped" and "24 hours" in rows[3]["why"]
    assert rows[4]["status"] == "not_sent" and rows[4]["why"]
    assert (rows[5]["status"], rows[5]["why"]) == ("sent", None)
    assert rows[1]["lead_name"] == "Asha" and rows[1]["reason"] is None


# ── final-review fixes (2026-12-02) ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_our_booking_confirmation_does_not_hide_the_booking(db, sends):
    _fu(db, [_step(60)], clock="both")
    lead = _lead(db, wrote=NOW - timedelta(hours=3), booked_at=iso(NOW - timedelta(minutes=170)))
    _ours(db, lead, NOW - timedelta(minutes=169))     # "you're booked" from the team, after the booking
    assert await run(db) == 0
    assert [(r["status"], r["reason_code"]) for r in rows(db)] == [("skipped", "bought")]


@pytest.mark.asyncio
async def test_ai_answers_never_restart_our_last(db, sends):
    _fu(db, [_step(60, "template")], clock="our_last")
    lead = _lead(db, wrote=NOW - timedelta(hours=2), source="upload")
    _ours(db, lead, NOW - timedelta(hours=3))                           # our template
    _ours(db, lead, NOW - timedelta(minutes=119), source="knowledge")    # the AI answered her reply
    assert await run(db) == 0 and rows(db) == []


@pytest.mark.asyncio
async def test_older_follow_up_shows_taken_when_a_newer_one_has_the_lead(db, sends):
    older = _fu(db, [_step(60)], created=NOW - timedelta(days=5), name="Older")
    _fu(db, [_step(30)], created=NOW - timedelta(days=4), name="Newer")
    _lead(db, wrote=NOW - timedelta(hours=2))
    assert await run(db) == 1
    taken = [r for r in rows(db) if r["followup_id"] == older["id"]]
    assert [(r["status"], r["reason_code"], r["reason"]) for r in taken] == [
        ("skipped", "taken", "Newer is following up this lead")]


@pytest.mark.asyncio
async def test_a_wait_nobody_resolves_is_dropped(db, sends):
    fu = _fu(db, [_step(60)])
    lead = _lead(db, wrote=NOW - timedelta(hours=2))
    db.add("lead_reply_followup_sends", tenant_id=T, followup_id=fu["id"], lead_id=lead["id"], step_index=0,
           cycle_at=iso(NOW - timedelta(days=9)), status="waiting", reason_code="team",
           created_at=iso(NOW - timedelta(days=4)))
    await run(db)
    old = [r for r in rows(db) if r["cycle_at"] == iso(NOW - timedelta(days=9))]
    assert [(r["status"], r["reason_code"]) for r in old] == [("skipped", "expired")]


def test_switching_off_closes_waiting_rows(client, db):
    fu = client.post("/api/v1/lead-reply-followups", json=_body()).json()
    db.add("lead_reply_followup_sends", tenant_id=T, followup_id=fu["id"], lead_id="l1", step_index=0,
           cycle_at=iso(NOW), status="waiting", reason_code="daily_cap", created_at=iso(NOW))
    r = client.put(f"/api/v1/lead-reply-followups/{fu['id']}", json=_body(enabled=False))
    assert r.status_code == 200
    assert [(x["status"], x["reason_code"]) for x in rows(db)] == [("skipped", "changed")]
