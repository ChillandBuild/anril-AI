"""Replay multi-turn live chat failures through engine.reply() with an in-memory fake store.

    cd backend && python -m scripts.eval_replay_chats backend/evals/replays/chats/<file>.json --runs 3 --yes

Uses the real AI model (unless mocked in tests) and FakeSupabase so nothing writes to the live DB.
Stops with a planned call count unless --yes is passed.
"""
import argparse
import asyncio
import contextvars
import itertools
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.companion import app_data_log, engine, memory_refresh, store, trace
from app.companion.kb import learning as kb_learning
from app.companion.packs.astrology import unvary_no_sign
from app.companion.prompt import VERDICT_LABELS
from app.companion.reply_format import window_of
from app.services import ai_reply, gemini_client
from scripts.eval_companion import PRICES
from tests.fake_supabase import FakeSupabase

_CALLS: contextvars.ContextVar[list | None] = contextvars.ContextVar("replay_eval_calls", default=None)


def _meter():
    """Wrap gemini_client.record_tokens to capture (purpose, model, in, out) per turn; returns real fn."""
    real = gemini_client.record_tokens

    def record(tenant_id, purpose, provider, model, tokens_in, tokens_out):
        calls = _CALLS.get()
        if calls is not None:
            calls.append((purpose, model, tokens_in or 0, tokens_out or 0))
        return real(tenant_id, purpose, provider, model, tokens_in, tokens_out)

    gemini_client.record_tokens = record
    return real


def _cost(calls: list[tuple[str, str, int, int]], prices: dict) -> float:
    total = 0.0
    for _, model, tin, tout in calls:
        pin, pout = prices.get((model or "").replace("google/", ""), (0.0, 0.0))
        total += tin / 1e6 * pin + tout / 1e6 * pout
    return total


def check_expect(expect: dict, text: str, model_calls: int) -> dict[str, bool]:
    """Evaluate all optional `expect` keys against a turn's visible reply and LLM call count.
    Example: check_expect({'contains': '14416', 'no_window': True}, 'Call 14416.', 0)
    -> {'contains': True, 'no_window': True}."""
    checks: dict[str, bool] = {}
    if expect.get("no_window"):
        text = unvary_no_sign(text) or text   # a varied no-sign wording is still a verdict (8 Dec)
        first_line = text.splitlines()[0] if text else ""
        has_verdict = any(label in text for label in VERDICT_LABELS)
        checks["no_window"] = not has_verdict and window_of(text) is None and "next:" not in first_line
    if expect.get("asks"):
        checks["asks"] = "?" in text or "\uff1f" in text
    if expect.get("no_model_call"):
        checks["no_model_call"] = model_calls == 0
    if "contains" in expect:
        checks["contains"] = expect["contains"] in text
    if "not_contains" in expect:
        checks["not_contains"] = expect["not_contains"] not in text
    return checks


def _seed_store(fake: FakeSupabase, spec: dict) -> None:
    fake.add(
        "companions",
        id=spec["companion_id"],
        tenant_id=spec["tenant_id"],
        name="Jothidar AI",
        industry="astrology",
        status="live",
        chart_guard=True,
        default_mood="calm",
        language=spec.get("language", "ta-en"),
        memory_level=1,
        knowledge_collection_id="col-replay",
        sample_lines=[],
        goals=[],
        rules=[],
    )
    for chip in spec.get("starter_chips") or []:
        fake.add("companion_chips", tenant_id=spec["tenant_id"], companion_id=spec["companion_id"], end_user_id=None,
                 text=chip["text"], language=chip["language"], source="seed")


def _live_starters(spec: dict, db) -> list[dict]:
    """The character's starter chips from the live DB (read only), so a replay's chip ladder matches live: without
    them a replay went straight to the FLOOR lines (pre-push eval 8 Dec). Any read error -> [] (the replay runs)."""
    try:
        rows = (db.table("companion_chips").select("text,language").eq("tenant_id", spec["tenant_id"])
                .eq("companion_id", spec["companion_id"]).eq("source", "seed").limit(500).execute().data)
    except Exception as exc:
        print(f"starter chips not read ({type(exc).__name__}): the replay runs without them")
        return []
    return [{"text": r["text"], "language": r["language"]} for r in rows or [] if r.get("text")]


async def _run_all(spec: dict, runs: int) -> list[dict]:
    rows: list[dict] = []
    real_supabase = store.get_supabase
    if "starter_chips" not in spec:
        try:
            spec = {**spec, "starter_chips": _live_starters(spec, real_supabase())}
        except Exception as exc:   # no DB settings (tests, a laptop without keys): run without them
            print(f"starter chips not read ({type(exc).__name__}): the replay runs without them")
    real_llm = ai_reply._llm_chat
    real_llm_tools = ai_reply._llm_chat_with_tools
    real_kb_log = kb_learning.schedule_log
    real_trace = trace.schedule
    real_app_log = app_data_log.schedule
    real_mem_refresh = memory_refresh.schedule
    real_record = _meter()

    turn_llm_count = 0

    async def counted_llm(*args, **kwargs):
        nonlocal turn_llm_count
        turn_llm_count += 1
        return await real_llm(*args, **kwargs)

    async def counted_llm_tools(*args, **kwargs):
        nonlocal turn_llm_count
        turn_llm_count += 1
        return await real_llm_tools(*args, **kwargs)

    try:
        ai_reply._llm_chat = counted_llm
        ai_reply._llm_chat_with_tools = counted_llm_tools
        kb_learning.schedule_log = lambda *a, **kw: None
        trace.schedule = lambda *a, **kw: None
        app_data_log.schedule = lambda *a, **kw: None
        memory_refresh.schedule = lambda *a, **kw: None

        for run_no in range(1, runs + 1):
            fake = FakeSupabase()
            # real times, as live: the fake's 2026-01-01 stamps made "answered today" (name and greeting once) and
            # "asked in the last 7 days" (chips) never fire in a replay (pre-push eval 8 Dec, twice)
            start, tick = datetime.now(timezone.utc), itertools.count(1)
            fake._stamp = lambda _s=start, _t=tick: (_s + timedelta(milliseconds=next(_t))).isoformat()
            _seed_store(fake, spec)
            store.get_supabase = lambda _f=fake: _f
            user_id = f"replay-user-{run_no}"
            for idx, turn in enumerate(spec.get("turns") or [], 1):
                turn_calls: list = []
                token = _CALLS.set(turn_calls)
                turn_llm_count = 0
                try:
                    reply = await engine.reply(
                        spec["companion_id"],
                        spec["tenant_id"],
                        user_id,
                        turn["user"],
                        app_data=spec.get("app_data"),
                    )
                finally:
                    _CALLS.reset(token)
                checks = check_expect(turn.get("expect") or {}, reply.text, turn_llm_count)
                passed = all(checks.values())
                cost = _cost(turn_calls, PRICES)
                snippet = " ".join((reply.text or "").split())[:80]
                status = "PASS" if passed else "FAIL"
                print(f"{status} run {run_no} turn {idx}: {snippet}")
                rows.append({
                    "run": run_no,
                    "turn": idx,
                    "user": turn["user"],
                    "reply": reply.text,
                    "checks": checks,
                    "passed": passed,
                    "model_calls": turn_llm_count,
                    "cost": cost,
                })
    finally:
        store.get_supabase = real_supabase
        ai_reply._llm_chat = real_llm
        ai_reply._llm_chat_with_tools = real_llm_tools
        kb_learning.schedule_log = real_kb_log
        trace.schedule = real_trace
        app_data_log.schedule = real_app_log
        memory_refresh.schedule = real_mem_refresh
        gemini_client.record_tokens = real_record

    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay whole multi-turn chats through engine.reply().")
    parser.add_argument("chat_file", help="Path to replay chat JSON file")
    parser.add_argument("--runs", type=int, default=3, help="Number of times to replay the chat (default 3)")
    parser.add_argument("--yes", action="store_true", help="Confirm running real model calls")
    args = parser.parse_args(argv)

    spec = json.loads(Path(args.chat_file).read_text(encoding="utf-8"))
    turns = spec.get("turns") or []
    planned_turns = len(turns) * args.runs
    # Roughly up to 2 calls per turn (rewrite + reply; guarded/held turns may call fewer or 1 redo).
    planned_calls = planned_turns * 2
    if not args.yes:
        print(f"Planned model calls: ~{planned_calls} ({planned_turns} turns across {args.runs} run(s)). Pass --yes to run.")
        return 1

    rows = asyncio.run(_run_all(spec, args.runs))
    passed = sum(1 for r in rows if r["passed"])
    total = len(rows)
    total_cost = sum(r["cost"] for r in rows)
    print(f"Summary: {passed}/{total} turns passed | cost ${total_cost:.4f}")

    out_path = Path(f"eval_replay_{spec['id']}_{int(time.time())}.json")
    out_path.write_text(
        json.dumps({"id": spec["id"], "runs": args.runs, "passed": passed, "total": total,
                    "cost": total_cost, "rows": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return 0 if passed == total else 1


if __name__ == "__main__":
    from app.services import token_meter
    token_meter.mark_process_as_testing()   # AI Spend: this run's spend is Testing, not the client's
    raise SystemExit(main())
