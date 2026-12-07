"""The live conversation for one call: Gemini Live (speech to speech) wired to the Piopiy phone line.

Pipeline:  caller audio -> [VAD + context] -> events (transfer news) -> Gemini Live -> caller's ears
The meter watches the frames go by (who spoke when, tokens, text); tools.py handles what the AI asks to do."""
from __future__ import annotations

import asyncio
import logging

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InterruptionFrame, LLMMessagesAppendFrame, LLMRunFrame,
    MetricsFrame, TranscriptionFrame, TTSTextFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import LLMUsageMetricsData
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService
from pipecat.workers.runner import WorkerRunner
from pipecat_piopiy import PiopiyEventsProcessor

import timer
from config import scrub

logger = logging.getLogger("voice-agent.bot")
GREETING = "The call was just answered. Greet the person now, as your instructions say."


class MeterObserver(BaseObserver):
    """Turns pipeline frames into meter events. Example: BotStartedSpeakingFrame -> meter.ai_started()."""

    def __init__(self, meter):
        super().__init__()
        self.meter = meter

    async def on_push_frame(self, data: FramePushed):
        if not data.first_push:
            return
        f, m = data.frame, self.meter
        if isinstance(f, VADUserStartedSpeakingFrame):
            m.user_started()
        elif isinstance(f, VADUserStoppedSpeakingFrame):
            m.user_stopped()
        elif isinstance(f, BotStartedSpeakingFrame):
            m.ai_started()
        elif isinstance(f, BotStoppedSpeakingFrame):
            m.ai_stopped()
        elif isinstance(f, InterruptionFrame):
            m.interrupted()
        elif isinstance(f, TranscriptionFrame):
            m.add_text("person", f.text)
        elif isinstance(f, TTSTextFrame):
            m.add_text("ai", f.text)
        elif isinstance(f, MetricsFrame):
            for d in f.data:
                if isinstance(d, LLMUsageMetricsData):
                    m.add_usage(d.value.prompt_tokens, d.value.completion_tokens)


def _schema(name, description, props, required, fn) -> FunctionSchema:
    async def handler(params):
        args = {k: v for k, v in dict(params.arguments or {}).items() if k in props}
        try:
            result = await fn(**args)
        except Exception as exc:  # a tool bug must not kill the call
            logger.warning("tool %s failed: %s", name, type(exc).__name__)
            result = {"ok": False, "error": "That did not work. Carry on politely."}
        await params.result_callback(result)

    return FunctionSchema(name=name, description=description, properties=props, required=required, handler=handler)


def build_tools(t) -> ToolsSchema:
    s = {"type": "string"}
    return ToolsSchema(standard_tools=[
        _schema("ask_business", "Look up a fact about the business that is not in your instructions.",
                {"question": s}, ["question"], t.ask_business),
        _schema("hand_to_person", "Connect the person to a human from the team.", {}, [], t.hand_to_person),
        _schema("note_for_team", "Leave a note for the team to act on (order, booking, call-back).",
                {"note": s}, ["note"], t.note_for_team),
        _schema("stop_calling", "The person asked not to be called again. Say goodbye after.", {}, [], t.stop_calling),
        _schema("set_result", "Record whether the person is interested.",
                {"interested": {"type": "boolean"}, "reason": s}, ["interested", "reason"], t.set_result),
        _schema("end_call", "Hang up. Only after saying goodbye.", {}, [], t.end_call),
    ])


async def run_pipeline(transport, call, cfg, session, control, anril, meter, tools) -> None:
    """Talk until the person hangs up, the AI ends the call, the time limit hits, or something breaks."""
    key = session["gemini_api_key"]
    llm = GeminiLiveLLMService(
        api_key=key, inference_on_context_initialization=False, tools=build_tools(tools),
        settings=GeminiLiveLLMService.Settings(model=cfg.model, voice=session["voice"],
                                               system_instruction=session["system_prompt"]))
    context = LLMContext(messages=[{"role": "user", "content": GREETING}])
    agg = LLMContextAggregatorPair(context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()))
    events = PiopiyEventsProcessor(
        call, narration="llm",
        on_status=lambda fr: asyncio.get_running_loop().create_task(tools.on_transfer_status(fr.status)))
    pipeline = Pipeline([transport.input(), agg.user(), events, llm, transport.output(), agg.assistant()])
    worker = PipelineWorker(
        pipeline, observers=[MeterObserver(meter)],
        params=PipelineParams(audio_in_sample_rate=16000, audio_out_sample_rate=24000, enable_usage_metrics=True))
    ticker: list[asyncio.Task] = []

    async def wrap_up():
        await worker.queue_frame(LLMMessagesAppendFrame([{"role": "user", "content": timer.WRAP_UP_NOTE}], run_llm=True))

    async def hang_up():
        await control.hangup(reason="max_seconds")
        await worker.cancel()

    async def over():  # Anril said 404 mid-call: hang up
        await control.hangup(reason="not_served")

    tools._on_over = over

    @transport.event_handler("on_first_participant_joined")
    async def on_joined(_t, participant_id):
        ticker.append(asyncio.create_task(timer.run(session["max_seconds"], wrap_up, hang_up)))
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_participant_disconnected")
    async def on_left(_t, participant_id):
        meter.person_left()
        await worker.cancel()

    @worker.event_handler("on_pipeline_error")
    async def on_error(_w, frame):
        meter.fail(scrub(getattr(frame, "error", "pipeline error"), key, cfg.secret))
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    try:
        await runner.run()
    finally:
        for t in ticker:
            t.cancel()
