"""Bulk Calls: add numbers to a campaign that already exists (migration 370), against the in-memory Supabase.

Example: AstroTamil's "New year offer" finished on 6 Dec with 1,200 people. On 8 Dec they paste 320 more:
12 were already in it (skipped, never called twice), 303 are added as a new batch, and the campaign runs again.
"""
from datetime import datetime, timedelta, timezone

from app.routes import voice_campaigns as vc
from app.services.voice_campaign_common import BATCHES, CALLS, CAMPAIGNS
from tests.test_voice_campaign_ai_routes import ai  # noqa: F401  (a fixture: env with the AI switched on)
from tests.test_voice_campaigns_routes import OTHER, _call, _campaign, env  # noqa: F401  (env is a fixture)

IST = timezone(timedelta(hours=5, minutes=30))


def _seed(env, status="running", **over):
    camp = _campaign(status=status, total_count=2, **over)
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[CALLS] = [_call(camp["id"], "919840671232", "done", "no_answer"),
                            _call(camp["id"], "919360855863", "queued")]
    return camp


def _add(env, cid, phones, **over):
    body = {"contacts": [{"phone": p} for p in phones], "source": "paste"}
    body.update(over)
    return env.client.post(f"/vc/{cid}/numbers", json=body)


def _rows(env, cid):
    return [c for c in env.db.tables[CALLS] if c["campaign_id"] == cid]


def _at_ist(days: int, hour: int) -> str:
    day = datetime.now(IST) + timedelta(days=days)
    return day.replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


def test_preview_counts_already_in_campaign(env):
    camp = _seed(env)
    res = env.client.post(f"/vc/{camp['id']}/numbers/preview",
                          json={"contacts": [{"phone": p} for p in ["98406 71232", "+91 9840671232", "6383269437", "123"]]})
    assert res.status_code == 200
    body = res.json()
    assert (body["total"], body["skipped_already"], body["skipped_invalid"]) == (1, 1, 1)


def test_add_to_running_joins_queue(env):
    camp = _seed(env)
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 200
    body = res.json()
    assert (body["added"], body["skipped_already"], body["status"]) == (1, 0, "running")
    new = [c for c in _rows(env, camp["id"]) if c["phone"] == "916383269437"][0]
    assert new["status"] == "queued" and new["batch_id"] == body["batch_id"]
    batch = [b for b in env.db.tables[BATCHES] if b["id"] == body["batch_id"]][0]
    assert (batch["source_kind"], batch["added_count"]) == ("paste", 1)
    assert env.db.tables[CAMPAIGNS][0]["total_count"] == 3
    assert len(env.dispatched) == 1


def test_add_to_scheduled_keeps_schedule(env):
    when = _at_ist(2, 10)
    camp = _seed(env, status="scheduled", scheduled_for=when)
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 200 and res.json()["status"] == "scheduled"
    row = env.db.tables[CAMPAIGNS][0]
    assert row["status"] == "scheduled" and row["scheduled_for"] == when
    assert env.dispatched == []


def test_add_to_done_starts_now(env):
    camp = _seed(env, status="done", finished_at="2026-12-06T10:00:00+00:00")
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 200 and res.json()["status"] == "running"
    row = env.db.tables[CAMPAIGNS][0]
    assert row["status"] == "running" and row["finished_at"] is None and row["started_at"]
    assert len(env.dispatched) == 1


def test_add_to_done_later_schedules(env):
    camp = _seed(env, status="done", finished_at="2026-12-06T10:00:00+00:00")
    late = _add(env, camp["id"], ["6383269437"], scheduled_for=_at_ist(2, 23))
    assert late.status_code == 400 and "between 9 am and 9 pm" in late.json()["detail"]
    assert len(_rows(env, camp["id"])) == 2   # nothing was added
    res = _add(env, camp["id"], ["6383269437"], scheduled_for=_at_ist(2, 10))
    assert res.status_code == 200 and res.json()["status"] == "scheduled"
    row = env.db.tables[CAMPAIGNS][0]
    assert row["status"] == "scheduled" and row["scheduled_for"] and row["finished_at"] is None


def test_add_to_stopped_calls_only_new_people(env):
    camp = _campaign(status="stopped", stop_reason="client", total_count=1, finished_at="2026-12-03T10:00:00+00:00")
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[CALLS] = [_call(camp["id"], "919840671232", "cancelled")]
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 200
    row = env.db.tables[CAMPAIGNS][0]
    assert (row["status"], row["stop_reason"]) == ("running", None)
    by_phone = {c["phone"]: c["status"] for c in _rows(env, camp["id"])}
    assert by_phone == {"919840671232": "cancelled", "916383269437": "queued"}


def test_stopped_by_monthly_cap_refused_while_cap_reached(env):
    camp = _seed(env, status="stopped", stop_reason="monthly_cap")
    env.db.usage = {"answered": 2000, "rupees": 0}   # cap is 2000
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 409 and "call limit" in res.json()["detail"]
    assert len(_rows(env, camp["id"])) == 2
    env.db.usage = {"answered": 10, "rupees": 0}
    assert _add(env, camp["id"], ["6383269437"]).status_code == 200


def test_add_reopens_if_dispatcher_closed_it(env, monkeypatch):
    camp = _seed(env)
    real = vc._insert_calls

    def insert_then_dispatcher_closes(db, tenant_id, campaign_id, people, batch_id):
        real(db, tenant_id, campaign_id, people, batch_id)
        env.db.tables[CAMPAIGNS][0].update({"status": "done", "finished_at": "2026-12-08T10:00:00+00:00"})

    monkeypatch.setattr(vc, "_insert_calls", insert_then_dispatcher_closes)
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 200 and res.json()["status"] == "running"
    row = env.db.tables[CAMPAIGNS][0]
    assert row["status"] == "running" and row["finished_at"] is None


def test_add_refusals(env):
    draft = _seed(env, status="draft")
    assert _add(env, draft["id"], ["6383269437"]).status_code == 409
    camp = _seed(env)
    everyone_in = _add(env, camp["id"], ["9840671232", "9360855863"])
    assert everyone_in.status_code == 400 and "already in this campaign" in everyone_in.json()["detail"]
    env.tenant = OTHER
    assert _add(env, camp["id"], ["6383269437"]).status_code == 404
    env.tenant = camp["tenant_id"]
    ai = _seed(env, mode="ai")
    assert _add(env, ai["id"], ["6383269437"]).status_code == 403   # AI is off in env.config


def test_add_limit_is_per_add(env):
    camp = _campaign(status="running", total_count=5000)
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[CALLS] = [_call(camp["id"], f"9190000{i:05d}", "done", "no_answer") for i in range(5000)]
    assert _add(env, camp["id"], [f"91800000{i:04d}" for i in range(10)]).status_code == 200
    too_many = _add(env, camp["id"], [f"9170{i:08d}" for i in range(5001)])
    assert too_many.status_code == 400 and "add at most 5,000 at a time" in too_many.json()["detail"]


def test_stop_pressed_while_adding_stands(env, monkeypatch):
    camp = _seed(env)
    real = vc._insert_calls

    def insert_then_client_stops(db, tenant_id, campaign_id, people, batch_id):
        real(db, tenant_id, campaign_id, people, batch_id)
        env.db.tables[CAMPAIGNS][0].update({"status": "stopped", "stop_reason": "client"})

    monkeypatch.setattr(vc, "_insert_calls", insert_then_client_stops)
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 409 and "stopped while adding" in res.json()["detail"]
    new = [c for c in _rows(env, camp["id"]) if c["phone"] == "916383269437"][0]
    assert new["status"] == "cancelled" and env.db.tables[CAMPAIGNS][0]["status"] == "stopped"


# ── results: batches and the "Added" filter ───────────────────────────────────

def _two_batches(env):
    camp = _campaign(status="done", total_count=3)
    cid = camp["id"]
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[BATCHES] = [
        {"id": "b-first", "campaign_id": cid, "tenant_id": camp["tenant_id"], "source_kind": "first",
         "source_name": None, "added_count": 2, "created_at": "2026-12-02T10:00:00+00:00"},
        {"id": "b-csv", "campaign_id": cid, "tenant_id": camp["tenant_id"], "source_kind": "csv",
         "source_name": "chennai-dec.csv", "added_count": 1, "created_at": "2026-12-04T10:00:00+00:00"},
    ]
    env.db.tables[CALLS] = [_call(cid, "919840671232", "done", "interested", batch_id="b-first"),
                            _call(cid, "919360855863", "done", "no_answer", batch_id="b-first"),
                            _call(cid, "916383269437", "done", "interested", batch_id="b-csv", cost_inr=1.2)]
    return cid


def test_get_returns_batches_oldest_first(env):
    cid = _two_batches(env)
    env.db.tables[BATCHES].reverse()   # stored newest first: the route must still sort
    body = env.client.get(f"/vc/{cid}").json()
    first, csv = body["batches"]
    assert (first["id"], first["source_kind"], first["counts"]["interested"], first["counts"]["no_answer"]) == (
        "b-first", "first", 1, 1)
    assert (csv["source_name"], csv["added_count"], csv["counts"]["interested"], csv["cost_inr"]) == (
        "chennai-dec.csv", 1, 1, 1.2)


def test_get_filters_calls_by_batch(env):
    cid = _two_batches(env)
    body = env.client.get(f"/vc/{cid}?batch=b-csv").json()
    assert body["total_calls"] == 1 and body["calls"][0]["batch_id"] == "b-csv"
    assert env.client.get(f"/vc/{cid}?batch=someone-elses").status_code == 400


def test_batches_survive_rpc_failure(env):
    cid = _two_batches(env)
    env.db.fail_rpc = {"voice_campaign_batch_counts"}
    res = env.client.get(f"/vc/{cid}")
    assert res.status_code == 200
    assert [b["counts"]["interested"] for b in res.json()["batches"]] == [0, 0]


# ── review fixes ──────────────────────────────────────────────────────────────

def test_scheduled_campaign_starting_mid_add_keeps_the_new_people(env, monkeypatch):
    """"Pongal offer" is due at 10:00; numbers added at 09:59:58 land as the dispatcher starts it: they are
    called with everyone else, not cancelled as if Stop had been pressed."""
    camp = _seed(env, status="scheduled", scheduled_for=_at_ist(0, 10))
    real = vc._insert_calls

    def insert_then_dispatcher_starts(db, tenant_id, campaign_id, people, batch_id):
        real(db, tenant_id, campaign_id, people, batch_id)
        env.db.tables[CAMPAIGNS][0].update({"status": "running"})

    monkeypatch.setattr(vc, "_insert_calls", insert_then_dispatcher_starts)
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 200 and res.json()["status"] == "running"
    new = [c for c in _rows(env, camp["id"]) if c["phone"] == "916383269437"][0]
    assert new["status"] == "queued"
    assert len(env.dispatched) == 1


def test_stopped_by_ai_minutes_cap_refused_while_minutes_used_up(ai):
    """An AI campaign stopped because this month's AI minutes ran out would be stopped again within a minute and
    its new people cancelled (and then locked out as 'already in it'): refuse while the minutes are used up."""
    env = ai
    camp = _seed(env, status="stopped", stop_reason="ai_monthly_cap", mode="ai")
    env.ai_usage = {"calls": 90, "seconds": 600 * 60, "provider_inr": 0, "line_inr": 0}   # cap is 600 minutes
    res = _add(env, camp["id"], ["6383269437"])
    assert res.status_code == 409 and "AI minutes" in res.json()["detail"]
    assert len(_rows(env, camp["id"])) == 2
    env.ai_usage = {"calls": 9, "seconds": 60 * 60, "provider_inr": 0, "line_inr": 0}
    assert _add(env, camp["id"], ["6383269437"]).status_code == 200
