"""The call-length timer: warn the AI to wrap up 20 s before the limit, hang up at the limit."""
from __future__ import annotations

import asyncio

WRAP_UP_LEAD_SECONDS = 20
WRAP_UP_NOTE = ("Time is almost up. Finish politely now: one short goodbye line, then call end_call. "
                "Do not start a new topic.")


def plan(max_seconds: int) -> tuple[float, float]:
    """(seconds until the wrap-up note, seconds until hang-up). Example: 300 -> (280, 300). A very short limit
    (15 s) wraps up at half time: (7.5, 15)."""
    limit = max(1, int(max_seconds))
    return (limit - WRAP_UP_LEAD_SECONDS if limit > 2 * WRAP_UP_LEAD_SECONDS else limit / 2), float(limit)


async def run(max_seconds: int, wrap_up, hang_up, sleep=asyncio.sleep) -> None:
    """Wait, call wrap_up() once, wait again, call hang_up(). Cancel the task to stop it (person hung up first)."""
    wrap_at, end_at = plan(max_seconds)
    await sleep(wrap_at)
    await wrap_up()
    await sleep(end_at - wrap_at)
    await hang_up()
