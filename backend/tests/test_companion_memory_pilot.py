import asyncio
from unittest.mock import AsyncMock

from app.companion import engine, memory_card
from app.companion.kb.rewrite import Rewrite
from evals.companion_memory import run


def test_pilot_stories_match_and_need_old_history():
    stories = run.load_pilot_stories()
    assert {story["language"] for story in stories} == {"en", "ta", "ta-en"}
    reference = stories[0]
    for story in stories:
        assert [p["kind"] for p in story["probes"]] == ["changed", "recall", "false", "changed"]
        assert [p["expect"] for p in story["probes"]] == [p["expect"] for p in reference["probes"]]
        assert len(story["evidence_messages"]) == 2
        for probe in story["probes"]:
            earlier = [message[2] for day in story["days"] for message in day["messages"]
                       if f'{day["date"]}T{message[0]}' < probe["at"]]
            assert all(evidence in earlier[:-10] for evidence in story["evidence_messages"])


def test_pilot_memory_layers(monkeypatch):
    facts = AsyncMock(return_value=[{"text": "a fact"}])
    search = AsyncMock(return_value="full memory")
    rewrite = AsyncMock(return_value=Rewrite(True, "translated", "", None, [], needs_memory=False))
    monkeypatch.setattr(memory_card, "visible_facts", facts)
    monkeypatch.setattr(memory_card, "render", lambda *args, **kwargs: "card only")
    monkeypatch.setattr(engine, "_memory", search)
    monkeypatch.setattr(engine, "_shared_rewrite", lambda *args: asyncio.create_task(rewrite()))

    async def compare():
        companion, person = {"id": "companion"}, {"id": "person"}
        history = [{"role": "user", "content": "recent turn"}]
        diagnostics = {}
        contexts = [await run.pilot_context(setup, companion, person, "question", history, diagnostics)
                    for setup in run.PILOT_SETUPS]
        return contexts, diagnostics

    contexts, diagnostics = asyncio.run(compare())
    assert contexts == ["", "card only", "full memory", "full memory"]
    assert diagnostics == {"extra_search_queries": ["translated"], "rewrite_status": "ready"}
    facts.assert_awaited_once()
    assert search.await_args_list[0].args[-1] is None
    assert search.await_args_list[1].args[-1].result().needs_memory is True
    assert search.await_count == 2


def test_pilot_report_reuses_one_replay_for_all_48_comparisons(monkeypatch, tmp_path):
    import json

    from app.services import ai_reply

    stories = run.load_pilot_stories()
    reports = {s["id"]: {"outcomes": {}, "calls": [], "seconds": 0} for s in stories}
    replay = AsyncMock(side_effect=lambda story: reports[story["id"]])
    monkeypatch.setattr(run, "replay", replay)
    monkeypatch.setattr(run, "CACHE", tmp_path)
    monkeypatch.setattr(run.history, "commit", lambda: "test-revision")
    monkeypatch.setattr(ai_reply, "_resolve_reply_model", lambda tenant_id: "test-model")

    answer = AsyncMock(side_effect=lambda *args, **kwargs: {"pass": True, "judged": True})
    monkeypatch.setattr(run, "answer_probe", answer)

    asyncio.run(run.run_pilot(stories))

    assert replay.await_count == len(stories)
    assert not list(tmp_path.glob("*.pkl"))
    assert answer.await_count == 48
    assert {call.kwargs["reply_model"] for call in answer.await_args_list} == {"test-model"}
    assert all(call.args[1] is reports[call.args[0]["id"]] for call in answer.await_args_list)
    output = json.loads((tmp_path / "pilot-comparison.json").read_text())
    assert list(output["setups"]) == list(run.PILOT_SETUPS)
    assert [len(rows) for rows in output["setups"].values()] == [12] * 4
    assert all(sum(row["language"] != row["question_language"] for row in rows) == 3
               for rows in output["setups"].values())


def test_embedding_usage_is_counted_locally():
    calls = []
    token = run.sim.CALLS.set(calls)
    try:
        run.sim.sim_record_embedding_tokens("test-tenant", "memory", "gemini", "test-model", 12)
    finally:
        run.sim.CALLS.reset(token)
    summary = run.sim.per_label(calls)["embedding:gemini"]
    assert summary["calls"] == 1
    assert summary["avg_in"] == 12
    assert summary["near_cap"] == 0
