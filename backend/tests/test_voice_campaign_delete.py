"""Bulk Calls: tick several campaigns and delete them.

Example: AstroTamil has "Pongal offer" (done), "New year" (draft) and "Diwali" (calling now). The owner ticks all
three: the first two leave every screen, "Diwali" is refused, and Pongal's calls stay in the database so this
month's answered count and rupees do not change.
"""
import uuid

import pytest
from fastapi import HTTPException

from app.routes import voice_campaigns as vc
from app.services.voice_campaign_common import CALLS, CAMPAIGNS
from tests.test_voice_campaigns_routes import OTHER, TENANT, _call, _campaign, env  # noqa: F401  (env is a fixture)

RAVI = "919965560256"


def _put(env, *camps):
    env.db.tables[CAMPAIGNS] = list(camps)
    env.db.tables[CALLS] = [_call(c["id"], RAVI) for c in camps]
    return [c["id"] for c in camps]


def _delete(env, *ids):
    return env.client.post("/vc/delete", json={"ids": list(ids)})


def _row(env, cid):
    return next(c for c in env.db.tables[CAMPAIGNS] if c["id"] == cid)


def _call_status(env, cid):
    return [c["status"] for c in env.db.tables[CALLS] if c["campaign_id"] == cid]


def test_finished_stopped_and_draft_ones_leave_the_list_but_keep_their_calls(env):
    ids = _put(env, _campaign(status="done"), _campaign(status="stopped"), _campaign(status="draft"))
    res = _delete(env, *ids)
    assert res.status_code == 200
    assert (sorted(res.json()["deleted"]), res.json()["skipped"]) == (sorted(ids), 0)
    assert env.client.get("/vc/").json() == {"campaigns": [], "hidden_count": 0}
    assert len(env.db.tables[CALLS]) == 3 and len(env.db.tables[CAMPAIGNS]) == 3
    assert all(_row(env, cid)["deleted_at"] and _row(env, cid)["status"] == "stopped" for cid in ids)
    assert _call_status(env, ids[2]) == ["cancelled"]   # the draft's waiting person is not left in the queue


def test_running_and_scheduled_ones_are_left_alone(env):
    done, running, scheduled = _put(env, _campaign(status="done"), _campaign(status="running"),
                                    _campaign(status="scheduled"))
    res = _delete(env, done, running, scheduled)
    assert (res.json()["deleted"], res.json()["skipped"]) == ([done], 2)
    assert (_row(env, running)["status"], _row(env, scheduled)["status"]) == ("running", "scheduled")
    assert _call_status(env, running) == ["queued"] and not _row(env, running).get("deleted_at")


def test_another_business_cannot_delete_it(env):
    (cid,) = _put(env, _campaign(status="done"))
    env.tenant = OTHER
    assert _delete(env, cid).json() == {"deleted": [], "skipped": 1}
    assert not _row(env, cid).get("deleted_at") and _call_status(env, cid) == ["queued"]


def test_a_hidden_one_can_be_deleted_and_is_no_longer_counted(env):
    (cid,) = _put(env, _campaign(status="done", hidden_at="2026-12-01T00:00:00+00:00"))
    assert env.client.get("/vc/").json()["hidden_count"] == 1
    _delete(env, cid)
    assert env.client.get("/vc/?hidden=true").json() == {"campaigns": [], "hidden_count": 0}


@pytest.mark.parametrize("method, path, body", [
    ("get", "", None),
    ("post", "/hide", {"hidden": False}),
    ("post", "/start", None),
    ("post", "/stop", None),
    ("patch", "", {"name": "Back again"}),
    ("post", "/call-again", {"groups": ["no_answer"]}),
    ("post", "/numbers", {"phones": ["9965560256"]}),
])
def test_a_deleted_campaign_cannot_be_opened_or_changed(env, method, path, body):
    (cid,) = _put(env, _campaign(status="done"))
    _delete(env, cid)
    res = env.client.request(method.upper(), f"/vc/{cid}{path}", json=body)
    assert res.status_code == 404
    assert _row(env, cid)["name"] == "New year offer"


@pytest.mark.parametrize("seen_as", ["done", "stopped"])
def test_a_call_again_that_loses_to_a_delete_never_starts_calling(env, seen_as):
    """The teammate's "Call again" had already read the campaign, then the owner deleted it."""
    (cid,) = _put(env, _campaign(status=seen_as))
    _delete(env, cid)
    batch = str(uuid.uuid4())
    env.db.tables[CALLS].append(_call(cid, "918807233844", batch_id=batch))
    with pytest.raises(HTTPException) as refused:
        vc._reopen(env.db, TENANT, cid, seen_as, None, batch, "Not called.")
    assert refused.value.status_code == 409
    assert _row(env, cid)["status"] == "stopped"
    assert env.db.tables[CALLS][-1]["status"] == "cancelled"


@pytest.mark.parametrize("ids", [[], ["not-an-id"], [str(uuid.uuid4()) for _ in range(51)]])
def test_a_bad_list_is_refused(env, ids):
    assert env.client.post("/vc/delete", json={"ids": ids}).status_code == 422


def test_view_only_staff_cannot_delete(env):
    (cid,) = _put(env, _campaign(status="done"))
    del env.client.app.dependency_overrides[vc.require_manage]
    assert _delete(env, cid).status_code in (401, 403)
    assert not _row(env, cid).get("deleted_at")


def test_a_recording_is_no_longer_counted_as_used_by_a_deleted_campaign(env):
    rid = str(uuid.uuid4())
    kept, gone = _put(env, _campaign(status="done", recording_id=rid), _campaign(status="done", recording_id=rid))
    _delete(env, gone)
    assert vc._used_counts(env.db, TENANT, [rid]) == {rid: 1}
