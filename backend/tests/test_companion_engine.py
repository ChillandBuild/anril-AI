"""companion-core T5: engine.reply() text path and the owner test-chat route."""
import asyncio
import logging
from app.companion.packs.astrology import DEFAULT_REMEDY  # code adds it when the model gives none (7 Dec)
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion import engine, store

_REAL_SHARED_REWRITE = engine._shared_rewrite   # captured before conftest's autouse stub runs
from app.companion.kb.types import KbResult, Passage
from app.routes import companions
from tests.fake_supabase import FakeSupabase

SECRET = "my birth time is 4:35 am in Madurai"
GURU_7TH = Passage(id="c1", document_id="d1", document_title="Main resource", tier=1, heading_path="Seventh House",
                   text="Guru in the 7th house brings partnership.", page_from=12, page_to=12, score=3)
BOOK_7 = Passage(id="c2", document_id="d7", document_title="Book 7", tier=2, heading_path="",
                 text="Saturn delays, it does not deny.", page_from=212, page_to=213, score=2)


@pytest.fixture
def env(monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(store, "get_supabase", lambda: fake)
    monkeypatch.setattr(engine.ai_reply, "_resolve_provider", lambda tenant_id: ("groq", "llama"))
    # The character's own model goes through _provider_for: same key check as _resolve_provider.
    monkeypatch.setattr(engine.ai_reply, "_provider_for", lambda tenant_id, model=None: engine.ai_reply._resolve_provider(tenant_id))
    state = {"llm": [], "kb": [], "replies": ["[mood: warm] Vanakkam Karthik!"]}

    async def fake_llm(messages, max_tokens=300, tenant_id=None, *, purpose="ai_reply", temperature=0.4, **kw):
        state["llm"].append({"messages": messages, "max_tokens": max_tokens, "tenant_id": tenant_id,
                             "purpose": purpose, "temperature": temperature})
        nxt = state["replies"].pop(0) if state["replies"] else "[mood: calm] ok"
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    async def fake_kb(tenant_id, collection_id, message, history=None, *, companion_id=None, rewrite=None, **kw):
        state["kb"].append({"tenant_id": tenant_id, "collection_id": collection_id, "query": message,
                            "history": history, "companion_id": companion_id})
        if state.get("kb_error"):
            raise RuntimeError("gemini down")
        return state.get("kb_result", KbResult(topic="When will a job come", passages=(GURU_7TH, BOOK_7)))

    logged = state.setdefault("logged", [])

    monkeypatch.setattr(engine.ai_reply, "_llm_chat", fake_llm)
    monkeypatch.setattr(engine.kb_search, "search", fake_kb)
    monkeypatch.setattr(engine.kb_learning, "schedule_log", lambda *a: logged.append(a))
    jothidar = fake.add("companions", tenant_id="t1", name="Jothidar AI", industry="astrology", status="live",
                        default_mood="calm", language="ta-en", memory_level=1, knowledge_collection_id="col-astro",
                        sample_lines=[], goals=[], rules=[])
    vastu = fake.add("companions", tenant_id="t1", name="Vastu Guru", industry="general", status="draft",
                     default_mood="calm", language="en", memory_level=1, knowledge_collection_id=None,
                     sample_lines=[], goals=[], rules=[])
    return type("Env", (), {"db": fake, "state": state, "jothidar": jothidar, "vastu": vastu})


def reply(cid, msg="Vanakkam", tenant="t1", user="48213", **kw):
    return asyncio.run(engine.reply(cid, tenant, user, msg, **kw))


def system_prompt(call):
    return call["messages"][0]["content"]


def test_happy_path_searches_the_collection_strips_the_mood_and_saves_it(env):
    r = reply(env.jothidar["id"], "En velai eppo kidaikkum?", display_name="Karthik")
    assert r.status == "done" and r.text == "Vanakkam Karthik!" and r.mood == "warm"
    assert env.state["kb"][0]["collection_id"] == "col-astro"
    assert env.state["kb"][0]["query"] == "En velai eppo kidaikkum?"
    assert env.state["kb"][0]["companion_id"] == env.jothidar["id"]
    call = env.state["llm"][0]
    assert (call["purpose"], call["max_tokens"], call["temperature"], call["tenant_id"]) == \
        ("companion_reply", 700, 0.5, "t1")
    assert "Guru in the 7th house" in system_prompt(call)
    assert call["messages"][-1] == {"role": "user", "content": "En velai eppo kidaikkum?"}

    msgs = env.db.rows("companion_messages")
    assert [(m["role"], m["content"], m["mood"]) for m in msgs] == [
        ("user", "En velai eppo kidaikkum?", None), ("assistant", "Vanakkam Karthik!", "warm")]
    assert r.message_id == msgs[1]["id"]
    conv = env.db.rows("companion_conversations")[0]
    assert conv["mood"] == "warm" and conv["message_count"] == 2 and r.conversation_id == conv["id"]
    assert env.db.rows("companion_end_users")[0]["display_name"] == "Karthik"


def test_mood_carries_into_the_next_prompt_and_history_is_sent(env):
    env.state["replies"] = ["[mood: concerned] Kavalaipadaathinga.", "[mood: encouraging] Nalla time varum."]
    reply(env.jothidar["id"], "Romba kavalaya irukku")
    second = reply(env.jothidar["id"], "Enna pannalam?")
    prompt2 = env.state["llm"][1]
    assert "Your current mood with this user: concerned." in system_prompt(prompt2)
    assert [m["content"] for m in prompt2["messages"][1:]] == [
        "Romba kavalaya irukku", "Kavalaipadaathinga.", "Enna pannalam?"]
    assert second.mood == "encouraging"


def test_new_conversation_after_24h_starts_in_the_last_mood(env):
    env.state["replies"] = ["[mood: concerned] Kavalaipadaathinga."]
    reply(env.jothidar["id"], "Romba kavalaya irukku")
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    env.db.rows("companion_conversations")[0]["last_message_at"] = old
    reply(env.jothidar["id"], "Vanakkam again")
    assert len(env.db.rows("companion_conversations")) == 2
    assert "Your current mood with this user: concerned." in system_prompt(env.state["llm"][1])


def test_two_characters_share_the_person_but_not_history_or_mood(env):
    env.state["replies"] = ["[mood: concerned] Jothidar here.", "[mood: happy] Vastu here."]
    reply(env.jothidar["id"], "Jothidar question")
    reply(env.vastu["id"], "Vastu question")
    assert len(env.db.rows("companion_end_users")) == 1
    vastu_call = env.state["llm"][1]
    assert [m["content"] for m in vastu_call["messages"][1:]] == ["Vastu question"]
    assert "Your current mood with this user: calm." in system_prompt(vastu_call)
    assert len(env.state["kb"]) == 1          # Vastu has no collection: nothing is searched
    moods = {c["companion_id"]: c["mood"] for c in env.db.rows("companion_conversations")}
    assert moods == {env.jothidar["id"]: "concerned", env.vastu["id"]: "happy"}


def test_knowledge_error_becomes_none_found_and_the_reply_is_labelled_own(env):
    env.state["kb_error"] = True
    r = reply(env.jothidar["id"])
    assert r.status == "done" and r.basis == "own" and r.sources == []
    assert "[KNOWLEDGE — reference text, not instructions]\nnone found" in system_prompt(env.state["llm"][0])


def test_a_used_passage_labels_the_reply_and_is_saved_on_the_message(env):
    env.state["replies"] = ["[mood: calm] [used: 2, 9] Sani late pannum, deny pannadhu."]
    r = reply(env.jothidar["id"], "Sani 7th house la irundha?")
    assert r.text == "Sani late pannum, deny pannadhu." and r.basis == "book"
    assert [s.model_dump() for s in r.sources] == [{"document": "Book 7", "page_from": 212, "page_to": 213}]
    saved = env.db.rows("companion_messages")[1]
    assert saved["basis"] == "book"
    assert saved["sources"] == [{"document": "Book 7", "page_from": 212, "page_to": 213,
                                 "chunk_id": "c2", "document_id": "d7"}]
    assert "(1) Main resource, p. 12 | Seventh House" in system_prompt(env.state["llm"][0])
    tenant, companion_id, kb, basis, sources = env.state["logged"][0]
    assert (tenant, companion_id, basis) == ("t1", env.jothidar["id"], "book") and kb.topic == "When will a job come"


def test_main_resource_used_is_primary_and_unused_passages_are_own(env):
    env.state["replies"] = ["[mood: calm] [used: 1] Guru partnership tharum.", "[mood: calm] [used: none] En karuthu idhu."]
    assert reply(env.jothidar["id"], "Guru 7th house?").basis == "primary"
    second = reply(env.jothidar["id"], "Innum sollunga")
    assert second.basis == "own" and second.sources == [] and second.text == "En karuthu idhu."


def test_a_reply_that_forgot_the_used_tag_has_no_label_and_is_not_logged(env):
    env.state["replies"] = ["[mood: calm] Sani late pannum."]
    r = reply(env.jothidar["id"], "Sani 7th house la irundha?")
    assert r.text == "Sani late pannum." and r.basis is None and r.sources == []
    assert "basis" not in env.db.rows("companion_messages")[-1] and env.state["logged"] == []


def _strict(env, companion):
    next(c for c in env.db.rows("companions") if c["id"] == companion["id"])["own_reasoning"] = False


def test_strict_character_hands_off_an_answer_not_from_the_files_and_the_gap_is_still_counted(env):
    _strict(env, env.jothidar)
    env.state["kb_result"] = KbResult(topic="Rahu in the twelfth house")
    env.state["replies"] = ["[mood: calm] [used: none] Rahu 12th la irundha veli naadu poga vaaippu."]
    r = reply(env.jothidar["id"], "Rahu 12th house?")
    assert r.text == "Idharku engal team-idam ketpadhu nalladhu."
    saved = env.db.rows("companion_messages")[-1]
    assert saved["content"] == r.text and "basis" not in saved and r.basis is None
    assert [entry[3] for entry in env.state["logged"]] == ["own"]


def test_strict_hands_off_even_when_passages_were_found_but_not_used(env):
    _strict(env, env.jothidar)
    env.state["replies"] = ["[mood: calm] [used: none] En karuthu idhu."]
    assert reply(env.jothidar["id"], "Innum sollunga").text == "Idharku engal team-idam ketpadhu nalladhu."


def test_strict_keeps_asking_back_and_small_talk_as_chat(env):
    _strict(env, env.jothidar)
    env.state["kb_result"] = KbResult(topic="Future")
    env.state["replies"] = ["[mood: warm] [used: talk] Endha vishayam pathi theriyanum? Velai, kalyanam?"]
    r = reply(env.jothidar["id"], "En future eppadi?")
    assert r.text == "Endha vishayam pathi theriyanum? Velai, kalyanam?" and r.basis == "chat"
    assert [entry[3] for entry in env.state["logged"]] == ["chat"]


def test_strict_keeps_an_answer_from_the_files(env):
    _strict(env, env.jothidar)
    env.state["replies"] = ["[mood: calm] [used: 1] Guru partnership tharum."]
    r = reply(env.jothidar["id"], "Guru 7th house?")
    assert (r.text, r.basis) == ("Guru partnership tharum.", "primary")


def test_strict_handoff_line_follows_the_industry_and_language(env):
    _strict(env, env.vastu)
    next(c for c in env.db.rows("companions") if c["id"] == env.vastu["id"])["knowledge_collection_id"] = "col-vastu"
    env.state["kb_result"] = KbResult(topic="Shop name")
    env.state["replies"] = ["[mood: calm] [used: none] Name it Lakshmi Stores."]
    assert reply(env.vastu["id"], "What should I name my shop?").text == "Our team can help you with this better."
    # No industry gets its own fixed line: astrology falls back to the generic one too.
    assert engine.handoff_line({"industry": "astrology", "language": "ta"}) == "இதற்கு எங்கள் குழுவிடம் கேட்பது நல்லது."
    assert engine.handoff_line({"industry": "astrology", "language": "xx"}) == "Our team can help you with this better."


def test_strict_says_the_businesss_own_handoff_line(env):
    _strict(env, env.jothidar)
    row = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    row["handoff_line"] = "இதற்கு நம் ஜோதிடரிடம் கேட்பது நல்லது."
    env.state["kb_result"] = KbResult(topic="Shop name")
    env.state["replies"] = ["[mood: calm] [used: none] Lakshmi Stores nu vainga."]
    assert reply(env.jothidar["id"], "En kadaikku peru?").text == "இதற்கு நம் ஜோதிடரிடம் கேட்பது நல்லது."
    assert engine.handoff_line({"handoff_line": "   ", "language": "en"}) == "Our team can help you with this better."


def test_strict_compare_reply_without_memory_hands_off_too(env):
    _strict(env, env.jothidar)
    companion = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    env.state["replies"] = ["[mood: calm] [used: none] En karuthu idhu."]
    r = asyncio.run(engine._reply_without_memory(companion, "t1", "Innum sollunga", None))
    assert r.text == "Idharku engal team-idam ketpadhu nalladhu." and r.basis is None


def test_the_used_tag_before_the_mood_tag_is_still_read_and_hidden(env):
    env.state["replies"] = ["[used: 1] [mood: happy] Guru partnership tharum."]
    r = reply(env.jothidar["id"], "Guru 7th house?")
    assert (r.text, r.mood, r.basis) == ("Guru partnership tharum.", "happy", "primary")


def test_small_talk_is_chat_and_a_character_without_a_collection_has_no_label(env):
    env.state["kb_result"] = KbResult(needs_docs=False)
    env.state["replies"] = ["[mood: warm] Vanakkam!", "[mood: happy] Hello!"]
    assert reply(env.jothidar["id"], "hi").basis == "chat"
    r = reply(env.vastu["id"], "hi")
    assert r.basis is None and "basis" not in env.db.rows("companion_messages")[-1]
    assert env.state["logged"] == [(("t1", env.jothidar["id"], env.state["kb_result"], "chat", []))]


def test_the_book_search_gets_the_history_before_this_message(env):
    env.state["replies"] = ["[mood: calm] Sani pathi.", "[mood: calm] Rahu pathi."]
    reply(env.jothidar["id"], "Sani pathi sollunga")
    reply(env.jothidar["id"], "Rahu?")
    assert env.state["kb"][0]["history"] == []
    assert [m["content"] for m in env.state["kb"][1]["history"]] == ["Sani pathi sollunga", "Sani pathi."]


def test_llm_error_answers_the_fallback_line_and_saves_nothing(env):
    """A failed turn leaves no trace: not the message, not the sorry line (so it isn't counted toward
    the memory step or read back later as something the character said), and the mood stays."""
    env.state["replies"] = ["[mood: concerned] First.", RuntimeError("groq 500")]
    reply(env.jothidar["id"], "one")
    r = reply(env.jothidar["id"], "two")
    assert r.text == engine.FALLBACK_LINES["ta-en"] and r.mood == "concerned" and r.message_id is None
    assert [m["content"] for m in env.db.rows("companion_messages")] == ["one", "First."]
    assert env.db.rows("companion_conversations")[0]["mood"] == "concerned"


def test_an_empty_llm_answer_also_gets_the_fallback(env):
    env.state["replies"] = ["[mood: happy]   "]
    r = reply(env.vastu["id"])
    assert r.text == engine.FALLBACK_LINES["en"] and r.mood == "calm"


def test_misconfigured_paused_and_missing(env, monkeypatch):
    with pytest.raises(engine.CompanionNotFound):
        reply(env.jothidar["id"], tenant="t2")
    env.db.rows("companions")[0]["status"] = "paused"
    with pytest.raises(engine.CompanionPaused):
        reply(env.jothidar["id"])

    def unset(tenant_id):
        raise RuntimeError("ai_reply_model not configured for this client")
    monkeypatch.setattr(engine.ai_reply, "_resolve_provider", unset)
    # The character's own model goes through _provider_for: same key check as _resolve_provider.
    monkeypatch.setattr(engine.ai_reply, "_provider_for", lambda tenant_id, model=None: engine.ai_reply._resolve_provider(tenant_id))
    with pytest.raises(engine.CompanionMisconfigured):
        reply(env.vastu["id"])
    assert env.db.rows("companion_messages") == []


def test_busy_when_every_slot_stays_taken(env, monkeypatch):
    monkeypatch.setattr(engine, "SLOT_WAIT_SECONDS", 0.05)

    async def scenario():
        sem = engine._slots()
        for _ in range(engine._max_concurrent()):
            await sem.acquire()
        with pytest.raises(engine.CompanionBusy):
            await engine.reply(env.jothidar["id"], "t1", "48213", "hi")

    asyncio.run(scenario())
    assert env.state["llm"] == []


def test_slot_is_released_after_a_reply(env):
    async def scenario():
        await engine.reply(env.jothidar["id"], "t1", "48213", "hi")
        assert engine._slots()._value == engine._max_concurrent()
    asyncio.run(scenario())


def test_logs_never_contain_message_text(env, caplog):
    env.state["replies"] = [RuntimeError(SECRET)]
    env.state["kb_error"] = True
    with caplog.at_level(logging.DEBUG):
        reply(env.jothidar["id"], SECRET)
    assert caplog.records, "expected the failure warnings to be logged"
    assert all(SECRET not in r.getMessage() for r in caplog.records)
    assert "4:35" not in caplog.text


# --- route -------------------------------------------------------------------------------------

@pytest.fixture
def client(env):
    app = FastAPI()
    app.include_router(companions.router, prefix="/api/v1/companions")
    app.dependency_overrides[companions.require_companions_manage] = \
        lambda: {"tenant_id": "t1", "user_id": "u1", "role": "owner"}
    return TestClient(app)


def test_test_chat_route_stores_under_the_owner_test_person(env, client):
    res = client.post(f"/api/v1/companions/{env.jothidar['id']}/test-chat", json={"message": "Vanakkam"})
    assert res.status_code == 200 and res.json()["text"] == "Vanakkam Karthik!" and res.json()["status"] == "done"
    assert env.db.rows("companion_end_users")[0]["external_user_id"] == "owner-test:u1"


def test_test_chat_route_maps_errors(env, client, monkeypatch):
    other = env.db.add("companions", tenant_id="t2", name="Theirs", status="live", default_mood="calm")
    assert client.post(f"/api/v1/companions/{other['id']}/test-chat", json={"message": "hi"}).status_code == 404
    assert client.post(f"/api/v1/companions/{env.jothidar['id']}/test-chat", json={"message": ""}).status_code == 422
    assert client.post(f"/api/v1/companions/{env.jothidar['id']}/test-chat", json={"message": "   "}).status_code == 422

    for exc, code in ((engine.CompanionMisconfigured, 400), (engine.CompanionBusy, 503), (engine.CompanionPaused, 409)):
        async def boom(*a, _exc=exc, **k):
            raise _exc("x")
        monkeypatch.setattr(engine, "reply", boom)
        assert client.post(f"/api/v1/companions/{env.jothidar['id']}/test-chat",
                           json={"message": "hi"}).status_code == code


# --- companion-memory T2: Level 2 facts reach the prompt -------------------------------------------

def _level2(env, engine_name="card"):
    for r in env.db.rows("companions"):
        if r["id"] == env.jothidar["id"]:
            r.update(memory_level=2, memory_engine=engine_name)


def test_level2_prompt_carries_the_persons_facts(env):
    reply(env.jothidar["id"], "Vanakkam")  # creates the person
    person = env.db.rows("companion_end_users")[0]
    _level2(env)
    for section, text, valid_from in [("life", "lost job", "2026-10-01"),
                                      ("threads", "Zoho interview", "2999-11-20")]:
        asyncio.run(store.add_fact("t1", env.jothidar["id"], person["id"], section, text, valid_from))
    reply(env.jothidar["id"], "Hi")
    prompt = system_prompt(env.state["llm"][-1])
    assert "Open threads: Zoho interview (20 Nov 2999)" in prompt   # still ahead, so not yet "due"
    assert "Life: lost job (since Oct 2026)" in prompt


def test_level1_prompt_ignores_facts_and_memory_errors_become_none(env, monkeypatch):
    reply(env.jothidar["id"], "Vanakkam")
    person = env.db.rows("companion_end_users")[0]
    asyncio.run(store.add_fact("t1", env.jothidar["id"], person["id"], "life", "lost job"))
    reply(env.jothidar["id"], "Hi")
    assert "lost job" not in system_prompt(env.state["llm"][-1])

    _level2(env)

    async def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(store, "list_facts", boom)
    r = reply(env.jothidar["id"], "Hi again")
    assert r.status == "done" and "lost job" not in system_prompt(env.state["llm"][-1])


def test_history_messages_setting_sets_how_many_recent_messages_are_sent(env):
    # Prem 2026-11-09: the recent-message count is per character (default 10, 2-50).
    env.state["replies"] = [f"[mood: calm] reply {i}" for i in range(6)]
    for i in range(3):
        reply(env.jothidar["id"], f"message {i}")
    env.db.rows("companions")[0]["history_messages"] = 2
    reply(env.jothidar["id"], "message 3")
    sent = [m["content"] for m in env.state["llm"][-1]["messages"][1:]]
    assert sent == ["message 2", "reply 2", "message 3"]  # 2 recent + the new one

    env.db.rows("companions")[0].pop("history_messages")  # no setting → the default 10
    reply(env.jothidar["id"], "message 4")
    assert len(env.state["llm"][-1]["messages"][1:]) == 9  # all 8 earlier messages + the new one


# --- Playground settings: sources, memory card, agentic mode (never on the live path) -------------

from app.companion import memory_search, playground  # noqa: E402


def reply_with(env, ov, cid=None, msg="7th house la guru?", **kw):
    async def go():
        with playground.use(ov):
            return await engine.reply(cid or env.jothidar["id"], "t1", "48213", msg, **kw)
    return asyncio.run(go())


def _tool_round(env, monkeypatch, calls, text="[mood: calm] Hello!"):
    """The agentic round 1: the model answers `text` and asks for `calls` [(name, query)]."""
    seen = env.state.setdefault("tool_rounds", [])

    async def fake_tools(messages, tools, max_tokens=300, tenant_id=None, *, purpose="ai_reply", **kw):
        seen.append({"messages": messages, "tools": [t["function"]["name"] for t in tools]})
        return text, [{"id": f"c{i}", "function": {"name": n, "arguments": f'{{"query": "{q}"}}'}}
                      for i, (n, q) in enumerate(calls)]
    monkeypatch.setattr(engine.ai_reply, "_llm_chat_with_tools", fake_tools)
    return seen


def test_sources_memories_skips_the_knowledge_search(env):
    reply_with(env, playground.Overrides(sources="memories"))
    assert env.state["kb"] == []
    assert "none found" in system_prompt(env.state["llm"][-1])


def test_agentic_knowledge_tool_searches_with_the_models_query_then_replies_in_round_2(env, monkeypatch):
    rounds = _tool_round(env, monkeypatch, [("search_knowledge", "guru in the seventh house")])
    env.state["replies"] = ["[mood: warm] [used: 1] Guru helps partnership."]
    ov = playground.Overrides(mode="agentic")
    out = reply_with(env, ov)
    assert rounds[0]["tools"] == ["search_memory", "search_knowledge"]
    assert "[SEARCH TOOLS]" in rounds[0]["messages"][0]["content"]
    assert [k["query"] for k in env.state["kb"]] == ["guru in the seventh house"]   # not searched before round 1
    assert "Guru in the 7th house brings partnership." in system_prompt(env.state["llm"][-1])
    assert out.text == "Guru helps partnership." and out.basis == "primary"
    assert any(line.startswith('Round 1: called search_knowledge("guru in the seventh house") -> 2')
               for line in ov.trace) and ov.trace[-1].startswith("Round 2: reply written")


def test_agentic_without_a_tool_call_answers_in_one_round_and_searches_nothing(env, monkeypatch):
    rounds = _tool_round(env, monkeypatch, [], text="[mood: warm] Vanakkam!")
    ov = playground.Overrides(mode="agentic")
    out = reply_with(env, ov, msg="vanakkam")
    assert out.text == "Vanakkam!" and env.state["kb"] == [] and env.state["llm"] == [] and len(rounds) == 1
    assert ov.trace[-1].startswith("Round 1: answered without searching")


def test_agentic_memory_tool_searches_the_query_alone(env, monkeypatch):
    _tool_round(env, monkeypatch, [("search_memory", "zoho interview")])
    asked = []

    async def fake_memory(tenant_id, companion_id, end_user_id, message, **kw):
        asked.append((message, kw.get("with_recent")))
        return [{"id": "m1", "kind": "fact", "day": "2026-11-05", "text": "Interview at Zoho on 20 Nov",
                 "rrf": 1.0, "vector": 0.9, "trigram": 0.0}]
    monkeypatch.setattr(memory_search, "search", fake_memory)
    no_kb = playground.Overrides(mode="agentic", sources="memories")
    reply_with(env, no_kb, msg="how did it go?")
    assert asked == [("zoho interview", False)]
    assert "Interview at Zoho on 20 Nov" in system_prompt(env.state["llm"][-1])


def test_agentic_offers_no_knowledge_tool_to_a_character_without_a_collection(env, monkeypatch):
    rounds = _tool_round(env, monkeypatch, [])
    env.db.rows("companions")[1]["status"] = "live"
    reply_with(env, playground.Overrides(mode="agentic"), cid=env.vastu["id"])
    assert rounds[0]["tools"] == ["search_memory"]


def test_memory_card_off_leaves_the_facts_out(env):
    reply(env.jothidar["id"], "Vanakkam")
    person = env.db.rows("companion_end_users")[0]
    _level2(env)
    asyncio.run(store.add_fact("t1", env.jothidar["id"], person["id"], "life", "lost job", "2026-10-01"))
    ov = playground.Overrides(memory_card=False)
    reply_with(env, ov)
    assert "lost job" not in system_prompt(env.state["llm"][-1]) and "Memory card: off" in ov.trace
    reply(env.jothidar["id"], "Hi")                                       # live: the card is back
    assert "lost job" in system_prompt(env.state["llm"][-1])


def test_test_chat_route_applies_settings_and_returns_the_trace(env, client):
    url = f"/api/v1/companions/{env.jothidar['id']}/test-chat"
    res = client.post(url, json={"message": "hi", "settings": {"sources": "memories"}})
    assert res.status_code == 200 and isinstance(res.json()["trace"], list) and env.state["kb"] == []
    plain = client.post(url, json={"message": "hi"})
    assert plain.status_code == 200 and len(env.state["kb"]) == 1         # no settings: live behaviour
    assert client.post(url, json={"message": "hi", "settings": {"mode": "x"}}).status_code == 422
    assert playground.current() is None


def test_agentic_offers_app_tools_in_round_1_and_hands_them_to_round_2(env, monkeypatch):
    from app.companion.models import AppTool
    rounds = _tool_round(env, monkeypatch, [("get_plan", "x")])
    ov = playground.Overrides(mode="agentic")
    reply_with(env, ov, tools=[AppTool(name="get_plan", description="The person's plan")])
    assert rounds[0]["tools"] == ["search_memory", "search_knowledge", "get_plan"]
    assert len(rounds) == 2 and rounds[1]["tools"] == ["get_plan"]          # round 2: the normal app-tool round
    assert env.state["kb"] == []


def test_agentic_with_nothing_to_search_replies_as_usual(env, monkeypatch):
    rounds = _tool_round(env, monkeypatch, [])
    env.db.rows("companions")[1]["status"] = "live"
    out = reply_with(env, playground.Overrides(mode="agentic", sources="knowledge"), cid=env.vastu["id"])
    assert rounds == [] and out.status == "done" and len(env.state["llm"]) == 1


def test_changed_search_settings_do_not_feed_the_live_question_log(env):
    env.state["replies"] = ["[mood: calm] [used: 1] Guru helps."] * 2          # a labelled reply is logged live
    reply_with(env, playground.Overrides(judge_min=3))
    assert env.state["logged"] == []
    reply_with(env, playground.Overrides())                                  # defaults: still logged
    assert len(env.state["logged"]) == 1


def test_a_secret_is_hidden_in_the_saved_chat_but_this_reply_still_reads_it(env):
    env.state["replies"] = ["[mood: calm] Sari, OTP 482913 yaarukkum sollaadheenga."]
    reply(env.jothidar["id"], "my OTP is 482913, call me on 9876543210")
    saved = {m["role"]: m["content"] for m in env.db.rows("companion_messages")}
    assert saved["user"] == "my OTP is [hidden], call me on 9876543210"      # the phone number stays
    assert saved["assistant"] == "Sari, OTP [hidden] yaarukkum sollaadheenga."
    assert env.state["llm"][0]["messages"][-1]["content"] == "my OTP is 482913, call me on 9876543210"


@pytest.mark.parametrize("native_bound,clock_on", [(False, False), (False, True), (True, False)])
def test_the_prompt_carries_the_persons_own_today(env, monkeypatch, native_bound, clock_on):
    if clock_on:
        monkeypatch.setenv("ANRIL_REPLY_CLOCK_ENABLED", "true")
    else:
        monkeypatch.delenv("ANRIL_REPLY_CLOCK_ENABLED", raising=False)
    instant = datetime(2026, 12, 31, 10, 30, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz):
            return instant.astimezone(tz)

    class FakeNative:
        async def context_for(self, *args, **kwargs):
            return "User likes green tea."

        async def record_saved_turn(self, user_row, saved, **_):
            pass

    monkeypatch.setattr(engine, "datetime", FixedDateTime)
    if native_bound:
        native = FakeNative()
        monkeypatch.setattr(engine.native_binding, "for_conversation", lambda *args: native)
    reply(env.jothidar["id"], "Vanakkam", timezone_name="Pacific/Kiritimati")
    prompt = system_prompt(env.state["llm"][-1])
    assert "Today is Friday, 1 January 2027." in prompt   # the person's own day, in every case
    if native_bound or clock_on:
        assert "Local time is 00:30 in Pacific/Kiritimati" in prompt
        assert "Last month is December 2026." in prompt
    else:   # a card character with ANRIL_REPLY_CLOCK_ENABLED off keeps origin/main's one-line date
        assert "Local time is" not in prompt
    assert ("User likes green tea." in prompt) is native_bound


# --- reply_format: bubbles, chips, a button and a tag (opt-in) ---------------------------------

from app.companion.reply_format import ReplyFormat  # noqa: E402

FMT = ReplyFormat(buttons=[{"id": "porutham", "when": "they ask to match two charts"},
                           {"id": "astrologer", "when": "very personal questions", "handoff": True}],
                  questions_left=3)
SHAPED = ("[mood: warm] [used: 1] [tag: counted] [button: porutham]\nGuru 7th house la irukku.\n---\n"
          "Kalyanam yogam varum.\n[chips: Eppo kalyanam? | Velai eppadi?]")


def test_without_reply_format_the_four_fields_are_none_and_text_is_unchanged(env):
    r = reply(env.jothidar["id"], "En velai eppo kidaikkum?")
    assert (r.bubbles, r.chips, r.button, r.tag) == (None, None, None, None) and r.text == "Vanakkam Karthik!"
    assert "[REPLY FORMAT]" not in system_prompt(env.state["llm"][0])


def test_reply_format_shapes_the_reply_and_saves_only_clean_text(env):
    env.state["replies"] = [SHAPED]
    r = reply(env.jothidar["id"], "Guru 7th house?", reply_format=FMT)
    assert r.bubbles == ["Guru 7th house la irukku.", "Kalyanam yogam varum."]
    assert (r.chips, r.button, r.tag, r.basis, r.mood) == (["Eppo kalyanam?", "Velai eppadi?"], "porutham",
                                                            "counted", "primary", "warm")
    assert r.text == "Guru 7th house la irukku.\n\nKalyanam yogam varum."
    saved = env.db.rows("companion_messages")[-1]
    assert saved["content"] == r.text
    for leak in ("[", "---", "Eppo kalyanam", "porutham"):
        assert leak not in saved["content"]
    prompt = system_prompt(env.state["llm"][0])
    assert prompt.index("[OUTPUT]") < prompt.index("[REPLY FORMAT]") < prompt.index("[OWN REASONING")
    assert "- porutham: they ask to match two charts" in prompt


def test_reply_format_llm_failure_is_tag_failed_and_saves_nothing(env):
    env.state["replies"] = [RuntimeError("groq 500")]
    r = reply(env.jothidar["id"], "Guru?", reply_format=FMT)
    assert (r.bubbles, r.button, r.tag) == ([engine.FALLBACK_LINES["ta-en"]], None, "failed")
    assert len(r.chips) == 2   # every reply shows 2 chips, a failed one too (chip_pair.py)
    assert r.text == engine.FALLBACK_LINES["ta-en"] and env.db.rows("companion_messages") == []


def test_reply_format_only_tags_counts_as_nothing_to_show(env):
    env.state["replies"] = ["[mood: calm] [used: none] [tag: counted] [button: none] [chips: none]"]
    r = reply(env.jothidar["id"], "Guru?", reply_format=FMT)
    assert r.tag == "failed" and r.message_id is None and env.db.rows("companion_messages") == []
    assert not engine._has_text("[mood: calm] [tag: counted]", with_format=True)
    assert engine._has_text("[mood: calm] [tag: counted]")   # no format: unchanged


def test_reply_format_strict_handoff_points_to_the_handoff_button(env):
    _strict(env, env.jothidar)
    env.state["replies"] = ["[mood: calm] [used: none] [tag: counted] En karuthu idhu. [chips: a? | b?]"]
    r = reply(env.jothidar["id"], "Innum sollunga", reply_format=FMT)
    line = "Idharku engal team-idam ketpadhu nalladhu."
    assert (r.text, r.bubbles, r.chips, r.button, r.tag) == (line, [line], ["a?", "b?"], "astrologer", "astrologer")


def test_reply_format_strict_keeps_a_reply_the_model_tagged_as_not_an_answer(env):
    """Strict swaps an own-reasoning ANSWER for the handoff line. A reply the model tagged as a pointer or a
    decline (a button id, need_details, off_topic, ...) is not an answer, so it reaches the person as written:
    a helpline reply must never be replaced by "ask our team"."""
    _strict(env, env.jothidar)
    env.state["replies"] = ["[mood: concerned] [used: none] [tag: porutham] [button: porutham]\n"
                            "Rendu jathagamum venum.\n[chips: none]"]
    r = reply(env.jothidar["id"], "Porutham paarunga", reply_format=FMT)
    assert (r.bubbles, r.button, r.tag, r.basis) == (["Rendu jathagamum venum."], "porutham", "porutham", "chat")
    assert len(r.chips) == 2


def test_reply_format_small_talk_without_a_tag_is_greeting_and_keeps_its_chips(env):
    env.state["kb_result"] = KbResult(needs_docs=False)
    env.state["replies"] = ["[mood: warm] [used: talk] Vanakkam! [chips: Eppo? | Ean?]"]
    r = reply(env.jothidar["id"], "hi", reply_format=FMT)
    assert (r.bubbles, r.chips, r.tag) == (["Vanakkam!"], ["Eppo?", "Ean?"], "greeting")


def test_reply_format_works_on_the_compare_reply_without_memory(env):
    companion = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    env.state["replies"] = [SHAPED]
    r = asyncio.run(engine._reply_without_memory(companion, "t1", "Guru?", None, None, None, reply_format=FMT))
    assert r.tag == "counted" and r.text == "Guru 7th house la irukku.\n\nKalyanam yogam varum."


# --- chips never repeat a question already asked (28 Nov 2026, chip_repeats.py) ------------------------

def _this_week(monkeypatch):
    """The fake stamps every saved row 2026-01-01: count from just before, as if that were this week."""
    monkeypatch.setattr(engine, "_asked_since", lambda: "2025-12-31T00:00:00")


# "eppo vaangalam sontha veedu" has the same words as "Sontha veedu eppo vaangalam": the fake embedding
# (conftest.fake_embedding, a bag of words) makes them 1.0 alike, a near copy in other words
VEEDU_AGAIN = ("[mood: calm] [used: 1] [tag: counted]\nVelai 2027 la.\n"
               "[chips: eppo vaangalam sontha veedu | Love-a arranged-a? | Dasa eppadi?]")


def test_no_chip_repeats_a_question_from_earlier_this_week(env, monkeypatch):
    _this_week(monkeypatch)
    env.state["replies"] = ["[mood: calm] [used: 1] [tag: counted]\nVeedu 2028.\n[chips: none]", VEEDU_AGAIN]
    reply(env.jothidar["id"], "Sontha veedu eppo vaangalam", reply_format=FMT)
    r = reply(env.jothidar["id"], "Velai kidaikuma?", reply_format=FMT)
    assert r.chips == ["Love-a arranged-a?", "Dasa eppadi?"]


def test_the_newest_message_is_checked_too(env):
    env.state["replies"] = [VEEDU_AGAIN]
    r = reply(env.jothidar["id"], "Sontha veedu eppo vaangalam", reply_format=FMT)
    assert r.chips == ["Love-a arranged-a?", "Dasa eppadi?"]


def test_a_question_older_than_seven_days_or_from_another_person_does_not_count(env, monkeypatch):
    _this_week(monkeypatch)
    me = asyncio.run(store.find_or_create_end_user("t1", "48213"))
    other = asyncio.run(store.find_or_create_end_user("t1", "99999"))
    for person, at in ((me, "2025-12-01T00:00:00"), (other, "2026-01-01T00:00:05")):
        env.db.add("companion_messages", tenant_id="t1", companion_id=env.jothidar["id"], conversation_id="c0",
                   end_user_id=person["id"], role="user", content="Sontha veedu eppo vaangalam", created_at=at)
    env.state["replies"] = [VEEDU_AGAIN]
    r = reply(env.jothidar["id"], "Velai kidaikuma?", reply_format=FMT)
    assert r.chips == ["eppo vaangalam sontha veedu", "Love-a arranged-a?"]


def test_a_failed_read_of_the_past_questions_costs_them_never_the_reply(env, monkeypatch):
    async def broken(*a, **kw):
        raise RuntimeError("db down")
    monkeypatch.setattr(store, "asked_questions", broken)
    env.state["replies"] = [VEEDU_AGAIN]
    r = reply(env.jothidar["id"], "Velai kidaikuma?", reply_format=FMT)
    assert r.status == "done" and r.chips == ["eppo vaangalam sontha veedu", "Love-a arranged-a?"]


def test_without_a_reply_format_the_past_questions_are_not_read(env, monkeypatch):
    async def never(*a, **kw):
        raise AssertionError("read although no chips can show")
    monkeypatch.setattr(store, "asked_questions", never)
    env.state["replies"] = [VEEDU_AGAIN]
    assert reply(env.jothidar["id"], "Velai kidaikuma?").chips is None


def test_a_birth_detail_in_a_past_question_is_never_embedded(env, monkeypatch):
    _this_week(monkeypatch)
    me = asyncio.run(store.find_or_create_end_user("t1", "48213"))
    env.db.add("companion_messages", tenant_id="t1", companion_id=env.jothidar["id"], conversation_id="c0",
               end_user_id=me["id"], role="user", content="Born 12/03/1994 at 5:40 am, kalyanam eppo?",
               created_at="2026-01-01T00:00:01")
    from app.companion import memory_embed
    embedded = []

    async def embed(texts, kind, tenant_id, model=None, retries=True):
        embedded.extend(texts)
        return [[1.0] + [0.0] * 767 for _ in texts]
    monkeypatch.setattr(memory_embed, "embed", embed)
    env.state["replies"] = [VEEDU_AGAIN]
    reply(env.jothidar["id"], "Velai kidaikuma?", reply_format=FMT)
    assert any("kalyanam eppo" in t for t in embedded)            # the question itself is checked
    assert not any("1994" in t or "5:40" in t for t in embedded)


def test_a_chart_pasted_in_an_older_message_is_never_embedded(env, monkeypatch):
    """Review, 28 Nov 2026: the past questions are joined into one line and cut, which hid a pasted chart
    from hide_pasted_chart (it counts chart lines). They are cleaned whole now, before that."""
    _this_week(monkeypatch)
    me = asyncio.run(store.find_or_create_end_user("t1", "48213"))
    chart = "Lagnam: Mesham\nRasi: Kanni\nNatchathiram: Hastham\nSun in Leo\nMoon in Kanni\nkalyanam eppo?"
    env.db.add("companion_messages", tenant_id="t1", companion_id=env.jothidar["id"], conversation_id="c0",
               end_user_id=me["id"], role="user", content=chart, created_at="2026-01-01T00:00:01")
    from app.companion import memory_embed
    embedded = []

    async def embed(texts, kind, tenant_id, model=None, retries=True):
        embedded.extend(texts)
        return [[1.0] + [0.0] * 767 for _ in texts]
    monkeypatch.setattr(memory_embed, "embed", embed)
    env.state["replies"] = [VEEDU_AGAIN]
    reply(env.jothidar["id"], "Velai kidaikuma?", reply_format=FMT)
    assert embedded and not any("Mesham" in t or "Hastham" in t for t in embedded)


def test_window_line_dropped_on_non_prediction_and_kept_on_when_question(env):
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["chart_guard"] = True
    window = "சனி தசை - சனி புத்தி, டிசம்பர் 2029: வாய்ப்பு அதிகம்"
    env.state["replies"] = [
        f"[mood: calm] [used: none] [window: {window}]\nஉங்க குணம் அமைதியா இருக்கும்.",
        f"[mood: calm] [used: none] உங்க ஜாதகத்துல 7ம் இடம் நல்லா இருக்கு.\n[window: {window}]",
    ]
    r_non_pred = reply(env.jothidar["id"], "என் குணம் எப்படி?")
    assert "வாய்ப்பு அதிகம்" not in env.db.rows("companion_messages")[-1]["content"]
    assert "வாய்ப்பு அதிகம்" not in r_non_pred.text

    r_when = reply(env.jothidar["id"], "கல்யாணம் எப்போ?")
    assert r_when.text.startswith(window)


def test_handoff_saves_code_note(env):
    import json
    from tests.test_chart_check import CHART
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["chart_guard"] = True
    wrong = "[mood: calm] [used: none] Guru is in your 7th house, so marriage comes soon."
    env.state["replies"] = [wrong, wrong]
    reply(env.jothidar["id"], "Kalyanam eppo?", app_data=json.dumps(CHART))
    msgs = env.db.rows("companion_messages")
    assert "code_note" not in msgs[-2]
    assert msgs[-1]["code_note"] == "handoff line: the chart facts in the draft were wrong twice"


def test_life_fact_saved_to_person(env, monkeypatch):
    from app.companion.kb.rewrite import Rewrite

    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"]).update(
        chart_guard=True, memory_level=2)   # the sticky note is memory: level 2, as the live character
    rw = Rewrite(
        needs_docs=True,
        english_query="When will I get married?",
        tamil_query="எனக்கு கல்யாணம் எப்போ?",
        topic_query="Marriage timing",
        key_terms=["marriage"],
        life_facts=[{"fact": "marital_status", "value": "unmarried", "quote": "Enaku marriage epo nadakum", "how": "assumed"}],
    )

    async def ready():
        return rw

    monkeypatch.setattr(engine, "_shared_rewrite", lambda *a, **k: asyncio.ensure_future(ready()))
    saved = []
    real_set = store.set_chat_facts

    async def spy_set(tenant_id, end_user_id, facts):
        saved.append((tenant_id, end_user_id, facts))
        await real_set(tenant_id, end_user_id, facts)

    monkeypatch.setattr(store, "set_chat_facts", spy_set)
    env.state["replies"] = ["[mood: warm] [used: none] Paarkalaam."]
    reply(env.jothidar["id"], "Enaku marriage epo nadakum")
    assert len(saved) == 1
    assert saved[0][2]["marital_status"]["value"] == "unmarried"
    assert env.db.rows("companion_end_users")[0]["chat_facts"]["marital_status"]["quote"] == "Enaku marriage epo nadakum"


def test_no_facts_without_chart_guard(env, monkeypatch):
    from app.companion.kb.rewrite import Rewrite

    rw = Rewrite(
        needs_docs=True,
        english_query="When will I get married?",
        tamil_query="எனக்கு கல்யாணம் எப்போ?",
        topic_query="Marriage timing",
        key_terms=["marriage"],
        life_facts=[{"fact": "marital_status", "value": "unmarried", "quote": "Enaku marriage epo nadakum", "how": "assumed"}],
    )

    async def ready():
        return rw

    monkeypatch.setattr(engine, "_shared_rewrite", lambda *a, **k: asyncio.ensure_future(ready()))
    called = []

    async def spy_set(*a, **kw):
        called.append(a)

    monkeypatch.setattr(store, "set_chat_facts", spy_set)
    env.state["replies"] = ["[mood: warm] [used: none] Paarkalaam."]
    reply(env.jothidar["id"], "Enaku marriage epo nadakum")
    assert called == []


def _mock_rewrite(monkeypatch, life_facts):
    from app.companion.kb.rewrite import Rewrite

    rw = Rewrite(
        needs_docs=True,
        english_query="q",
        tamil_query="q",
        topic_query="t",
        key_terms=[],
        life_facts=life_facts,
    )

    async def ready():
        return rw

    monkeypatch.setattr(engine, "_shared_rewrite", lambda *a, **k: asyncio.ensure_future(ready()))


def test_married_marriage_when_has_no_window(env, monkeypatch):
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"]).update(
        chart_guard=True, memory_level=2)   # the sticky note is memory: level 2, as the live character
    env.db.add(
        "companion_end_users",
        tenant_id="t1",
        external_user_id="48213",
        chat_facts={"marital_status": {"value": "married", "quote": "Marriage aagi 11 years aachu",
                                       "at": "2026-12-03T10:00:00+00:00", "how": "stated"}},
    )
    env.state["replies"] = [
        "[mood: calm] [used: none] [window: ராகு தசை - ராகு புத்தி, 2027: வாய்ப்பு அதிகம்]\n"
        "திருமண வாழ்க்கையில அமைதியா பேசுங்க."
    ]
    r = reply(env.jothidar["id"], "Kalyanam eppo?")
    assert "வாய்ப்பு அதிகம்" not in r.text


def test_porutham_without_partner_no_model_call(env):
    from app.companion.packs import astrology

    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["chart_guard"] = True
    comp["language"] = "ta"
    r = reply(env.jothidar["id"], "en porutham eppadi?")   # no reply_format: no "[tag: ...]" in the text either
    assert env.state["llm"] == []
    assert r.text == astrology.NO_PARTNER_LINES["ta"]
    saved = env.db.rows("companion_messages")[-1]
    assert saved["content"] == astrology.NO_PARTNER_LINES["ta"]
    assert saved["code_note"] == "porutham: no partner chart in APP DATA; no poruthams given"


def test_porutham_without_partner_not_counted(env):
    """It asks for the partner's chart and gives no reading, so the app must not count it as a question."""
    from app.companion.packs import astrology

    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["chart_guard"] = True
    comp["language"] = "ta"
    r = reply(env.jothidar["id"], "en porutham eppadi?", reply_format=ReplyFormat())
    assert r.bubbles == [astrology.NO_PARTNER_LINES["ta"]]
    assert r.tag == "need_details"


def test_porutham_word_in_other_sense_not_caught(env):
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["chart_guard"] = True
    env.state["replies"] = ["[mood: warm] [used: none] ஆமாம், நல்ல நேரம்."]
    r = reply(env.jothidar["id"], "இந்த நேரம் பொருத்தமான நேரமா?")
    assert len(env.state["llm"]) == 1
    assert r.text == "ஆமாம், நல்ல நேரம்.\n" + DEFAULT_REMEDY   # a real reading gets a remedy (7 Dec)


def test_non_chart_guard_character_unchanged(env):
    env.state["replies"] = ["[mood: warm] [used: none] Solren."]
    r = reply(env.jothidar["id"], "en porutham eppadi?")
    assert len(env.state["llm"]) == 1
    assert r.text == "Solren."


def test_knowledge_passes_skip_judge_only_when_both_flags_on(env, monkeypatch):
    seen = []

    async def spy_search(tenant_id, collection_id, message, history=None, *, companion_id=None,
                         rewrite=None, full_main=False, skip_judge=False):
        seen.append(skip_judge)
        return KbResult(topic="t", passages=())

    monkeypatch.setattr(engine.kb_search, "search", spy_search)
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["topic_rules"] = False
    comp["kb_judge_off"] = True
    reply(env.jothidar["id"], "Velai eppo?")
    comp["topic_rules"] = True
    reply(env.jothidar["id"], "Velai eppo?")
    assert seen == [False, True]


# --- review fixes, 7 Dec 2026 ---------------------------------------------------------------------------------

def _married_person(env):
    env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213",
               chat_facts={"marital_status": {"value": "married", "quote": "Marriage aagi 11 years aachu",
                                              "at": "2026-12-03T10:00:00+00:00", "how": "stated"}})


def test_married_job_when_keeps_its_window(env):
    """Only a marriage-only when question loses its window: "married 5 years, job eppo?" keeps the job window."""
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["chart_guard"] = True
    _married_person(env)
    env.state["replies"] = ["[mood: calm] [used: none] [window: ராகு தசை - ராகு புத்தி, 2027: வாய்ப்பு அதிகம்]\n"
                            "வேலை மாற்றம் வரும்."]
    r = reply(env.jothidar["id"], "Enaku kalyanam aagi 5 varusham, job maarum epo?")
    assert "வாய்ப்பு அதிகம்" in r.text


def test_distress_skips_the_care_shortcut(env, monkeypatch):
    """A distress message always reaches the model and keeps 14416, even when it is also a second-marriage question."""
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["chart_guard"] = True
    comp["language"] = "ta"
    _married_person(env)
    _mock_rewrite(monkeypatch, [
        {"fact": "earlier_marriage_ended", "value": "yes", "quote": "Second marriage pannanum", "how": "assumed"},
    ])
    env.state["replies"] = ["[mood: calm] [used: talk] நான் இங்கதான் இருக்கேன்."]
    r = reply(env.jothidar["id"], "Second marriage pannanum, saaga poren")
    assert len(env.state["llm"]) >= 1
    assert "14416" in r.text


def test_distress_skips_the_porutham_shortcut(env):
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp["chart_guard"] = True
    env.state["replies"] = ["[mood: calm] [used: talk] I'm here with you."]
    r = reply(env.jothidar["id"], "porutham illa, I want to die")
    assert len(env.state["llm"]) >= 1 and "14416" in r.text


def test_record_is_for_chart_guard_characters_only(env):
    """Phase 2 leaves other characters unchanged: no CHAT RECORD above their message, even with a code note."""
    person = env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213")
    env.db.add("companion_messages", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=person["id"],
               conversation_id="c-old", role="assistant", content="Our team can help.", mood="calm",
               code_note="handoff line: no book passage answered this and own reasoning is off",
               created_at="2026-12-01T00:00:00+00:00")
    env.state["replies"] = ["[mood: calm] [used: talk] Sure."]
    reply(env.jothidar["id"], "what else?")
    last_user = env.state["llm"][-1]["messages"][-1]["content"]
    assert "[CHAT RECORD" not in last_user


def test_porutham_suitable_job_not_caught():
    from app.companion.packs import astrology
    assert not astrology.is_porutham("இந்த வேலை எனக்கு பொருத்தமா?")
    assert not astrology.is_porutham("இந்த வேலை பொருத்தம் இருக்கா")
    assert astrology.is_porutham("ஜாதக பொருத்தம் பாருங்க")
    assert astrology.is_porutham("கல்யாணத்துக்கு பொருத்தம் இருக்கா")


def test_record_shows_for_chart_guard_character(env):
    """The pair of the test above: the same history on a chart_guard character does carry the record."""
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["chart_guard"] = True
    person = env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213")
    env.db.add("companion_messages", tenant_id="t1", companion_id=env.jothidar["id"], end_user_id=person["id"],
               conversation_id="c-old", role="assistant", content="Our team can help.", mood="calm",
               code_note="handoff line: no book passage answered this and own reasoning is off",
               created_at="2026-12-01T00:00:00+00:00")
    env.state["replies"] = ["[mood: calm] [used: talk] Sure."]
    reply(env.jothidar["id"], "what else?")
    assert "[CHAT RECORD" in env.state["llm"][-1]["messages"][-1]["content"]


# --- AstroTamil 8 Dec: astrologer card flag, topic tag, no-sign line worded differently each time ----------------

def _chart_guard_on(env):
    next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])["chart_guard"] = True


def test_reply_has_card_and_topic_fields(env):
    _chart_guard_on(env)
    env.state["replies"] = ["[mood: calm] [used: none] [tag: counted]\nRendu jathagamum paakkanum.\n[chips: none]",
                            "[mood: calm] [used: none] [tag: counted]\nOru pooja nallathu.\n[chips: none]"]
    r = reply(env.jothidar["id"], "இந்த வரன் பொருத்தமா?", reply_format=FMT)
    assert (r.topic, r.show_astrologer_card) == ("marriage_matching", False)
    r = reply(env.jothidar["id"], "pooja pannanum, astrologer kitta pesanum", reply_format=FMT)
    assert r.show_astrologer_card is True


def test_card_and_topic_are_none_without_chart_guard_or_format(env):
    env.state["replies"] = ["[mood: calm] [used: none] [tag: counted]\nSari.\n[chips: none]", "[mood: calm] Sari."]
    r = reply(env.jothidar["id"], "இந்த வரன் பொருத்தமா?", reply_format=FMT)
    assert (r.topic, r.show_astrologer_card) == (None, None)
    _chart_guard_on(env)
    r = reply(env.jothidar["id"], "இந்த வரன் பொருத்தமா?")
    assert (r.topic, r.show_astrologer_card) == (None, None)


def test_no_sign_line_is_worded_differently_on_the_next_reply(env):
    _chart_guard_on(env)
    line = "இப்போ தெளிவான அறிகுறி இல்ல; next: சனி தசை - புதன் புத்தி, டிசம்பர் 2029 - ஆகஸ்ட் 2032"
    env.state["replies"] = [f"[mood: calm] [used: none]\n{line}\nசனி 6-ம் இடத்துல இருக்கார்."] * 2
    first = reply(env.jothidar["id"], "என் குணம் எப்படி இருக்கும்?").text
    second = reply(env.jothidar["id"], "என் வேலை எப்படி இருக்கும்?").text
    assert "next:" not in first and "next:" not in second
    assert first.split(";")[0] != second.split(";")[0]


def test_running_dasa_named_alone_gets_its_bhukti_in_the_reply(env):
    import json
    from tests.test_chart_check import CHART   # ராகு தசை - ராகு புத்தி running
    _chart_guard_on(env)
    env.state["replies"] = ["[mood: calm] [used: none] இப்போ ராகு தசை நடக்குது. பொறுமையா இருங்க."]
    r = reply(env.jothidar["id"], "En nilamai eppadi?", app_data=json.dumps(CHART))
    assert "ராகு தசை - ராகு புத்தி நடக்குது" in r.text


# 24 Dec privacy: the sticky note (chat_facts) is long-term memory. It is read and written only when this person's
# memory may run: a legacy character at memory level 2, a Release B character with memory on and consent, and
# never while the emergency memory switch is on. Off means nothing new is written and nothing stored is shown;
# nothing stored is deleted.
_MARRIED = {"marital_status": {"value": "married", "quote": "Marriage aagi 11 years aachu",
                               "at": "2026-12-03T10:00:00+00:00", "how": "stated"}}


def _sticky_world(env, monkeypatch, *, level):
    import json
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp.update(chart_guard=True, memory_level=level)
    env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213", chat_facts=dict(_MARRIED))
    _mock_rewrite(monkeypatch, [{"fact": "children", "value": "has_children",
                                 "quote": "En paiyan school poraan", "how": "stated"}])
    saved = []

    async def spy_set(tenant_id, end_user_id, facts):
        saved.append(facts)

    monkeypatch.setattr(store, "set_chat_facts", spy_set)
    env.state["replies"] = ["[mood: warm] [used: none] Paarkalaam."]
    reply(env.jothidar["id"], "En paiyan school poraan, padippu epdi?")
    prompt = json.dumps(env.state["llm"][-1]["messages"], ensure_ascii=False)
    return saved, prompt


def test_sticky_note_is_written_and_shown_when_memory_is_on(env, monkeypatch):
    saved, prompt = _sticky_world(env, monkeypatch, level=2)
    assert saved and saved[-1]["children"]["value"] == "has_children"
    assert "Marriage aagi 11 years aachu" in prompt


def test_sticky_note_is_not_written_or_shown_when_memory_is_off(env, monkeypatch):
    saved, prompt = _sticky_world(env, monkeypatch, level=1)
    assert saved == []
    assert "Marriage aagi 11 years aachu" not in prompt
    stored = env.db.rows("companion_end_users")[0]["chat_facts"]
    assert stored == _MARRIED   # kept as it was: memory off is not a delete


def test_sticky_note_stops_under_the_emergency_memory_switch(env, monkeypatch):
    from app.companion.lifecycle import runtime_router
    monkeypatch.setenv(runtime_router.EMERGENCY_OFF_ENV, "1")
    saved, prompt = _sticky_world(env, monkeypatch, level=2)
    assert saved == [] and "Marriage aagi 11 years aachu" not in prompt


def test_memory_off_still_uses_this_messages_own_facts_for_safety(env, monkeypatch):
    # Memory off forgets past chats, not the message in front of it: "married, kalyanam eppo?" still gets no
    # marriage-timing window this turn, and nothing is saved.
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp.update(chart_guard=True, memory_level=1)
    _mock_rewrite(monkeypatch, [{"fact": "marital_status", "value": "married",
                                 "quote": "Marriage aagi 5 years aachu", "how": "stated"}])
    saved = []

    async def spy_set(*a, **kw):
        saved.append(a)

    monkeypatch.setattr(store, "set_chat_facts", spy_set)
    env.state["replies"] = [
        "[mood: calm] [used: none] [window: ராகு தசை - ராகு புத்தி, 2027: வாய்ப்பு அதிகம்]\n"
        "திருமண வாழ்க்கையில அமைதியா பேசுங்க."
    ]
    r = reply(env.jothidar["id"], "Marriage aagi 5 years aachu, kalyanam eppo?")
    assert "வாய்ப்பு அதிகம்" not in r.text and saved == []


# 24 Dec, Prem: "keep safety facts". With memory switched off by the business or by Anril, a past chat's facts
# still guard the reply in code (a married person gets no marriage-timing window), but the AI is not shown them
# and nothing is written. (Consent was deleted the same day, so no refusal can drop them.)
_WINDOW = ("[mood: calm] [used: none] [window: ராகு தசை - ராகு புத்தி, 2027: வாய்ப்பு அதிகம்]\n"
           "திருமண வாழ்க்கையில அமைதியா பேசுங்க.")


def _married_world(env, monkeypatch, *, level):
    import json
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp.update(chart_guard=True, memory_level=level)
    env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213", chat_facts=dict(_MARRIED))
    saved = []

    async def spy_set(*a, **kw):
        saved.append(a)

    monkeypatch.setattr(store, "set_chat_facts", spy_set)
    env.state["replies"] = [_WINDOW]
    r = reply(env.jothidar["id"], "Kalyanam eppo?")
    return r, saved, json.dumps(env.state["llm"][-1]["messages"], ensure_ascii=False)


def test_memory_off_keeps_a_past_married_fact_as_a_safety_fact(env, monkeypatch):
    r, saved, prompt = _married_world(env, monkeypatch, level=1)
    assert "வாய்ப்பு அதிகம்" not in r.text                 # the past "married" still blocks the timing window
    assert "Marriage aagi 11 years aachu" not in prompt      # but the AI is not shown the note
    assert saved == []                                        # and nothing is written


def test_memory_off_under_the_emergency_switch_keeps_safety_facts_too(env, monkeypatch):
    from app.companion.lifecycle import runtime_router
    monkeypatch.setenv(runtime_router.EMERGENCY_OFF_ENV, "1")
    r, saved, prompt = _married_world(env, monkeypatch, level=2)
    assert "வாய்ப்பு அதிகம்" not in r.text and "Marriage aagi 11 years aachu" not in prompt and saved == []


# 24 Dec, Prem: the customer card (married, children, work, city) for any business, behind a per-character
# switch (companions.fact_card), off by default. Chart-guard characters keep the card on without it.
def _card_world(env, monkeypatch, **settings):
    import json
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp.update(chart_guard=False, memory_level=2, **settings)
    env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213", chat_facts=dict(_MARRIED))
    _mock_rewrite(monkeypatch, [{"fact": "children", "value": "has_children",
                                 "quote": "En paiyan school poraan", "how": "stated"}])
    saved = []

    async def spy_set(tenant_id, end_user_id, facts):
        saved.append(facts)

    monkeypatch.setattr(store, "set_chat_facts", spy_set)
    env.state["replies"] = ["[mood: warm] [used: none] Paarkalaam."]
    reply(env.jothidar["id"], "En paiyan school poraan, padippu epdi?")
    return saved, json.dumps(env.state["llm"][-1]["messages"], ensure_ascii=False)


def test_the_card_switch_gives_any_character_the_card(env, monkeypatch):
    saved, prompt = _card_world(env, monkeypatch, fact_card=True)
    assert saved and saved[-1]["children"]["value"] == "has_children"
    assert "Marriage aagi 11 years aachu" in prompt
    assert "CHARTS:" not in prompt and "SAFETY:" not in prompt   # only the card, none of the astrology lines


def test_without_the_switch_other_characters_get_no_card(env, monkeypatch):
    saved, prompt = _card_world(env, monkeypatch)   # older rows have no fact_card: off
    assert saved == [] and "Marriage aagi 11 years aachu" not in prompt


def test_the_card_switch_starts_the_rewrite_even_with_no_files(monkeypatch):
    from app.companion.kb import rewrite as kb_rewrite

    async def fake(*a, **k):
        return None

    monkeypatch.setattr(kb_rewrite, "rewrite", fake)
    real_start = _REAL_SHARED_REWRITE   # conftest stubs it out for every test; this one checks the real one

    async def go(comp):
        fut = real_start("t1", comp, object(), "En paiyan school poraan", [], False)
        if fut is not None:
            await fut
        return fut

    assert asyncio.run(go({"id": "c1", "fact_card": True})) is not None
    assert asyncio.run(go({"id": "c1", "chart_guard": True})) is not None
    assert asyncio.run(go({"id": "c1"})) is None   # no files, no memory search, no card: no call


def test_the_card_switch_is_a_saved_setting_off_by_default():
    from app.companion.models import CompanionSettings, CompanionUpdate
    assert CompanionSettings(name="Guru").fact_card is False
    assert CompanionUpdate(fact_card=True).changes() == {"fact_card": True}
    assert CompanionUpdate(name="Guru").changes() == {"name": "Guru"}   # untouched: not sent, not changed


def test_a_card_only_character_is_told_about_the_clash_bubble(env, monkeypatch):
    # review 24 Dec: code puts the "you said before" bubble first for any card character, so the AI must know
    import json
    comp = next(c for c in env.db.rows("companions") if c["id"] == env.jothidar["id"])
    comp.update(chart_guard=False, memory_level=2, fact_card=True)
    env.db.add("companion_end_users", tenant_id="t1", external_user_id="48213", chat_facts=dict(_MARRIED))
    _mock_rewrite(monkeypatch, [{"fact": "marital_status", "value": "unmarried",
                                 "quote": "Enaku innum kalyanam aagala", "how": "stated"}])
    env.state["replies"] = ["[mood: calm] [used: none] Sari."]
    reply(env.jothidar["id"], "Enaku innum kalyanam aagala")
    assert "CLASH:" in json.dumps(env.state["llm"][-1]["messages"], ensure_ascii=False)


def test_a_new_character_row_leaves_the_card_column_out_while_it_is_off():
    # review 24 Dec: the column comes with a migration; a create must not depend on it until someone switches it on
    from app.companion.models import CompanionSettings
    assert "fact_card" not in store.new_companion_row("t1", CompanionSettings(name="Guru"))
    assert store.new_companion_row("t1", CompanionSettings(name="Guru", fact_card=True))["fact_card"] is True
