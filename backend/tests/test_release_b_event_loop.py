"""A Release B reply's provider call must not freeze the server: other work keeps running meanwhile."""
import asyncio
import threading
import time

from app.companion import release_b_runtime as rbr


def test_reply_dispatch_runs_off_the_event_loop(monkeypatch):
    loop_thread = {}

    class SlowRuntime:
        def dispatch_reply(self, **kw):
            loop_thread["dispatch"] = threading.get_ident()
            time.sleep(0.3)                       # a slow provider on a blocking HTTP client
            raise RuntimeError("stop here")

        def retrieve_context(self, **kw):
            loop_thread["retrieve"] = threading.get_ident()
            time.sleep(0.3)
            return ""

    session = object.__new__(rbr.ReleaseBTurnSession) if hasattr(rbr, "ReleaseBTurnSession") else None
    assert session is not None, "turn session class name changed"
    session.runtime, session.tenant_id, session.agent_id = SlowRuntime(), "t", "a"
    session.conversation_id, session._turn_id, session._call_counter = "c", "turn", 0
    session.companion, session.end_user_id, session.message = {"id": "a"}, "u", "hi"
    session.effective = session.decision = session.observation_at = None

    async def main():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1
        t = asyncio.create_task(ticker())
        try:
            await session.chat([{"role": "user", "content": "hi"}])
        except RuntimeError:
            pass
        await session.context_for("t", "a", "u", "hi")
        t.cancel()
        return ticks, threading.get_ident()

    ticks, main_thread = asyncio.run(main())
    assert ticks >= 15                             # the loop kept running during both 0.3 s calls
    assert loop_thread["dispatch"] != main_thread and loop_thread["retrieve"] != main_thread
