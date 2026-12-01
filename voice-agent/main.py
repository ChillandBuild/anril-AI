"""Entry point: python main.py. Registers this process with Piopiy as the worker for PIOPIY_AGENT_ID, then
handles every answered AI call the platform hands over (outbound connections only, no open port)."""
from __future__ import annotations

import logging
import os

from pipecat.transports.livekit.transport import LiveKitParams
from pipecat_piopiy import PiopiyCallControl, PiopiyRunner

import config
from bot import run_pipeline
from session import handle_call

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main() -> None:
    cfg = config.load()
    # Gemini speaks at 24 kHz, the phone side listens at 16 kHz.
    params = LiveKitParams(audio_in_enabled=True, audio_out_enabled=True,
                           audio_in_sample_rate=16000, audio_out_sample_rate=24000)
    runner = PiopiyRunner(max_sessions=int(os.environ.get("PIOPIY_MAX_SESSIONS") or 10), livekit_params=params)

    async def bot(transport, call):
        control = PiopiyCallControl(call)  # reads PIOPIY_TOKEN

        async def converse(session, control, anril, meter, tools):
            await run_pipeline(transport, call, cfg, session, control, anril, meter, tools)

        try:
            await handle_call(call, cfg, converse, control)
        finally:
            await control.close()

    logging.getLogger("voice-agent").info("worker for agent %s starting (role %s, model %s)",
                                         runner.agent_id, cfg.role, cfg.model)
    runner.run(bot)


if __name__ == "__main__":
    main()
