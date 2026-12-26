"""Test setups stay apart: from each other, from other logins and businesses, and from the live character."""
from __future__ import annotations

import asyncio
import dataclasses
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytest.importorskip("mem0")

from app.companion import engine, playground, playground_setups, release_b_bootstrap as boot, release_b_runtime, store
from app.companion.config_catalog import get_model
from app.companion.gateway import interface as gateway, ledger
from app.companion.models import AppTool, ToolResult
from app.companion.release_b_engines.contract import Owner
from app.routes import companions
from tests.test_playground_setups import (DEEP, ENGINE, LIVE_SETUP, LUNA, SAID, SWAPPED, world)  # noqa: F401
from tests.test_release_b_gateway import ADMIN, OWNER_A
from tests.test_release_b_startup import PICKS
from tests.test_release_b_startup import NOW, env  # noqa: F401


REFUSED = (release_b_runtime.ReleaseBDispatchBlockedError, PermissionError, gateway.GatewayError, ledger.LedgerError)


def code(res):
    return res.json()["detail"]["code"]


def test_compare_shares_nothing_and_a_retry_never_bills_twice(world):
    made = world.create("compare", a=LIVE_SETUP, b=SWAPPED)
    session = made["session"]["id"]
    assert made["estimate"]["setups"] == 2
    assert "Both setups use your AI budget." in made["estimate"]["notices"]
    assert world.say(session, "a").json()["reply"]
    assert world.learn(session, "a").status == "stored"
    a, b = world.person(session, "a")["id"], world.person(session, "b")["id"]
    assert world.memories(world.test_id(session, "a"), a)
    assert world.memories(world.test_id(session, "b"), b) == []
    assert world.memories(world.test_id(session, "b"), a) == []
    assert world.activity(session, "b")["spend"] == []
    before = len(world.net.requests)
    again = world.say(session, "a")
    assert again.status_code == 409 and code(again) == "already_answered"
    playground_setups._RUNNING.add(("tenant-a", world.test_id(session, "b")))
    try:
        busy = world.say(session, "b")
        assert busy.status_code == 409 and code(busy) == "busy"
        assert world.http.delete(f"{world.base}/{session}").status_code == 409
    finally:
        playground_setups._RUNNING.clear()
    assert len(world.net.requests) == before, "a refused turn still called a model"


def test_b_failing_leaves_a_alone_and_unknown_usage_is_null_not_zero(world):
    session = world.create("compare", a=LIVE_SETUP, b=SWAPPED)["session"]["id"]
    assert world.say(session, "a").json()["reply"]
    world.net.broken = {LUNA}
    res = world.say(session, "b").json()
    assert res["reply"] is None and res["problem"], res
    seen = world.http.get(world.base).json()["sessions"][0]["sides"]
    assert [s["turns"] for s in seen] == [1, 0]
    failed = world.activity(session, "b")
    reply = [r for r in failed["spend"] if r["role"] == "reply"]
    assert reply and reply[0]["input_tokens"] is None and reply[0]["output_tokens"] is None, reply
    if reply[0]["cost_state"] != "final":
        assert reply[0]["cost_usd"] is None and failed["total_cost_usd"] is None


def test_another_login_and_another_business_get_404(world):
    session = world.create()["session"]["id"]
    for who in ({"user_id": "owner-a2"}, {"tenant_id": "tenant-b", "user_id": "owner-a"}):
        mine = dict(world.ctx)
        world.ctx.update(who)
        before = len(world.net.requests)
        assert world.say(session, "s").status_code == 404
        assert world.http.delete(f"{world.base}/{session}").status_code == 404
        assert world.http.post(f"{world.base}/{session}/reset", json={}).status_code == 404
        assert world.http.post(f"{world.base}/{session}/new-chat", json={}).status_code == 404
        assert world.http.post(f"{world.base}/{session}/estimate", json={}).status_code == 404
        assert world.http.patch(f"{world.base}/{session}", json={"setup": LIVE_SETUP}).status_code == 404
        assert world.http.get(f"{world.base}/{session}/sides/s/activity").status_code == 404
        if who.get("tenant_id") is None:
            assert world.http.get(world.base).json()["sessions"] == []
        assert len(world.net.requests) == before
        world.ctx = mine
    assert len(world.http.get(world.base).json()["sessions"]) == 1


def test_writer_change_keeps_memories_engine_of_new_chat_and_reset_late_save(world):
    session = world.create()["session"]["id"]
    assert world.say(session, "s").json()["reply"]
    person = world.person(session, "s")["id"]
    old_id = world.test_id(session, "s")
    other_writer = {**SWAPPED, "writer_model_id": LUNA}
    # still queued: neither a writer change nor a new chat may run
    held = world.svc.service.run_once
    world.svc.service.run_once = lambda *a, **k: None
    try:
        for res in (world.http.patch(f"{world.base}/{session}", json={"setup": other_writer}),
                    world.http.post(f"{world.base}/{session}/new-chat", json={})):
            assert res.status_code == 409 and code(res) == "saving", res.text
    finally:
        world.svc.service.run_once = held
    assert world.learn(session, "s").status == "stored"
    kept = world.memories(old_id, person)
    res = world.http.patch(f"{world.base}/{session}", json={"setup": other_writer}).json()
    assert res["memories"] == "kept" and res["session"]["id"] == session, res
    assert any("writer changed" in n for n in res["estimate"]["notices"])
    assert world.memories(old_id, person) == kept and kept
    chat = world.http.post(f"{world.base}/{session}/new-chat", json={}).json()["session"]["sides"][0]
    assert chat["turns"] == 0 and chat["messages"] == []
    assert world.memories(old_id, person) == kept
    # queue one more save, then reset: the late save must land nowhere
    start = len(world.net.requests)
    assert world.say(session, "s", "FACT[Lives in Salem]").json()["reply"]
    assert world.sent(start)[0] == [LUNA]
    fresh = world.http.post(f"{world.base}/{session}/reset", json={}).json()["session"]
    assert fresh["id"] != session and fresh["sides"][0]["setup"]["writer_model_id"] == LUNA
    before = len(world.net.requests)
    result = world.svc.service.run_once("w", only=Owner("tenant-a", old_id, person))
    assert result.status != "stored" and len(world.net.requests) == before
    assert world.memories(old_id, person) == [] == world.memories(world.cid, person)
    assert world.svc.config_store.get_agent_config_internal("tenant-a", old_id) is None
    assert world.http.delete(f"{world.base}/{session}").status_code == 404


def test_the_budget_cap_refuses_a_test_call(world):
    session = world.create()["session"]["id"]
    world.svc.config_store.put_policy(dataclasses.replace(
        world.svc.config_store.get_policy_internal("tenant-a"), daily_limit_usd_pico=1), ADMIN)
    before = len(world.net.requests)
    res = world.say(session, "s").json()
    assert res["reply"] is None and res["problem"], res
    assert len(world.net.requests) == before and res["models_used"] == []


def test_models_that_are_not_allowed_are_refused_by_name_and_nothing_is_saved(world):
    for bad in ("google/gemini-3.8-flash", "", "nobody/nothing"):
        res = world.http.post(world.base, json={"mode": "single",
                                                "setups": {"s": {**SWAPPED, "reply_model_id": bad}}})
        assert res.status_code == 422 and code(res) == "model_not_allowed", res.text
        name = {"google/gemini-3.8-flash": "Gemini 3.8 Flash", "": "No model"}.get(bad, "That model")
        assert res.json()["detail"]["message"].startswith(name + " can't"), res.text
    res = world.http.post(world.base, json={"mode": "compare", "setups": {
        "a": SWAPPED, "b": {**SWAPPED, "writer_model_id": "nobody/nothing"}}})
    assert res.status_code == 422
    assert world.db.rows("companion_end_users") == []
    assert [a for _, a in world.svc.config_store.list_agent_keys() if a.startswith("pgt_")] == []


def test_test_people_are_hidden_and_deleting_the_character_erases_them(world):
    session = world.create("compare", a=LIVE_SETUP, b=SWAPPED)["session"]["id"]
    world.say(session, "a")
    assert asyncio.run(store.list_test_people("tenant-a", world.cid)) == []
    listed = asyncio.run(store.list_people("tenant-a", world.cid))
    assert ":pg:" not in str(listed)
    ids = [world.test_id(session, s) for s in "ab"]
    asyncio.run(playground_setups.erase_all_for_character("tenant-a", world.cid))
    for test_id in ids:
        assert world.svc.config_store.get_agent_config_internal("tenant-a", test_id) is None
    assert world.http.get(world.base).json()["sessions"] == []
    assert world.svc.config_store.get_agent_config_internal("tenant-a", world.cid) is not None


def test_a_live_reply_during_a_test_reply_runs_on_live_settings(world):
    session = world.create()["session"]["id"]
    done = []

    def live_turn():
        async def go():
            return await engine.reply(world.cid, "tenant-a", "customer-1", "Vanakkam")
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(1) as pool:   # its own thread: no playground context
            done.append(pool.submit(asyncio.run, go()).result(timeout=20))
    world.net.during_reply = live_turn
    assert world.say(session, "s").json()["reply"]
    assert done and done[0].text
    assert sorted(world.sent()[0]) == sorted([LUNA, DEEP])
    live_rows = world.svc.ledger.list_for_agent("tenant-a", world.cid)
    assert {r["model_id"] for r in live_rows if r["role"] == "reply"} == {DEEP}
    test_rows = world.svc.ledger.list_for_agent("tenant-a", world.test_id(session, "s"))
    assert {r["model_id"] for r in test_rows if r["role"] == "reply"} == {LUNA}


def test_with_the_settings_screens_switched_off_the_routes_answer_404(world, monkeypatch):
    import uuid

    from fastapi.testclient import TestClient

    from app.main import app, get_current_user
    from app.routes import playground_setups as routes, release_b_config
    monkeypatch.setitem(app.dependency_overrides, routes.require_companions_manage, lambda: dict(world.ctx))
    monkeypatch.setitem(app.dependency_overrides, release_b_config.require_companions_manage, lambda: dict(world.ctx))
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: {"id": "owner-a"})
    url = f"/api/v1/companions/{uuid.UUID(world.cid)}/playground-setups"
    client = TestClient(app)
    assert client.get(url).status_code == 404
    from dataclasses import replace

    from app.companion.agent_config import Actor

    current = world.svc.config_store.get_policy_internal(world.ctx["tenant_id"])
    world.svc.config_store.put_policy(replace(current, settings_enabled=True), Actor("operator", "system_admin"))
    assert client.get(url).status_code == 200
    assert len(routes.router.routes) == 10 and all(
        routes.require_companions_manage in [d.call for d in r.dependant.dependencies] for r in routes.router.routes)


# --- a reply that is running keeps the models it started with -------------------------------------

def _turn(world):
    eff = world.svc.config_store.resolve_effective("tenant-a", world.cid)
    return world.svc.runtime.create_turn_session(
        tenant_id="tenant-a", companion={"id": world.cid, "tenant_id": "tenant-a"}, conversation={"id": "conv-r"},
        end_user_id="person-r", message="hi", observation_at=NOW, effective=eff)


def _ask(turn):
    return asyncio.run(turn.chat([{"role": "system", "content": "Be kind."}, {"role": "user", "content": "hi"}]))


def _save_live(world, **patch):
    row = world.svc.config_store.get_agent_config_internal("tenant-a", world.cid)
    world.svc.config_store.update_agent_config("tenant-a", world.cid, {**patch, "preset_id": "custom"}, OWNER_A,
                                               expected_version=row.config_version)


def test_settings_saved_mid_reply_do_not_change_its_model_or_backups(world, monkeypatch):
    world.svc.config_store.put_policy(dataclasses.replace(
        world.svc.config_store.get_policy_internal("tenant-a"), allow_fallbacks=True), ADMIN)
    _save_live(world, reply_fallback_chain=[LUNA])
    turn = _turn(world)
    _save_live(world, reply_model_id=LUNA, reply_fallback_chain=[])
    used, real = [], world.svc.runtime.gateway.dispatch
    monkeypatch.setattr(world.svc.runtime.gateway, "dispatch",
                        lambda req, **kw: (used.append(kw["agent"]), real(req, **kw))[1])
    _ask(turn)
    assert world.sent()[0] == [DEEP]
    assert (used[0].reply_model_id, tuple(used[0].reply_fallback_chain)) == (DEEP, (LUNA,))


def test_a_model_disallowed_mid_reply_is_still_refused(world):
    turn = _turn(world)
    _save_live(world, reply_model_id=LUNA)
    world.svc.config_store.put_policy(dataclasses.replace(
        world.svc.config_store.get_policy_internal("tenant-a"), allowed_reply_models=(LUNA,)), ADMIN)
    with pytest.raises(REFUSED):
        _ask(turn)
    assert world.sent()[0] == []


def test_the_budget_cap_still_applies_to_a_reply_already_running(world):
    turn = _turn(world)
    _save_live(world, reply_model_id=LUNA)
    world.svc.config_store.put_policy(dataclasses.replace(
        world.svc.config_store.get_policy_internal("tenant-a"), daily_limit_usd_pico=1), ADMIN)
    with pytest.raises(REFUSED):
        _ask(turn)
    assert world.sent()[0] == []


def test_changing_the_engine_or_a_comparison(world):
    compare = world.create("compare", a=LIVE_SETUP, b=SWAPPED)["session"]["id"]
    res = world.http.patch(f"{world.base}/{compare}", json={"setup": LIVE_SETUP})
    assert res.status_code == 409 and code(res) == "not_applicable"


def test_a_tool_turn_resumes_on_the_test_settings(world):
    session = world.create()["session"]["id"]
    world.net.ask_tool = "get_plan"
    person = world.person(session, "s")
    test_id = world.test_id(session, "s")

    async def go():
        with playground.use(playground.Overrides(test_agent_id=test_id)):
            first = await engine.reply(world.cid, "tenant-a", person["external_user_id"], "my plan?",
                                       tools=[AppTool(name="get_plan", description="The person's plan")])
        assert first.status != "done", first
        return await engine.continue_reply(first.turn_id, "tenant-a",
                                           [ToolResult(id="call-1", output={"plan": "gold"})])
    done = asyncio.run(go())
    assert done.text and world.sent()[0] == [LUNA, LUNA]
    assert world.svc.ledger.list_for_agent("tenant-a", world.cid) == []


def test_three_setups_at_most_and_week_old_ones_go(world):
    made = [world.create()["session"]["id"] for _ in range(4)]
    listed = [s["id"] for s in world.http.get(world.base).json()["sessions"]]
    assert sorted(listed) == sorted(made[1:])
    assert world.svc.config_store.get_agent_config_internal("tenant-a", world.test_id(made[0], "s")) is None
    for row in world.db.rows("companion_end_users"):
        row["first_seen_at"] = "2026-01-01T00:00:00+00:00"
    newest = world.create()["session"]["id"]
    assert [s["id"] for s in world.http.get(world.base).json()["sessions"]] == [newest]


def test_a_character_on_the_old_memory_answers_not_applicable(world):
    world.svc.config_store.delete_agent_config("tenant-a", world.cid)
    res = world.http.get(world.base)
    assert res.status_code == 409 and code(res) == "not_applicable"


# --- one piece of work at a time on a session -----------------------------------------------------

def _chat_during(world, session, monkeypatch, owner, name):
    """Sends a chat from inside the named step; returns the codes it was refused with."""
    real, seen = getattr(owner, name), []

    async def step(*args, **kwargs):
        try:
            await playground_setups.chat(world.ctx, {"id": world.cid}, session, "s", "hi", 0)
        except playground_setups.SetupError as exc:
            seen.append(exc.code)
        return await real(*args, **kwargs)

    monkeypatch.setattr(owner, name, step)
    return seen


@pytest.mark.parametrize("action", ["change", "new-chat", "reset"])
def test_a_chat_that_starts_during_other_work_is_busy(world, monkeypatch, action):
    session = world.create()["session"]["id"]
    owner, name = {"change": (playground_setups, "_refuse_if_saving"), "new-chat": (store, "clear_test_chat"),
                   "reset": (playground_setups, "create")}[action]
    seen = _chat_during(world, session, monkeypatch, owner, name)
    url = f"{world.base}/{session}"
    res = (world.http.patch(url, json={"setup": LIVE_SETUP}) if action == "change"
           else world.http.post(f"{url}/{action}", json={}))
    assert res.status_code == 200, res.text
    assert seen == ["busy"] and world.sent()[0] == [] and not playground_setups._RUNNING


@pytest.mark.parametrize("action", ["engine", "reset"])
def test_a_failed_create_keeps_the_old_session(world, monkeypatch, action):
    ids = [world.create()["session"]["id"] for _ in range(3)]
    assert world.say(ids[0], "s").json()["reply"]
    world.learn(ids[0], "s")
    person = world.person(ids[0], "s")["id"]

    def down(*a, **k):
        raise playground_setups.SetupError(503, "not_applicable", "down")

    monkeypatch.setattr(playground_setups, "_create_row", down)
    url = f"{world.base}/{ids[0]}"
    if action == "engine":   # only one engine exists today, so pretend the saved one was another
        real = playground_setups._change_row
        monkeypatch.setattr(playground_setups, "_change_row",
                            lambda *a: dataclasses.replace(real(*a), engine="card"))
        res = world.http.patch(url, json={"setup": LIVE_SETUP})
    else:
        res = world.http.post(f"{url}/reset", json={})
    assert res.status_code == 503, res.text
    listed = [s["id"] for s in world.http.get(world.base).json()["sessions"]]
    assert sorted(listed) == sorted(ids) and world.memories(world.test_id(ids[0], "s"), person)


@pytest.mark.parametrize("fails", ["settings", "person_b", "making_room"])
def test_a_failed_fourth_setup_erases_nothing_and_leaves_nothing_behind(world, monkeypatch, fails):
    ids = [world.create()["session"]["id"] for _ in range(3)]
    assert world.say(ids[0], "s").json()["reply"]
    world.learn(ids[0], "s")
    person = world.person(ids[0], "s")["id"]
    people = {r["external_user_id"] for r in world.db.rows("companion_end_users")}
    agents = set(world.svc.config_store.list_agent_keys())

    def down(*a, **k):
        raise playground_setups.SetupError(503, "not_applicable", "down")

    async def down_async(*a, **k):
        down()

    if fails == "settings":
        monkeypatch.setattr(playground_setups, "_create_row", down)
    elif fails == "making_room":
        monkeypatch.setattr(playground_setups, "_erase_held", down_async)
    else:
        real = store.find_or_create_end_user

        async def second_person_fails(tenant, external_id, *a, **k):
            if ":b:" in external_id:
                down()
            return await real(tenant, external_id, *a, **k)

        monkeypatch.setattr(store, "find_or_create_end_user", second_person_fails)
    res = world.http.post(world.base, json={"mode": "compare", "setups": {"a": LIVE_SETUP, "b": SWAPPED}})
    assert res.status_code == 503, res.text
    # Forgetting keeps an emptied row stamped forgotten_at, as every other erase does.
    assert {r["external_user_id"] for r in world.db.rows("companion_end_users") if not r.get("forgotten_at")} == people
    assert sorted(s["id"] for s in world.http.get(world.base).json()["sessions"]) == sorted(ids)
    assert set(world.svc.config_store.list_agent_keys()) == agents
    assert world.memories(world.test_id(ids[0], "s"), person)


def test_an_engine_change_and_a_reset_with_three_sessions_replace_only_their_own(world, monkeypatch):
    ids = [world.create()["session"]["id"] for _ in range(3)]
    new = world.http.post(f"{world.base}/{ids[1]}/reset", json={}).json()["session"]["id"]
    real = playground_setups._change_row
    monkeypatch.setattr(playground_setups, "_change_row", lambda *a: dataclasses.replace(real(*a), engine="card"))
    res = world.http.patch(f"{world.base}/{ids[2]}", json={"setup": LIVE_SETUP}).json()
    assert res["memories"] == "fresh"
    listed = [s["id"] for s in world.http.get(world.base).json()["sessions"]]
    assert sorted(listed) == sorted([ids[0], new, res["session"]["id"]])


def test_a_save_waiting_for_a_retry_says_reset_works(world):
    session = world.create()["session"]["id"]
    assert world.say(session, "s").json()["reply"]
    policy = world.svc.config_store.get_policy_internal("tenant-a")
    world.svc.config_store.put_policy(dataclasses.replace(policy, daily_limit_usd_pico=1), ADMIN)
    world.learn(session, "s")
    assert world.activity(session, "s")["saves"] == {"pending": 1, "failed": 0, "completed": 0}
    world.svc.config_store.put_policy(policy, ADMIN)
    res = world.http.patch(f"{world.base}/{session}", json={"setup": LIVE_SETUP})
    assert res.status_code == 409 and code(res) == "saving", res.text
    assert "Reset works now" in res.json()["detail"]["message"]
    assert world.http.post(f"{world.base}/{session}/reset", json={}).status_code == 200


def test_a_given_up_save_counts_as_failed_not_pending(world):
    session = world.create()["session"]["id"]
    world.net.broken = {DEEP}   # the writer; a 500 leaves the charge unknown, so the save is set aside
    assert world.say(session, "s").json()["reply"]
    world.learn(session, "s")
    assert world.activity(session, "s")["saves"] == {"pending": 0, "failed": 1, "completed": 0}


def test_finished_saves_are_counted_for_the_chat_on_screen_and_for_that_side_only(world):
    session = world.create("compare", a=LIVE_SETUP, b=SWAPPED)["session"]["id"]
    for side in ("a", "b"):
        assert world.say(session, side).json()["reply"]
    assert world.learn(session, "a").status == "stored"
    assert world.activity(session, "a")["saves"] == {"pending": 0, "failed": 0, "completed": 1}
    assert world.activity(session, "b")["saves"] == {"pending": 1, "failed": 0, "completed": 0}


def test_turns_count_up_usage_is_real_and_a_memory_id_is_text(world, monkeypatch):
    session = world.create()["session"]["id"]
    for turn in (0, 1, 2):
        assert world.say(session, "s", turn=turn).json()["reply"], turn
    before = len(world.net.requests)
    for turn in (1, 3 + 1):
        res = world.say(session, "s", turn=turn)
        assert res.status_code == 409 and code(res) == "already_answered"
    assert len(world.net.requests) == before
    assert world.http.get(world.base).json()["sessions"][0]["sides"][0]["turns"] == 3
    reply = next(r for r in world.activity(session, "s")["spend"] if r["role"] == "reply")
    assert (reply["calls"], reply["input_tokens"], reply["output_tokens"]) == (3, 150, 15), reply
    assert reply["cost_state"] == "final" and reply["cost_usd"] > 0
    assert world.activity(session, "s")["totals"]["playground_usd"] > 0
    real = engine.reply

    async def shared(*args, **kwargs):
        out = await real(*args, **kwargs)
        playground._current.get().supplied_memories = [{"id": None, "text": "shared"}]
        return out

    monkeypatch.setattr(engine, "reply", shared)
    assert world.say(session, "s", turn=3).json()["supplied_memories"][0]["id"] == ""


def test_both_sides_of_a_comparison_answer_with_their_own_models(world):
    session = world.create("compare", a=LIVE_SETUP, b=SWAPPED)["session"]["id"]
    for side, setup in (("a", LIVE_SETUP), ("b", SWAPPED)):
        start = len(world.net.requests)
        assert world.say(session, side).json()["reply"]
        world.learn(session, side)
        replies, writers, _ = world.sent(start)
        assert replies == [setup["reply_model_id"]] and writers == [setup["writer_model_id"]]
        assert world.memories(world.test_id(session, side), world.person(session, side)["id"])


def test_side_b_failing_to_save_undoes_side_a(world, monkeypatch):
    real, made = playground_setups._create_row, []

    def second_fails(ctx, live, test_id, choice):
        if made:
            raise playground_setups.SetupError(503, "not_applicable", "down")
        made.append(test_id)
        return real(ctx, live, test_id, choice)

    monkeypatch.setattr(playground_setups, "_create_row", second_fails)
    res = world.http.post(world.base, json={"mode": "compare", "setups": {"a": LIVE_SETUP, "b": SWAPPED}})
    assert res.status_code == 503 and made
    assert world.svc.config_store.get_agent_config_internal("tenant-a", made[0]) is None
    assert not [r for r in world.db.rows("companion_end_users") if ":pg:" in r["external_user_id"]]


def test_a_side_that_may_not_run_says_why_and_makes_no_call(world):
    haiku = "anthropic/claude-haiku-5.5"
    world.svc.config_store.put_policy(dataclasses.replace(
        world.svc.config_store.get_policy_internal("tenant-a"), allowed_reply_models=(DEEP, LUNA, haiku)), ADMIN)
    made = world.create(s={**LIVE_SETUP, "reply_model_id": haiku})
    side = made["session"]["sides"][0]
    assert side["usable"] is False and side["reasons"], side
    res = world.say(made["session"]["id"], "s").json()
    assert res["reply"] is None and res["problem"] and world.sent()[0] == [], res
    said = " ".join([res["problem"], *side["reasons"], *made["estimate"]["notices"]])
    assert not any(word in said for word in ("Release B", "Mem0 OSS", "Aira", "mem0_oss")), said


def _another_character(world, tenant):
    """A second character with its own settings and one test setup; returns what that setup saved."""
    if tenant != "tenant-a":
        policy = world.svc.config_store.get_policy_internal("tenant-a")
        world.svc.config_store.put_policy(dataclasses.replace(policy, tenant_id=tenant), ADMIN)
    row = world.db.add("companions", id=str(uuid.uuid4()), tenant_id=tenant, name="Ravi", industry="general",
                       status="live", default_mood="calm", language="en", memory_level=1,
                       knowledge_collection_id=None, sample_lines=[], goals=[], rules=[])
    world.svc.config_store.create_agent_config(tenant, row["id"], dataclasses.replace(OWNER_A, tenant_id=tenant),
                                               overrides=dict(PICKS))
    first = world.cid, world.base, dict(world.ctx)
    world.cid, world.base = row["id"], f"/api/v1/companions/{row['id']}/playground-setups"
    world.ctx.update(tenant_id=tenant)
    session = world.create()["session"]["id"]
    test_id = world.test_id(session, "s")
    person = world.person(session, "s")
    if tenant == "tenant-a":
        assert world.say(session, "s").json()["reply"]
        world.learn(session, "s")
        assert world.memories(test_id, person["id"])
    world.cid, world.base = first[0], first[1]
    world.ctx.update(first[2])
    return tenant, test_id, person


def test_deleting_a_character_takes_only_its_own_test_setups(world):
    from app.routes import companions
    session = world.create()["session"]["id"]
    assert world.say(session, "s").json()["reply"]
    world.learn(session, "s")
    test_id, person = world.test_id(session, "s"), world.person(session, "s")
    assert world.memories(test_id, person["id"])
    others = [_another_character(world, "tenant-a"), _another_character(world, "tenant-b")]
    asyncio.run(companions._erase_release_b_agent("tenant-a", world.cid))

    def left(tenant, agent_id, row):
        config = world.svc.config_store.get_agent_config_internal(tenant, agent_id)
        people = [r for r in world.db.rows("companion_end_users")
                  if r["external_user_id"] == row["external_user_id"] and not r.get("forgotten_at")]
        return config is not None, bool(people)

    assert left("tenant-a", test_id, person) == (False, False) and world.memories(test_id, person["id"]) == []
    for tenant, other_id, row in others:
        assert left(tenant, other_id, row) == (True, True), tenant
    assert world.memories(others[0][1], others[0][2]["id"])


def test_the_ledger_prefix_reads_wildcards_as_written(world):
    session = world.create()["session"]["id"]
    assert world.say(session, "s").json()["reply"]
    rows = lambda prefix: world.svc.ledger.list_for_agent("tenant-a", prefix, prefix=True)
    assert rows("pgt_") and not rows("pg_")   # "_" is not "any letter"


def test_the_ordinary_playground_chat_names_the_live_model_and_counts_memories(world):
    """The character's old row still holds a model from the old memory; the reply came from the live settings."""
    world.db.rows("companions")[0]["model"] = "google/gemini-3.1-flash-lite"
    app = FastAPI()
    app.include_router(companions.router, prefix="/api/v1/companions")
    app.dependency_overrides[companions.require_companions_manage] = lambda: dict(world.ctx)
    start = len(world.net.requests)
    res = TestClient(app).post(f"/api/v1/companions/{world.cid}/test-chat", json={"message": SAID})
    assert res.status_code == 200, res.text
    assert world.sent(start)[0] == [LIVE_SETUP["reply_model_id"]]
    assert res.json()["model"] == get_model(LIVE_SETUP["reply_model_id"]).display_name
    assert res.json()["used"] == {"memory_hits": 0, "card_lines": 0, "kind": "memories"}
