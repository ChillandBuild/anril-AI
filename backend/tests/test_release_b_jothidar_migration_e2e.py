"""A Jothidar-like Card V1 agent moved to Mem0 and back, on the real running services.

Real: Release B start-up (gateway, ledger, Mem0 engine on local Qdrant, settings store,
migration journal), the operator HTTP routes, the public chat engine (engine.reply), restart.
Fake: the network (httpx MockTransport), Supabase (tests/fake_supabase.py) and the companion store
rows (FakeCompanionStore). No real provider is called and nothing is paid.
"""
import asyncio
import dataclasses
import json
import math
import re
import threading

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion import engine, memory_refresh, memory_sweep, release_b_bootstrap as boot, store
from app.services import ai_reply
from app.companion.agent_config import UNITS_PER_USD
from app.dependencies.system_admin import get_system_admin
from app.routes import release_b_config
from tests.fake_supabase import FakeSupabase
from tests.test_release_b_gateway import ADMIN, _policy
from tests.test_release_b_runtime_e2e import FakeCompanionStore, _make_companion
from tests.test_release_b_startup import Network, _register_keys, env  # noqa: F401  (env is a fixture)

T, A = "tenant-a", "agent-1"
REPLY_MODEL = "google/gemini-3.8-flash"     # what a legacy Card V1 agent replies with
BASE = f"/api/v1/operator/clients/{T}/agents/{A}/migrations"
PICKED = {"writer_model_id": "openai/gpt-6-luna"}      # the memory writer the admin picks for the migration
CARD_SECTIONS = ("profile", "people", "life", "preferences", "threads")   # migration 249 CHECK


def _bow(text: str) -> list[float]:
    """Deterministic bag-of-words embedding: texts sharing words point the same way."""
    for prefix in ("task: search result | query: ", "title: none | text: "):
        if text.startswith(prefix):
            text = text[len(prefix):]
    vec = [0.0] * 768
    for word in re.findall(r"[a-z]{3,}", text.lower()):
        word = word[:6]                                   # crude stem: coffee/coffees, temple/temples
        vec[sum(word.encode()) * 31 % 768] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm + 1e-6 for v in vec]


class JothidarNetwork(Network):
    """Embeddings by shared words; the reply model records its prompt and answers 'Noted.'."""

    def __init__(self):
        super().__init__()
        self.fail_embeds_after: int | None = None
        self.on_embed = None            # called with the count of embeddings so far (simulates work landing)
        self.embeds_seen = 0
        self.embed_texts: list[str] = []   # what was sent to Google for embedding, in order
        self.lock = threading.Lock()

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if req.url.path.endswith(":embedContent"):
            with self.lock:
                if self.fail_embeds_after is not None:
                    if self.fail_embeds_after <= 0:
                        return httpx.Response(503, json={"error": {"message": "down"}})
                    self.fail_embeds_after -= 1
                self.embeds_seen += 1
                self.embed_texts.append(body["content"]["parts"][0]["text"])
                hook, seen = self.on_embed, self.embeds_seen
            if hook is not None:
                hook(seen)
            self.requests.append({"url": str(req.url), "body": body, "auth": req.headers["x-goog-api-key"]})
            return httpx.Response(200, json={"embedding": {"values": _bow(body["content"]["parts"][0]["text"])},
                                             "usageMetadata": {"promptTokenCount": 8}})
        if "GenerateContent" in req.url.path or req.url.path.endswith(":generateContent"):
            assert req.url.host == "generativelanguage.googleapis.com" and "gemini-3.8-flash" in req.url.path
            assert req.headers["x-goog-api-key"] == "google-direct-test-only-5678"
            self.requests.append({"url": str(req.url), "body": body, "auth": req.headers["x-goog-api-key"],
                                  "reply": True})
            answer = {"candidates": [{"content": {"role": "model", "parts": [{"text": "Noted."}]},
                                      "finishReason": "STOP"}],
                      "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 4, "totalTokenCount": 124},
                      "modelVersion": "gemini-3.8-flash"}
            if "streamGenerateContent" in req.url.path:
                return httpx.Response(200, content=f"data: {json.dumps(answer)}\n\n".encode(),
                                      headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=answer)
        return super().handler(req)

    def reply_prompts(self, since: int = 0) -> list[str]:
        return [json.dumps(r["body"]) for r in self.requests[since:] if r.get("reply")]

    def embed_count(self) -> int:
        return sum(1 for r in self.requests if r["url"].endswith(":embedContent"))


def _start(net: JothidarNetwork):
    transports = {provider: httpx.MockTransport(net.handler) for provider in ("openrouter", "google")}
    return boot.start(False, http_transports=transports)


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(release_b_config.operator_ai_policy_router, prefix="/api/v1/operator")
    app.dependency_overrides[get_system_admin] = lambda: {"user_id": "anril-admin-1"}
    return TestClient(app)


class World:
    """One running Anril with a legacy Jothidar-like agent on Card V1."""

    def __init__(self, monkeypatch):
        self.mp = monkeypatch
        self.db = FakeSupabase()
        monkeypatch.setattr(store, "get_supabase", lambda: self.db)
        self.store = FakeCompanionStore([
            _make_companion(T, A, "Jothidar", memory_engine="card", memory_level=2, language="ta-en",
                            model=REPLY_MODEL),
            _make_companion(T, "agent-2", "Other agent", memory_engine="card", memory_level=2, model=REPLY_MODEL)])
        self.store.install(monkeypatch)
        self.legacy_prompts: list[str] = []

        async def legacy_chat(prompt, **kwargs):
            self.legacy_prompts.append(json.dumps(prompt))
            return "[mood: calm] [used: talk] Card V1 reply."
        monkeypatch.setattr(ai_reply, "_provider_for", lambda tid, model=None: ("openrouter", "legacy-key"))
        monkeypatch.setattr(ai_reply, "_llm_chat", legacy_chat)
        monkeypatch.setattr(memory_refresh, "schedule", lambda comp, uid: None)
        monkeypatch.setattr(memory_sweep, "zone_of", lambda comp, uid: asyncio.sleep(0))
        self.net = JothidarNetwork()
        self.svc = None
        self.http = _client()

    def start(self):
        self.svc = _start(self.net)
        return self.svc

    def restart(self):
        asyncio.run(boot.stop())
        return self.start()

    def chat(self, user: str, text: str, agent: str = A):
        before = (len(self.net.requests), len(self.legacy_prompts))
        result = asyncio.run(engine.reply(agent, T, user, text))
        self._sync_conversations()
        return result, self.net.reply_prompts(before[0]), self.legacy_prompts[before[1]:]

    def _sync_conversations(self):
        """FakeCompanionStore keeps conversations and messages apart from FakeSupabase; production keeps
        them in companion_conversations / companion_messages, which rollback reads (people new since the
        switch, and each person's Card V1 watermark)."""
        have = {(r["companion_id"], r["end_user_id"]) for r in self.db.rows("companion_conversations")}
        for conv in self.store.conversations.values():
            key = (conv["companion_id"], conv["end_user_id"])
            if key not in have:
                self.db.add("companion_conversations", tenant_id=T, companion_id=key[0], end_user_id=key[1])
                have.add(key)
        seen = {r["id"] for r in self.db.rows("companion_messages")}
        for m in self.store.messages:
            if m["id"] not in seen:
                self.db.add("companion_messages", id=m["id"], tenant_id=m["tenant_id"], companion_id=m["companion_id"],
                            end_user_id=m["end_user_id"], role=m["role"], content=m["content"],
                            created_at=m["created_at"])

    def person(self, external: str) -> str:
        return self.store.people[(T, external)]["id"]

    def fact(self, person: str, text: str, *, agent: str = A, tenant: str = T, section: str = "life",
             created_at: str = "2026-11-02T09:00:00+00:00") -> str:
        assert section in CARD_SECTIONS, f"companion_memory_facts would reject section {section!r}"
        return self.db.add("companion_memory_facts", tenant_id=tenant, companion_id=agent, end_user_id=person,
                           section=section, text=text, status="active", created_at=created_at)["id"]

    def assert_card_rows_valid(self) -> None:
        """What migration 249's CHECK constraints would reject (FakeSupabase does not enforce them)."""
        for r in self.db.rows("companion_memory_facts"):
            assert r["section"] in CARD_SECTIONS, r
            assert 1 <= len(str(r["text"]).strip()) <= 300, r
            assert r.get("status", "active") in ("active", "closed"), r

    def card_texts(self, person: str) -> set[str]:
        return {r["text"] for r in self.db.rows("companion_memory_facts")
                if r["tenant_id"] == T and r["companion_id"] == A and r["end_user_id"] == person
                and r.get("status") == "active"}

    def post(self, path: str, body: dict | None = None):
        return self.http.post(BASE + path, json=body or {})


def _test_price_for_gemini(monkeypatch):
    """TEST-ONLY price. Release B's catalogue has no verified Gemini price, so a real migration of a
    Gemini agent is refused by preflight until an admin enters one (see the handover report)."""
    import dataclasses
    from app.companion import config_catalog
    entry = config_catalog.get_model(REPLY_MODEL)
    priced = dataclasses.replace(entry, ref_input_usd_per_1m=1.50, ref_output_usd_per_1m=7.50, ref_price_verified=True)
    monkeypatch.setitem(config_catalog._MODELS_BY_ID, REPLY_MODEL, priced)
    monkeypatch.setitem(config_catalog._MODELS_BY_KEY, entry.key, priced)


@pytest.fixture
def world(env, monkeypatch):
    _test_price_for_gemini(monkeypatch)
    monkeypatch.setenv(boot.PILOT_ENV, json.dumps([T]))
    monkeypatch.setenv("ANRIL_MIGRATION_SNAPSHOT_KEY", Fernet.generate_key().decode())
    w = World(monkeypatch)
    svc = w.start()
    svc.config_store.put_policy(_policy(daily_limit_usd_pico=2 * UNITS_PER_USD, allow_specialised_writers=True,
                                        provider_routes={"google": "direct_google"},
                                        allow_unverified_models=True), ADMIN)   # every legacy Gemini is unverified
    _register_keys(svc)
    yield w


def _seed_jothidar(w: World) -> dict:
    """Two real people talk to the legacy agent first (so they exist), then their Card V1 facts land."""
    for external in ("48213", "77001"):
        result, rb_prompts, legacy = w.chat(external, "Vanakkam")
        assert result.status == "done" and legacy and not rb_prompts      # still Card V1
    p1, p2 = w.person("48213"), w.person("77001")
    ids = {
        "rasi": w.fact(p1, "Born in Madurai, rasi is Simha"),
        "temple": w.fact(p1, "Visits the Meenakshi temple every Friday", section="life"),
        "peanut": w.fact(p1, "Allergic to peanuts", section="profile"),
        "clerk": w.fact(p2, "Works as a bank clerk in Trichy", section="profile"),
    }
    w.fact(p1, "Secret of the other agent: owns a red scooter", agent="agent-2")
    w.fact(p1, "Other client fact: plays veena", tenant="tenant-b")
    return {"p1": p1, "p2": p2, **ids}


def _probes(s: dict) -> list[dict]:
    return [
        {"probe_id": "rasi", "client_id": s["p1"], "query": "What is my rasi? I was born in Madurai",
         "expected_record_ids": [s["rasi"]], "forbidden_record_ids": [s["clerk"]]},
        {"probe_id": "clerk", "client_id": s["p2"], "query": "Where do I work as a clerk?",
         "expected_record_ids": [s["clerk"]], "forbidden_record_ids": [s["rasi"], s["peanut"]]},
    ]


def _prepare_and_approve(w: World, s: dict) -> tuple[str, dict]:
    r = w.http.post(BASE, json=PICKED)
    assert r.status_code == 201, r.text
    plan = r.json()
    assert plan["serving_engine"] == "card" and plan["import_embedding_calls"] == 4, plan
    assert w.svc.config_store.get_agent_config_internal(T, A).engine == "card"      # staged, still Card V1
    stale = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": "0" * 64, "probes": _probes(s)})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "plan_changed", stale.text
    r = w.post(f"/{plan['migration_id']}/approval", {"fingerprint": plan["fingerprint"], "probes": _probes(s)})
    assert r.status_code == 201, r.text
    return plan["migration_id"], r.json()


@pytest.mark.parametrize("body", [None, {}, {"writer_model_id": None}, {"writer_model_id": ""}])
def test_a_migration_without_a_picked_writer_is_refused_before_anything_is_saved(world, body):
    w = world
    _seed_jothidar(w)
    embeds = w.net.embed_count()
    r = w.http.post(BASE, json=body) if body is not None else w.http.post(BASE)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "memory_writer_required", r.text
    assert w.svc.config_store.get_agent_config_internal(T, A) is None
    assert w.net.embed_count() == embeds and _engine_of(w) == "card"


def test_the_picked_writer_is_saved_and_a_different_pick_later_is_refused(world):
    w = world
    _seed_jothidar(w)
    first = w.http.post(BASE, json=PICKED)
    assert first.status_code == 201, first.text
    assert first.json()["staged_settings"]["writer_model_id"] == PICKED["writer_model_id"]
    saved = w.svc.config_store.get_agent_config_internal(T, A)
    assert (saved.engine, saved.writer_model_id) == ("card", PICKED["writer_model_id"])
    assert w.http.post(BASE, json=PICKED).status_code == 201                 # the same pick again is fine
    other = w.http.post(BASE, json={"writer_model_id": "deepseek/deepseek-v4.1-flash-1214"})
    assert other.status_code == 409 and "different memory writer" in other.json()["detail"], other.text
    assert w.svc.config_store.get_agent_config_internal(T, A) == saved


def _overwrite_row(w, table, where, args, **changes):
    conn = w.svc.config_store._conn
    payload = json.loads(conn.execute(f"SELECT payload FROM {table} WHERE {where}", args).fetchone()["payload"])
    conn.execute(f"UPDATE {table} SET payload = ? WHERE {where}", (json.dumps({**payload, **changes}), *args))


@pytest.mark.parametrize("problem, status", [("retired", 422), ("left_the_list", 403), ("none_saved", 409)])
def test_a_saved_writer_that_can_no_longer_write_stops_the_migration_before_a_plan(world, problem, status):
    """A character moved back to Card V1 keeps its saved writer, so that writer is checked again here."""
    w = world
    _seed_jothidar(w)
    assert w.http.post(BASE, json=PICKED).status_code == 201
    row, picked = ("agent_configs", "tenant_id = ? AND agent_id = ?", (T, A)), PICKED
    if problem == "retired":
        picked = {"writer_model_id": "anthropic/claude-sonnet-5.5"}
        _overwrite_row(w, *row, **picked)
        _overwrite_row(w, "tenant_ai_policies", "tenant_id = ?", (T,),
                       allowed_writer_models=[PICKED["writer_model_id"], picked["writer_model_id"]])
    elif problem == "left_the_list":
        _overwrite_row(w, "tenant_ai_policies", "tenant_id = ?", (T,),
                       allowed_writer_models=["deepseek/deepseek-v4.1-flash-1214"])
    else:
        _overwrite_row(w, *row, writer_model_id=None)
    before, embeds = w.svc.config_store.get_agent_config_internal(T, A), w.net.embed_count()
    r = w.http.post(BASE, json=picked)
    assert r.status_code == status and "migration_id" not in r.json(), r.text
    assert w.svc.config_store.get_agent_config_internal(T, A) == before
    assert w.net.embed_count() == embeds and _engine_of(w) == "card"


def test_harness_legacy_chat_reads_card_v1_facts(world):
    s = _seed_jothidar(world)
    result, rb_prompts, legacy = world.chat("48213", "Enna rasi enakku?")
    assert result.status == "done" and not rb_prompts
    assert "Simha" in legacy[-1] and "bank clerk" not in legacy[-1] and "veena" not in legacy[-1]
    assert world.card_texts(s["p1"]) == {"Born in Madurai, rasi is Simha", "Visits the Meenakshi temple every Friday",
                                         "Allergic to peanuts"}


def _engine_of(w: World) -> str:
    from app.companion import release_b_runtime
    eff = release_b_runtime.get_active_effective(T, w.store.companions[A])
    return eff.engine if eff is not None else "card"


def test_jothidar_moves_to_mem0_survives_restart_and_rolls_back_with_its_new_memories(world):
    w = world
    s = _seed_jothidar(w)
    mig, approval = _prepare_and_approve(w, s)
    cap = approval["max_paid_embedding_calls_total"]

    # A Card V1 save lands while the copy is running (after the 2nd paid embedding): one new fact,
    # and the temple fact is removed. Catch-up must carry both before the switch.
    start = w.net.embeds_seen

    def during_copy(seen):
        if seen == start + 2:
            s["tvs"] = w.fact(s["p1"], "Started a new job at TVS in Hosur", section="life",
                              created_at="2026-12-23T10:00:00+00:00")
            w.db.tables["companion_memory_facts"] = [
                r for r in w.db.rows("companion_memory_facts") if r["id"] != s["temple"]]
    w.net.on_embed = during_copy
    embeds_before = w.net.embed_count()
    r = w.post(f"/{mig}/execute", {"approval_id": approval["approval_id"]})
    w.net.on_embed = None
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "cut_over", done
    assert done["catch_up_before"]["applied"] >= 1 and done["catch_up_before"]["deleted"] >= 1, done["catch_up_before"]
    assert done["proof"]["ok"] and done["proof"]["fresh_settings_engine"] == "mem0_oss"
    paid = w.net.embed_count() - embeds_before
    assert done["spend"]["attempts"] == paid <= cap, (done["spend"], paid, cap)
    assert _engine_of(w) == "mem0_oss"
    from app.companion import release_b_runtime
    eff = release_b_runtime.get_active_effective(T, w.store.companions[A], end_user_id=s["p1"])
    assert eff.dispatch_allowed and eff.mode == "release_b", eff.unavailable_reasons

    # The person chats on Mem0 now: their copied facts reach the reply model, nobody else's do.
    result, rb_prompts, legacy = w.chat("48213", "Enna rasi enakku? Madurai la porandhen")
    assert result.status == "done" and not legacy and len(rb_prompts) == 1
    assert "Simha" in rb_prompts[0]
    assert "bank clerk" not in rb_prompts[0] and "red scooter" not in rb_prompts[0] and "veena" not in rb_prompts[0]
    result, rb_prompts, _ = w.chat("48213", "What new job did I start at TVS?")
    assert "TVS" in rb_prompts[0] and "Meenakshi" not in rb_prompts[0]
    result, rb_prompts, _ = w.chat("77001", "Ennoda rasi enna? Madurai?")
    assert "Simha" not in rb_prompts[0]
    _, rb_other, legacy_other = w.chat("48213", "Hi", agent="agent-2")
    assert not rb_other and legacy_other                                # the other agent stays on Card V1

    # Restart: the switch and the copied memories are still there.
    w.restart()
    assert _engine_of(w) == "mem0_oss"
    result, rb_prompts, legacy = w.chat("48213", "Enna rasi enakku? Madurai la porandhen")
    assert not legacy and "Simha" in rb_prompts[0]
    s["_mig"] = mig
    _after_switch_then_roll_back(w, s)


def _mem0(w: World, person: str) -> dict[str, str]:
    from app.companion.release_b_engines.contract import Owner
    return {v.record_id: v.text for v in w.svc.engines["mem0_oss"].list_records(Owner(T, A, person))}


def _after_switch_then_roll_back(w: World, s: dict) -> None:
    from app.companion.release_b_engines.contract import Owner
    mig = s["_mig"]
    # After the switch: the person tells it something new (saved by the Mem0 writer), forgets one copied
    # fact, and a brand-new person starts talking. Rollback must carry all three back to Card V1.
    result, rb_prompts, legacy = w.chat("48213", "Remember this: FACT[Moved to Coimbatore last week]")
    assert result.status == "done" and rb_prompts and not legacy
    w.chat("55555", "Vanakkam")
    p3 = w.person("55555")
    w.chat("55555", "Remember this: FACT[Rasi is Kanni, lives in Salem]")
    for _ in range(20):
        if w.svc.service.run_once("worker").status == "idle":
            break
    else:
        pytest.fail("Memory queue did not drain after cutover")
    assert any("Coimbatore" in t for t in _mem0(w, s["p1"]).values()), _mem0(w, s["p1"])
    assert any("Kanni" in t for t in _mem0(w, p3).values()), _mem0(w, p3)
    peanut = [rid for rid, t in _mem0(w, s["p1"]).items() if "peanut" in t.lower()]
    assert len(peanut) == 1
    assert w.svc.engines["mem0_oss"].forget_one(Owner(T, A, s["p1"]), peanut[0])

    assert w.post(f"/{mig}/rollback", {"approved": False}).status_code == 409     # must be explicit
    r = w.post(f"/{mig}/rollback", {"approved": True})
    assert r.status_code == 200, r.text
    back = r.json()
    assert back["rolled_back"] and back["active_engine"] == "card", back
    writes = back["card_v1_writes"]
    assert writes["deleted"] == 1 and writes["added"] == 2, writes
    assert _engine_of(w) == "card"

    p1_now = w.card_texts(s["p1"])
    assert "Moved to Coimbatore last week" in p1_now and "Allergic to peanuts" not in p1_now
    assert {"Born in Madurai, rasi is Simha", "Started a new job at TVS in Hosur"} <= p1_now
    assert "Visits the Meenakshi temple every Friday" not in p1_now     # removed during the copy, stays removed
    assert w.card_texts(p3) == {"Rasi is Kanni, lives in Salem"}
    assert w.card_texts(s["p2"]) == {"Works as a bank clerk in Trichy"}

    # Chat is on Card V1 again and sees what was learned on Mem0, also after a restart.
    result, rb_prompts, legacy = w.chat("48213", "Naan ippo enga irukken?")
    assert result.status == "done" and not rb_prompts and legacy and "Coimbatore" in legacy[0]
    assert "peanut" not in legacy[0].lower()
    w.restart()
    assert _engine_of(w) == "card"
    _, rb_prompts, legacy = w.chat("55555", "En rasi enna?")
    assert not rb_prompts and "Kanni" in legacy[0]
    assert w.post(f"/{mig}/rollback", {"approved": True}).status_code == 409   # nothing left to roll back
    # Rolling back twice wrote nothing twice, and every row Card V1 got passes its table's checks.
    assert sum(1 for r in w.db.rows("companion_memory_facts") if "Coimbatore" in r["text"]) == 1
    w.assert_card_rows_valid()
    # Card V1 will not learn the Mem0-period chat a second time: each person's watermark is at their
    # newest message (Mem0 saved every turn; nothing was left in its queue).
    states = {r["end_user_id"]: r["last_message_at"] for r in w.db.rows("companion_memory_state")}
    newest = {}
    for m in w.db.rows("companion_messages"):
        if m["companion_id"] == A:
            newest[m["end_user_id"]] = max(newest.get(m["end_user_id"], ""), m["created_at"])
    assert s["p1"] in states and states[s["p1"]] <= newest[s["p1"]], (states, newest)


@pytest.mark.parametrize("problem", ["not_in_pilot", "snapshot_key_missing", "no_reply_price"])
def test_a_preflight_refusal_stages_nothing_and_spends_nothing(world, monkeypatch, problem):
    w = world
    s = _seed_jothidar(w)
    expected = {"not_in_pilot": "client_not_in_release_b_pilot", "snapshot_key_missing": "snapshot_key_missing",
                "no_reply_price": f"reply_price_missing:{REPLY_MODEL}"}
    if problem == "not_in_pilot":
        monkeypatch.setenv(boot.PILOT_ENV, json.dumps(["tenant-b"]))
        w.restart()
    elif problem == "snapshot_key_missing":
        monkeypatch.delenv("ANRIL_MIGRATION_SNAPSHOT_KEY")
    else:
        from app.companion import config_catalog
        original = dataclasses.replace(config_catalog.get_model(REPLY_MODEL), ref_price_verified=False)
        monkeypatch.setitem(config_catalog._MODELS_BY_ID, REPLY_MODEL, original)
    embeds = w.net.embed_count()
    r = w.http.post(BASE, json=PICKED)
    assert r.status_code == 409, r.text
    assert expected[problem] in r.json()["detail"]["reasons"], r.json()
    assert w.svc.config_store.get_agent_config_internal(T, A) is None       # nothing staged
    assert w.net.embed_count() == embeds and _engine_of(w) == "card"
    _, rb_prompts, legacy = w.chat("48213", "Enna rasi?")
    assert legacy and not rb_prompts and "Simha" in legacy[0]


def test_a_refused_execute_keeps_its_approval_for_a_later_run(world, monkeypatch):
    w = world
    s = _seed_jothidar(w)
    mig, approval = _prepare_and_approve(w, s)
    key = __import__("os").environ["ANRIL_MIGRATION_SNAPSHOT_KEY"]
    monkeypatch.delenv("ANRIL_MIGRATION_SNAPSHOT_KEY")
    embeds = w.net.embed_count()
    r = w.post(f"/{mig}/execute", {"approval_id": approval["approval_id"]})
    assert r.status_code == 409 and "snapshot_key_missing" in r.json()["detail"]["reasons"], r.text
    assert w.net.embed_count() == embeds and _engine_of(w) == "card"
    monkeypatch.setenv("ANRIL_MIGRATION_SNAPSHOT_KEY", key)
    r = w.post(f"/{mig}/execute", {"approval_id": approval["approval_id"]})
    assert r.status_code == 200 and r.json()["status"] == "cut_over", r.text
    again = w.post(f"/{mig}/execute", {"approval_id": approval["approval_id"]})
    assert again.status_code == 409                                         # single use


def test_a_crash_mid_copy_resumes_without_paying_twice_for_copied_facts(world):
    w = world
    s = _seed_jothidar(w)
    mig, approval = _prepare_and_approve(w, s)
    w.net.fail_embeds_after = 2                     # Google goes down after two embeddings
    before = w.net.embed_count()
    r = w.post(f"/{mig}/execute", {"approval_id": approval["approval_id"]})
    w.net.fail_embeds_after = None
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["status"] != "cut_over" and first["serving_engine"] == "card", first
    assert first["copied"] == 2, first
    paid_first = w.net.embed_count() - before
    assert paid_first == 2 and first["spend"]["provider_receipts"] == 2, first["spend"]
    assert _engine_of(w) == "card"
    _, rb_prompts, legacy = w.chat("48213", "Enna rasi?")
    assert legacy and not rb_prompts

    w.restart()                                      # the process died; a new one picks it up
    # The 503 left a 'maybe billed' charge, which stops this client's Release B calls until an admin
    # settles it from the provider's own records (here: Google did not bill a 503).
    held = w.http.get(f"/api/v1/operator/clients/{T}/ai-spend/held").json()
    assert held["count"] >= 1 and all(h["role"] == "embedding" for h in held["held"]), held
    fp = w.http.get(f"{BASE}/{mig}/fingerprint").json()["fingerprint"]
    n = w.net.embed_count()
    blocked = w.post(f"/{mig}/approval", {"fingerprint": fp, "probes": _probes(s)})
    # While a charge is held, no approval is issued at all (the run would only be refused later).
    assert blocked.status_code == 409, blocked.text
    assert any(x.startswith("held_charges_unresolved:") for x in blocked.json()["detail"]["reasons"]), blocked.text
    assert w.net.embed_count() == n and _engine_of(w) == "card"
    other = f"/api/v1/operator/clients/tenant-b/ai-spend/held/{held['held'][0]['reservation_id']}/reconcile"
    assert w.http.post(other, json={"action": "reconcile_actual", "actual_usd": 0,
                                    "reason_code": "provider_503_not_billed"}).status_code == 404
    for h in held["held"]:
        r = w.http.post(f"/api/v1/operator/clients/{T}/ai-spend/held/{h['reservation_id']}/reconcile",
                        json={"action": "reconcile_actual", "actual_usd": 0, "reason_code": "provider_503_not_billed"})
        assert r.status_code == 200, r.text
    assert r.json()["held_left"] == 0
    fp = w.http.get(f"{BASE}/{mig}/fingerprint").json()["fingerprint"]
    r = w.post(f"/{mig}/approval", {"fingerprint": fp, "probes": _probes(s)})
    assert r.status_code == 201, r.text
    before = w.net.embed_count()
    r = w.post(f"/{mig}/execute", {"approval_id": r.json()["approval_id"]})
    second = r.json()
    assert second["status"] == "cut_over", {k: second.get(k) for k in ("failed", "spend", "error", "copied")}
    import_embeds = second["spend"]["by_phase"]["import"]["attempts"]
    assert import_embeds == 2, second["spend"]     # only the two facts not yet copied
    assert w.net.embed_count() - before == second["spend"]["attempts"]
    texts = [t for p in (s["p1"], s["p2"]) for t in _mem0(w, p).values()]
    assert len(texts) == len(set(texts)) == 4, texts                       # no fact copied twice
