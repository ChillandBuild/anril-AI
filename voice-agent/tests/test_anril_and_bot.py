import json
from types import SimpleNamespace

import httpx
import pytest

from anril import AnrilClient, AnrilError, CallOver
from conftest import ROW, Clock
from meter import Meter


def client(handler):
    return AnrilClient("http://api.test/", "S" * 40, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_sends_secret_header_and_json_to_right_address():
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), auth=req.headers["authorization"], body=json.loads(req.content))
        return httpx.Response(200, json={"ok": True})

    assert await client(handler).post("note", ROW, {"text": "hi"}) == {"ok": True}
    assert seen == {"url": f"http://api.test/api/v1/voice-ai/note/{ROW}", "auth": "Bearer " + "S" * 40,
                    "body": {"text": "hi"}}


async def test_404_is_call_over_and_500_is_error():
    with pytest.raises(CallOver):
        await client(lambda r: httpx.Response(404)).post("ask", ROW)
    with pytest.raises(AnrilError):
        await client(lambda r: httpx.Response(500)).post("ask", ROW)


async def test_timeout_is_error_without_leaking_url_or_key():
    def handler(req):
        raise httpx.ConnectTimeout("slow", request=req)

    with pytest.raises(AnrilError) as e:
        await client(handler).post("ask", ROW)
    assert "S" * 10 not in str(e.value)


async def test_meter_observer_maps_frames():
    from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, TranscriptionFrame,
                                       TTSTextFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
    from bot import MeterObserver
    from pipecat.frames.frames import TextType
    c = Clock(); m = Meter(clock=c); obs = MeterObserver(m)

    async def push(f, first=True):
        await obs.on_push_frame(SimpleNamespace(frame=f, first_push=first))

    await push(VADUserStartedSpeakingFrame()); await push(VADUserStoppedSpeakingFrame())
    c.t += 0.8
    await push(BotStartedSpeakingFrame()); await push(BotStartedSpeakingFrame(), first=False)
    await push(TranscriptionFrame(text="hello", user_id="", timestamp="t"))
    await push(TTSTextFrame("Vanakkam", text_type=TextType.SENTENCE))
    await push(VADUserStartedSpeakingFrame())          # over the AI's voice
    await push(BotStoppedSpeakingFrame())
    assert m.report("full", "g")["reply_ms_avg"] == 800 and m.interruptions == 1
    assert m.transcript == [{"role": "person", "text": "hello"}, {"role": "ai", "text": "Vanakkam"}]


async def test_tool_schemas_build_and_handler_runs_a_tool():
    from bot import build_tools
    from conftest import FakeAnril, FakeControl
    from tools import CallTools
    t = CallTools(FakeAnril(note={"ok": True}), FakeControl(), {"row": ROW}, Meter())
    schemas = build_tools(t).standard_tools
    assert [s.name for s in schemas] == ["ask_business", "hand_to_person", "note_for_team", "stop_calling",
                                         "set_result", "end_call"]
    got = []

    async def result_callback(r):
        got.append(r)

    note = next(s for s in schemas if s.name == "note_for_team")
    await note.handler(SimpleNamespace(arguments={"note": "2 reports", "junk": 1}, result_callback=result_callback))
    assert got == [{"ok": True}]
