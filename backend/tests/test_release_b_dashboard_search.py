"""The dashboard's memory "Search" tab for a Release B character, on the real running services (only the
network is fake). It must read the Release B engine, never the legacy Card V1 memory."""
import asyncio
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_release_b_startup import (ADMIN, NOW, OWNER_A, PICKS, Network, _policy, _register_keys,  # noqa: F401
                                          _start, env)

from app.companion import memory, memory_search, release_b_bootstrap as boot, store
from app.companion.agent_config import UNITS_PER_USD
from app.companion.kb import search as kb_search
from app.companion.lifecycle.forgetting import hash_content
from app.companion.release_b_engines.contract import Exchange, Owner
from app.routes import companions, release_b_config
from tests.fake_supabase import FakeSupabase

AGENT = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
BASE = "/api/v1/companions"


@pytest.fixture
def dash(env, monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(store, "get_supabase", lambda: fake)

    async def legacy(*_a, **_k):
        raise AssertionError("legacy memory was searched for a Release B character")
    monkeypatch.setattr(store, "search_facts", legacy)
    monkeypatch.setattr(memory_search, "search", legacy)

    net = Network()
    svc = _start(net)
    svc.config_store.put_policy(_policy(daily_limit_usd_pico=2 * UNITS_PER_USD, allow_specialised_writers=True), ADMIN)
    _register_keys(svc)
    for cid, name in ((AGENT, "Jothidar AI"), (OTHER, "Other")):
        fake.add("companions", id=cid, tenant_id="tenant-a", name=name, status="live", privacy_mode="A")
        svc.config_store.create_agent_config("tenant-a", cid, OWNER_A, overrides={**PICKS, "engine": "mem0_oss"})
    for uid, ext, name in (("user-1", "48213", "Karthik"), ("user-2", "77001", "Priya")):
        fake.add("companion_end_users", id=uid, tenant_id="tenant-a", external_user_id=ext, display_name=name)
        for cid in (AGENT, OTHER):
            fake.add("companion_conversations", tenant_id="tenant-a", companion_id=cid, end_user_id=uid,
                     message_count=2, last_message_at="2026-12-20T00:00:00+00:00")

    ids = iter(range(100))

    def save(user, fact, agent=AGENT):
        eff = svc.config_store.resolve_effective("tenant-a", agent)
        ex = Exchange(f"msg-{next(ids)}", f"FACT[{fact}]", "Noted.", NOW, "Asia/Kolkata", "2026-12-23")
        assert svc.service.record(eff, Owner("tenant-a", agent, user), ex, flush_now=True) == "queued"
        result = svc.service.run_once("w")
        assert result.status == "stored", result

    save("user-1", "Interview at Zoho on Friday")
    save("user-1", "Sister Meena studies in Chennai")
    save("user-2", "New job at Zoho")
    save("user-1", "Zoho secret told to another character", agent=OTHER)

    app = FastAPI()
    app.include_router(companions.router, prefix=BASE)
    app.dependency_overrides[companions.require_companions_manage] = lambda: {
        "tenant_id": "tenant-a", "user_id": "u1", "role": "owner"}
    client = TestClient(app)

    def search(q="Zoho interview", person=None, scope="memories", cid=AGENT):
        body = {"in": scope, "q": q, **({"external_user_id": person} if person else {})}
        return client.post(f"{BASE}/{cid}/search", json=body)
    return type("Dash", (), {"svc": svc, "net": net, "db": fake, "client": client, "search": staticmethod(search)})


def _texts(r):
    assert r.status_code == 200, r.text
    return [m["text"] for m in r.json()["memories"]]


def test_one_person_reads_release_b_by_words_without_any_model_call(dash):
    sent, spent = len(dash.net.requests), dash.svc.ledger.summary("tenant-a")
    r = dash.search(person="48213")
    assert _texts(r) == ["Interview at Zoho on Friday"]
    row = r.json()["memories"][0]
    assert r.json()["memory_mode"] == "words"
    assert row["kind"] == "fact" and row["kept"] and row["words"] == 2 and row["meaning"] is None and row["day"]
    assert len(dash.net.requests) == sent and dash.svc.ledger.summary("tenant-a") == spent


def test_everyone_search_reads_release_b_and_names_the_person(dash):
    r = dash.search()
    assert _texts(r) == ["Interview at Zoho on Friday", "New job at Zoho"]
    assert [(m["external_user_id"], m["display_name"]) for m in r.json()["memories"]] == [
        ("48213", "Karthik"), ("77001", "Priya")]


def test_a_forgotten_memory_still_in_the_engine_is_never_shown(dash):
    now = datetime.now(timezone.utc)
    dash.svc.forgetting.create_marker(tenant_id="tenant-a", end_user_id="user-1", action_kind="forget_fact",
                                      content_hash=hash_content("Interview at Zoho on Friday"),
                                      target_ref_hash=None, cutoff_at=now.isoformat(), now=now)
    assert _texts(dash.search(person="48213")) == []
    assert _texts(dash.search()) == ["New job at Zoho"]


def test_a_forgotten_person_is_not_shown(dash):
    dash.db.table("companion_end_users").update({"forgotten_at": "2026-12-22T00:00:00+00:00"}).eq(
        "id", "user-1").execute()
    assert dash.search(person="48213").status_code == 404
    assert _texts(dash.search()) == ["New job at Zoho"]


@pytest.mark.parametrize("person", [None, "48213"])
@pytest.mark.parametrize("scope", ["memories", "all"])
def test_release_b_down_says_unavailable_and_never_reads_legacy(dash, monkeypatch, person, scope):
    async def paid(*_a, **_k):
        raise AssertionError("knowledge was searched before the 503")
    monkeypatch.setattr(kb_search, "search", paid)
    dash.db.table("companions").update({"knowledge_collection_id": "col-astro"}).eq("id", AGENT).execute()
    config = dash.svc.config_store
    asyncio.run(boot.stop())
    release_b_config.set_config_store_for_tests(config)   # settings still saved; runtime off
    r = dash.search(person=person, scope=scope)
    assert r.status_code == 503 and r.json()["detail"] == companions._RB_OFF


def test_an_erase_all_hides_only_what_was_said_before_it(dash):
    def mark(cutoff):
        dash.svc.forgetting.create_marker(tenant_id="tenant-a", end_user_id="user-1", action_kind="erase_all",
                                          content_hash=None, target_ref_hash=None, cutoff_at=cutoff.isoformat(),
                                          now=datetime.now(timezone.utc))
    mark(datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert _texts(dash.search(person="48213")) == ["Interview at Zoho on Friday"]
    mark(datetime(2099, 1, 1, tzinfo=timezone.utc))
    assert _texts(dash.search(person="48213")) == []


def test_the_memory_scan_runs_off_the_event_loop(dash, monkeypatch):
    on_loop = []

    def watch(obj, name):
        real = getattr(obj, name)

        def wrapped(*a, **k):
            try:
                asyncio.get_running_loop()
                on_loop.append(name)
            except RuntimeError:
                pass
            return real(*a, **k)
        monkeypatch.setattr(obj, name, wrapped)
    watch(dash.svc.engines["mem0_oss"], "list_records")
    watch(dash.svc.forgetting, "filter_items")
    assert len(_texts(dash.search())) == 2
    assert on_loop == []


def test_everyone_search_reads_only_the_newest_people_and_logs_it(dash, monkeypatch, caplog):
    monkeypatch.setattr(companions, "_PEOPLE_SCAN", 1)
    assert len(_texts(dash.search())) == 1
    assert "1 of 2 people" in caplog.text


# --- the Memories page: one person's list, the people counts, the diary and the recap -----------------

def _get(dash, path):
    return dash.client.get(f"{BASE}/{AGENT}/{path}")


def _facts(r):
    assert r.status_code == 200, r.text
    return sorted(f["text"] for f in r.json()["facts"])


def _counts(dash):
    r = _get(dash, "people")
    assert r.status_code == 200, r.text
    return {p["external_user_id"]: p["fact_count"] for p in r.json()["people"]}


def _forget_marker(dash, text):
    now = datetime.now(timezone.utc)
    dash.svc.forgetting.create_marker(tenant_id="tenant-a", end_user_id="user-1", action_kind="forget_fact",
                                      content_hash=hash_content(text), target_ref_hash=None,
                                      cutoff_at=now.isoformat(), now=now)


def test_the_person_list_never_shows_a_forgotten_memory(dash):
    assert _facts(_get(dash, "people/48213/memory")) == ["Interview at Zoho on Friday",
                                                          "Sister Meena studies in Chennai"]
    _forget_marker(dash, "Interview at Zoho on Friday")
    assert _facts(_get(dash, "people/48213/memory")) == ["Sister Meena studies in Chennai"]
    assert _counts(dash) == {"48213": 1, "77001": 1}


def test_the_person_list_of_a_forgotten_person_is_empty(dash):
    dash.db.table("companion_end_users").update({"forgotten_at": "2026-12-22T00:00:00+00:00"}).eq(
        "id", "user-1").execute()
    assert _facts(_get(dash, "people/48213/memory")) == []


def test_people_counts_ignore_legacy_fact_rows(dash):
    for _ in range(5):
        dash.db.add("companion_memory_facts", tenant_id="tenant-a", companion_id=AGENT, end_user_id="user-2",
                    section="life", text="old legacy fact", status="active")
    assert _counts(dash) == {"48213": 2, "77001": 1}


def test_people_counts_say_unavailable_while_release_b_is_down(dash):
    config = dash.svc.config_store
    dash.db.add("companion_memory_facts", tenant_id="tenant-a", companion_id=AGENT, end_user_id="user-1",
                section="life", text="old legacy fact", status="active")
    asyncio.run(boot.stop())
    release_b_config.set_config_store_for_tests(config)
    r = _get(dash, "people")
    assert r.status_code == 200 and r.json()["total"] == 2
    assert [(p["fact_count"], p["fact_count_unavailable"]) for p in r.json()["people"]] == [(None, True)] * 2


@pytest.mark.parametrize("method,path", [("get", "people/48213/diary"),
                                         ("delete", "people/48213/diary/2026-12-20"),
                                         ("delete", "people/48213/recap")])
def test_diary_and_recap_say_not_available_for_release_b(dash, monkeypatch, method, path):
    async def legacy(*_a, **_k):
        raise AssertionError("legacy diary was used for a Release B character")
    for name in ("list_diary", "forget_diary_day", "forget_recap"):
        monkeypatch.setattr(memory, name, legacy)
    r = getattr(dash.client, method)(f"{BASE}/{AGENT}/{path}")
    assert r.status_code == 409 and r.json()["detail"] == companions._NO_DIARY
    config = dash.svc.config_store
    asyncio.run(boot.stop())
    release_b_config.set_config_store_for_tests(config)
    r = getattr(dash.client, method)(f"{BASE}/{AGENT}/{path}")
    assert r.status_code == 503 and r.json()["detail"] == companions._RB_OFF


def test_native_edit_respects_privacy_owner_conflicts_and_history(dash):
    fact = _get(dash, "people/48213/memory").json()["facts"][0]
    url = f"{BASE}/{AGENT}/people/48213/memory/{fact['id']}"
    patch = {"expected_text": fact["text"], "text": "Interview on Wednesday"}
    for wrong in (url.replace(AGENT, OTHER), url.replace("/48213/", "/77001/")):
        assert dash.client.patch(wrong, json=patch).status_code == 404
        assert dash.client.get(wrong + "/history").status_code == 404
    assert dash.client.patch(url, json={**patch, "text": "OTP 999888"}).status_code == 422
    response = dash.client.patch(url, json=patch)
    assert response.status_code == 200, response.text
    assert dash.client.patch(url, json=patch).status_code == 409
    assert patch["text"] in _facts(_get(dash, "people/48213/memory"))
    history = dash.client.get(url + "/history")
    assert "UPDATE" in history.text and fact["text"] not in history.text
    dash.db.table("companions").update({"privacy_mode": "B"}).eq("id", AGENT).execute()
    assert dash.client.patch(url, json=patch).status_code == 403
    assert dash.client.get(url + "/history").status_code == 403
