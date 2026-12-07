"""Bulk Calls: call the same people again inside one campaign, and hide a campaign (migration 382).

Example: AstroTamil's "New year" finished with 40 no answer, 15 never called, 50 not interested, 15 interested.
"Call again" with the first two ticked queues 55 people in the same campaign. The first round's rows stay for
the bill; the campaign still counts 120 people.
"""
from app.routes import voice_campaigns as vc
from app.services.voice_campaign_common import BATCHES, CALLS, CAMPAIGNS
from tests.test_voice_campaign_add_numbers import _add, _at_ist
from tests.test_voice_campaigns_routes import OTHER, TENANT, _call, _campaign, env  # noqa: F401  (env is a fixture)

NO_ANSWER_P, NEVER_P, NOT_P, YES_P, STOPPED_P = (f"91900000000{n}" for n in range(1, 6))


def _seed(env, status="done", **over):
    camp = _campaign(status=status, total_count=5, **over)
    cid = camp["id"]
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[CALLS] = [
        _call(cid, NO_ANSWER_P, "done", "no_answer"),
        _call(cid, NEVER_P, "cancelled"),
        _call(cid, NOT_P, "done", "not_interested", cost_inr=0.5),
        _call(cid, YES_P, "done", "interested", cost_inr=0.39),
        _call(cid, STOPPED_P, "done", "no_answer"),
    ]
    env.db.tables["leads"] = [{"id": "lead-stop", "tenant_id": TENANT, "phone": STOPPED_P, "do_not_call": True}]
    return cid


def _again(env, cid, groups=("no_answer", "never_called"), **over):
    return env.client.post(f"/vc/{cid}/call-again", json={"groups": list(groups), **over})


def _current(env, cid):
    return {c["phone"]: c["status"] for c in env.db.tables[CALLS]
            if c["campaign_id"] == cid and not c.get("replaced_at")}


def test_preview_counts_each_group_without_do_not_call(env):
    cid = _seed(env)
    body = env.client.get(f"/vc/{cid}/call-again/preview").json()
    assert body == {"no_answer": 1, "never_called": 1, "not_interested": 1, "interested": 1}


def test_call_again_queues_new_rows_and_keeps_the_old_ones(env):
    cid = _seed(env)
    res = _again(env, cid)
    assert res.status_code == 200
    assert (res.json()["status"], res.json()["added"]) == ("running", 2)
    assert _current(env, cid) == {NO_ANSWER_P: "queued", NEVER_P: "queued", NOT_P: "done",
                                  YES_P: "done", STOPPED_P: "done"}
    assert len(env.db.tables[CALLS]) == 7   # the two old rows are still there
    batch = env.db.tables[BATCHES][-1]
    assert (batch["source_kind"], batch["added_count"]) == ("again", 2)
    assert len(env.dispatched) == 1


def test_call_again_can_include_people_who_answered(env):
    cid = _seed(env)
    assert _again(env, cid, ["interested"]).json()["added"] == 1
    assert _current(env, cid)[YES_P] == "queued"


def test_results_show_each_person_once_and_a_round_shows_its_own(env):
    cid = _seed(env)
    batch_id = _again(env, cid).json()["batch_id"]
    everyone = env.client.get(f"/vc/{cid}").json()
    assert everyone["total_calls"] == 5
    assert everyone["campaign"]["counts"]["queued"] == 2
    assert everyone["campaign"]["cost_inr"] == 0.89
    assert env.client.get(f"/vc/{cid}?batch={batch_id}").json()["total_calls"] == 2


def test_adding_numbers_after_call_again_counts_people_not_rows(env):
    cid = _seed(env)
    _again(env, cid)
    assert _add(env, cid, ["6383269437"]).status_code == 200
    assert env.db.tables[CAMPAIGNS][0]["total_count"] == 6


def test_call_again_later_schedules(env):
    cid = _seed(env)
    late = _again(env, cid, scheduled_for=_at_ist(2, 23))
    assert late.status_code == 400 and len(env.db.tables[CALLS]) == 5
    res = _again(env, cid, scheduled_for=_at_ist(2, 10))
    assert res.json()["status"] == "scheduled" and env.dispatched == []


def test_call_again_refusals(env):
    cid = _seed(env, status="running")
    assert _again(env, cid).status_code == 409
    cid = _seed(env)
    assert _again(env, cid, []).status_code == 422
    assert _again(env, cid, ["everyone"]).status_code == 422
    env.db.tables[CALLS] = [_call(cid, YES_P, "done", "interested")]
    nobody = _again(env, cid)
    assert nobody.status_code == 400 and "nobody" in nobody.json()["detail"].lower()
    env.tenant = OTHER
    assert _again(env, cid).status_code == 404


def test_call_again_refused_while_the_month_limit_is_reached(env):
    cid = _seed(env, status="stopped", stop_reason="monthly_cap")
    env.db.usage = {"answered": 2000, "rupees": 0}
    res = _again(env, cid)
    assert res.status_code == 409 and "call limit" in res.json()["detail"]
    assert len(env.db.tables[CALLS]) == 5


def test_call_again_that_cannot_save_changes_nothing(env):
    cid = _seed(env)
    env.db.fail_rpc = {"voice_campaign_call_again"}
    assert _again(env, cid).status_code == 500
    assert not env.db.tables.get(BATCHES)
    assert env.db.tables[CAMPAIGNS][0]["status"] == "done"


def test_hide_and_show_again(env):
    cid = _seed(env)
    assert env.client.post(f"/vc/{cid}/hide", json={"hidden": True}).status_code == 200
    listed = env.client.get("/vc/").json()
    assert listed["campaigns"] == [] and listed["hidden_count"] == 1
    assert [c["id"] for c in env.client.get("/vc/?hidden=true").json()["campaigns"]] == [cid]
    assert env.client.post(f"/vc/{cid}/hide", json={"hidden": False}).status_code == 200
    assert env.client.get("/vc/").json()["hidden_count"] == 0


def test_hide_refused_while_calls_are_planned(env):
    for status in ("running", "scheduled", "draft"):
        cid = _seed(env, status=status)
        assert env.client.post(f"/vc/{cid}/hide", json={"hidden": True}).status_code == 409
    env.tenant = OTHER
    assert env.client.post(f"/vc/{_seed(env)}/hide", json={"hidden": True}).status_code == 404


def test_month_limit_blocks_a_finished_campaign_too(env):
    cid = _seed(env)                              # finished normally, not stopped by the limit
    env.db.usage = {"answered": 2000, "rupees": 0}   # used up since, by other campaigns
    res = _again(env, cid)
    assert res.status_code == 409 and "call limit" in res.json()["detail"]
    assert _add(env, cid, ["6383269437"]).status_code == 409
    assert len(env.db.tables[CALLS]) == 5


def test_a_failure_after_queuing_leaves_nobody_waiting(env, monkeypatch):
    cid = _seed(env)

    def broken(*_args):
        raise RuntimeError("database went away")

    monkeypatch.setattr(vc, "_reopen", broken)
    res = _again(env, cid)
    assert res.status_code == 500
    assert "queued" not in _current(env, cid).values()


def test_discard_only_takes_a_draft(env):
    cid = _seed(env, status="draft")
    env.db.tables[CALLS] = [_call(cid, NEVER_P, "queued")]
    assert env.client.post(f"/vc/{cid}/discard").status_code == 200
    row = env.db.tables[CAMPAIGNS][0]
    assert row["status"] == "stopped" and row["hidden_at"]
    assert env.db.tables[CALLS][0]["status"] == "cancelled"


def test_discard_never_stops_a_campaign_a_teammate_started(env):
    for status in ("running", "scheduled", "done"):
        cid = _seed(env, status=status)
        assert env.client.post(f"/vc/{cid}/discard").status_code == 409
        assert env.db.tables[CAMPAIGNS][0]["status"] == status
    env.tenant = OTHER
    assert env.client.post(f"/vc/{_seed(env, status='draft')}/discard").status_code == 404
