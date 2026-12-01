import logging
from types import SimpleNamespace

from anril import AnrilError, CallOver
from config import Config, scrub
from conftest import ROW, FakeAnril, FakeControl

import session as session_mod

CFG = Config("http://x", "SECRETSECRETSECRETSECRETSECRET12", "primary", "models/gemini-3.8-live")
SESSION = {"row": ROW, "gemini_api_key": "AIzaSECRETKEY123", "voice": "Kore", "system_prompt": "p",
           "max_seconds": 300, "handover": "warm", "transfer_caller_id": "1", "transcript": "full", "person_name": "Ravi"}


def call(variables):
    return SimpleNamespace(call_id="c1", variables=variables)


async def ok(*a):
    return None


async def test_usage_posted_once_even_when_pipeline_raises(caplog):
    caplog.set_level(logging.DEBUG)
    anril, control = FakeAnril(session=SESSION, usage={"ok": True}), FakeControl()

    async def boom(sess, ctl, an, meter, tools):
        raise RuntimeError("Gemini rejected key AIzaSECRETKEY123 for SECRETSECRETSECRETSECRETSECRET12")

    await session_mod.handle_call(call({"vc_row": ROW}), CFG, boom, control, anril)
    usage = [b for p, b in anril.posts if p == "usage"]
    assert len(usage) == 1 and usage[0]["failed"] is True and usage[0]["model"] == CFG.model
    assert "AIzaSECRETKEY123" not in str(usage[0]) and "SECRETSECRET" not in str(usage[0])
    assert "AIzaSECRETKEY123" not in caplog.text and "SECRETSECRETSECRET" not in caplog.text
    assert anril.closed


async def test_usage_posted_once_on_normal_end():
    anril = FakeAnril(session=SESSION)
    await session_mod.handle_call(call({"vc_row": ROW}), CFG, ok, FakeControl(), anril)
    assert anril.paths() == ["session", "usage"]
    assert anril.posts[0][1] == {"agent": "primary"}


async def test_no_vc_row_hangs_up_and_posts_nothing():
    anril, control = FakeAnril(), FakeControl()
    await session_mod.handle_call(call({}), CFG, ok, control, anril)
    assert anril.posts == [] and control.calls[0][0] == "hangup"


async def test_session_404_hangs_up_without_meter():
    anril, control = FakeAnril(session=CallOver("session")), FakeControl()
    await session_mod.handle_call(call({"vc_row": ROW}), CFG, ok, control, anril)
    assert anril.paths() == ["session"] and control.calls[0][0] == "hangup"


async def test_session_error_hangs_up():
    anril, control = FakeAnril(session=AnrilError("x")), FakeControl()
    await session_mod.handle_call(call({"vc_row": ROW}), CFG, ok, control, anril)
    assert control.calls[0][0] == "hangup" and "usage" not in anril.paths()


async def test_pending_transfer_settled_before_usage():
    anril, control = FakeAnril(session=SESSION, handover={"ok": True, "to_number": "9", "name": "L"}), FakeControl()

    async def converse(sess, ctl, an, meter, tools):
        await tools.hand_to_person()

    await session_mod.handle_call(call({"vc_row": ROW}), CFG, converse, control, anril)
    assert anril.paths() == ["session", "handover", "handover-done", "usage"]


async def test_transcript_none_keeps_no_text():
    anril = FakeAnril(session={**SESSION, "transcript": "none"})

    async def converse(sess, ctl, an, meter, tools):
        meter.add_text("person", "private")

    await session_mod.handle_call(call({"vc_row": ROW}), CFG, converse, FakeControl(), anril)
    body = anril.posts[-1][1]
    assert body["transcript"] is None and body["summary"] is None


def test_scrub_hides_secrets_and_bearer():
    assert scrub("key AIza1 and Bearer abc.def", "AIza1") == "key *** and Bearer ***"
