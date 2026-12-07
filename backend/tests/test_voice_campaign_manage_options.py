"""Bulk Calls: search campaigns and people, rename, move a scheduled start, remove one waiting person.

Example: AstroTamil has 60 campaigns, so "pongal" must find one that no longer shows in the newest 50. Ravi is
still waiting in "New year"; the owner removes him and no later "Call again" may ring him by default.
"""
from datetime import datetime

from app.services.voice_campaign_common import CALLS, CAMPAIGNS
from tests.test_voice_campaign_add_numbers import _at_ist
from tests.test_voice_campaigns_routes import OTHER, TENANT, _call, _campaign, env  # noqa: F401  (env is a fixture)

RAVI, MEENA = "919965560256", "918807233844"


def _seed(env, status="running", **over):
    camp = _campaign(status=status, total_count=2, **over)
    env.db.tables[CAMPAIGNS] = [camp]
    env.db.tables[CALLS] = [_call(camp["id"], RAVI, name="Ravi Kumar"), _call(camp["id"], MEENA, name="Meena")]
    return camp["id"]


def _names(res):
    return sorted(c["name"] for c in res.json()["campaigns"])


# ── search campaigns ──────────────────────────────────────────────────────────

def test_search_finds_an_old_campaign_by_part_of_its_name(env):
    old = _campaign(name="Pongal offer", created_at="2025-01-01T00:00:00+00:00")
    env.db.tables[CAMPAIGNS] = [old] + [_campaign(name=f"Daily {n}") for n in range(55)]
    assert _names(env.client.get("/vc/?q=pongal")) == ["Pongal offer"]


def test_search_treats_percent_underscore_and_star_as_plain_text(env):
    env.db.tables[CAMPAIGNS] = [_campaign(name="50% off"), _campaign(name="500 off"), _campaign(name="a_b"),
                                _campaign(name="axb")]
    assert _names(env.client.get("/vc/", params={"q": "50%"})) == ["50% off"]
    assert _names(env.client.get("/vc/", params={"q": "a_b"})) == ["a_b"]
    assert _names(env.client.get("/vc/", params={"q": "*"})) == _names(env.client.get("/vc/"))


def test_search_never_returns_another_business(env):
    env.db.tables[CAMPAIGNS] = [_campaign(name="Pongal offer", tenant=OTHER)]
    assert _names(env.client.get("/vc/?q=pongal")) == []


# ── search one person in the results ─────────────────────────────────────────

def test_find_a_person_by_part_of_the_number_however_it_is_typed(env):
    cid = _seed(env)
    body = env.client.get(f"/vc/{cid}", params={"q": "+91 99655"}).json()
    assert (body["total_calls"], body["calls"][0]["phone"]) == (1, RAVI)


def test_find_a_person_by_name(env):
    cid = _seed(env)
    assert env.client.get(f"/vc/{cid}?q=meen").json()["calls"][0]["phone"] == MEENA


# ── rename and move the start time ───────────────────────────────────────────

def test_rename_keeps_everything_else(env):
    cid = _seed(env, "done")
    res = env.client.patch(f"/vc/{cid}", json={"name": "  Diwali  "})
    assert res.status_code == 200
    assert (env.db.tables[CAMPAIGNS][0]["name"], env.db.tables[CAMPAIGNS][0]["status"]) == ("Diwali", "done")


def test_rename_refuses_an_empty_name_and_another_business(env):
    cid = _seed(env)
    assert env.client.patch(f"/vc/{cid}", json={"name": "   "}).status_code == 400
    assert env.client.patch(f"/vc/{cid}", json={}).status_code == 400
    env.tenant = OTHER
    assert env.client.patch(f"/vc/{cid}", json={"name": "Mine now"}).status_code == 404
    assert env.db.tables[CAMPAIGNS][0]["name"] == "New year offer"


def test_move_the_start_of_a_scheduled_campaign(env):
    cid = _seed(env, "scheduled", scheduled_for=_at_ist(1, 10))
    later = _at_ist(2, 11)
    res = env.client.patch(f"/vc/{cid}", json={"scheduled_for": later})
    assert res.status_code == 200
    stored = env.db.tables[CAMPAIGNS][0]["scheduled_for"]
    assert datetime.fromisoformat(stored) == datetime.fromisoformat(later)


def test_a_start_time_cannot_be_set_once_calling_began(env):
    cid = _seed(env, "running")
    res = env.client.patch(f"/vc/{cid}", json={"scheduled_for": _at_ist(1, 10)})
    assert res.status_code == 409


def test_a_start_time_outside_calling_hours_is_refused(env):
    cid = _seed(env, "scheduled")
    assert env.client.patch(f"/vc/{cid}", json={"scheduled_for": _at_ist(1, 23)}).status_code == 400


# ── remove one waiting person ────────────────────────────────────────────────

def test_remove_a_waiting_person_and_only_them(env):
    cid = _seed(env)
    ravi = env.db.tables[CALLS][0]
    res = env.client.post(f"/vc/{cid}/calls/{ravi['id']}/remove")
    assert res.status_code == 200
    assert [(c["status"], c.get("hangup_reason")) for c in env.db.tables[CALLS]] == [("cancelled", "removed"),
                                                                                  ("queued", None)]


def test_a_removed_person_is_not_offered_as_never_called(env):
    cid = _seed(env)
    env.client.post(f"/vc/{cid}/calls/{env.db.tables[CALLS][0]['id']}/remove")
    env.db.tables[CALLS][1]["status"] = "cancelled"   # Meena was stopped, not removed
    assert env.client.get(f"/vc/{cid}/call-again/preview").json()["never_called"] == 1


def test_removing_a_repeat_call_keeps_them_out_of_never_called_too(env):
    """Ravi was never reached in round one, then removed from round two. The database trigger brings his
    round-one row back; it must carry the same mark."""
    cid = _seed(env)
    first = _call(cid, RAVI, "cancelled", replaced_at="2026-12-07T10:00:00+00:00")
    repeat = _call(cid, RAVI, replaces_id=first["id"])
    env.db.tables[CALLS] = [first, repeat]
    assert env.client.post(f"/vc/{cid}/calls/{repeat['id']}/remove").status_code == 200
    assert env.db.tables[CALLS][0]["hangup_reason"] == "removed"


def test_a_call_already_ringing_cannot_be_removed(env):
    cid = _seed(env)
    env.db.tables[CALLS][0]["status"] = "dialing"
    res = env.client.post(f"/vc/{cid}/calls/{env.db.tables[CALLS][0]['id']}/remove")
    assert res.status_code == 409
    assert env.db.tables[CALLS][0]["status"] == "dialing"


def test_remove_does_not_reach_another_business_or_campaign(env):
    cid = _seed(env)
    other = _campaign(status="running")
    env.db.tables[CAMPAIGNS].append(other)
    ravi = env.db.tables[CALLS][0]["id"]
    assert env.client.post(f"/vc/{other['id']}/calls/{ravi}/remove").status_code == 404
    env.tenant = OTHER
    assert env.client.post(f"/vc/{cid}/calls/{ravi}/remove").status_code == 404
    assert env.db.tables[CALLS][0]["status"] == "queued"
    assert env.db.tables[CALLS][0]["tenant_id"] == TENANT
