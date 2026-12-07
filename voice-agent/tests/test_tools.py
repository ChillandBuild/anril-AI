from anril import AnrilError, CallOver
from conftest import ROW, FakeAnril, FakeControl, no_sleep
from meter import Meter
from tools import OVER, CallTools

LAKSHMI = {"ok": True, "to_number": "919840011223", "name": "Lakshmi", "handover": "warm", "caller_id": "917948568665"}


def make(session, anril, control=None, sleeps=None):
    async def sleep(s):
        if sleeps is not None:
            sleeps.append(s)
    return CallTools(anril, control or FakeControl(), session, Meter(), sleep=sleep)


async def test_ask_business_returns_facts(session):
    t = make(session, FakeAnril(ask={"facts": "Reports come in Tamil."}))
    assert await t.ask_business("is it in Tamil?") == {"facts": "Reports come in Tamil."}


async def test_ask_404_means_call_over(session):
    t = make(session, FakeAnril(ask=CallOver("ask")))
    assert await t.ask_business("x") == OVER and t.over


async def test_ask_error_tells_model_to_promise_callback(session):
    t = make(session, FakeAnril(ask=AnrilError("boom")))
    assert "call back" in (await t.ask_business("x"))["facts"]


async def test_warm_transfer_then_completed_reports_once(session):
    anril, control = FakeAnril(handover=LAKSHMI), FakeControl()
    t = make(session, anril, control)
    out = await t.hand_to_person()
    assert out["ok"] and "ringing" in out["instruction"]
    kind, kw = control.calls[0]
    assert kind == "warm" and kw["to_number"] == "919840011223" and kw["caller_id"] == "917948568665"
    assert "Ravi" in kw["transfer_summary"]
    assert "handover-done" not in anril.paths()          # not before the result is known
    await t.on_transfer_status("completed")
    await t.on_transfer_status("completed")
    assert anril.posts.count(("handover-done", {"completed": True})) == 1


async def test_warm_transfer_failed_reports_false_and_ai_stays(session):
    anril = FakeAnril(handover=LAKSHMI)
    t = make(session, anril)
    await t.hand_to_person()
    await t.on_transfer_status("failed")
    assert ("handover-done", {"completed": False}) in anril.posts


async def test_blind_transfer_uses_caller_id(session):
    anril, control = FakeAnril(handover={**LAKSHMI, "handover": "blind"}), FakeControl()
    t = make(session, anril, control)
    out = await t.hand_to_person()
    assert out["ok"] and control.calls[0][0] == "blind"
    assert control.calls[0][1] == {"to_number": "919840011223", "caller_id": "917948568665"}


async def test_nobody_free_tells_model_to_note(session):
    anril, control = FakeAnril(handover={"ok": False, "reason": "none_free"}), FakeControl()
    out = await make(session, anril, control).hand_to_person()
    assert out["ok"] is False and "note_for_team" in out["instruction"] and control.calls == []


async def test_transfer_refused_reports_not_completed(session):
    anril, control = FakeAnril(handover=LAKSHMI), FakeControl(transfer_error=RuntimeError("409"))
    out = await make(session, anril, control).hand_to_person()
    assert out["ok"] is False and ("handover-done", {"completed": False}) in anril.posts


async def test_handover_404_is_over(session):
    assert await make(session, FakeAnril(handover=CallOver("h"))).hand_to_person() == OVER


async def test_settle_checks_status_once_and_never_double_reports(session):
    anril, control = FakeAnril(handover=LAKSHMI), FakeControl(status="completed")
    t = make(session, anril, control)
    await t.hand_to_person()
    await t.settle_transfer()
    await t.settle_transfer()
    assert anril.posts.count(("handover-done", {"completed": True})) == 1


async def test_settle_unsettled_leaves_it_to_the_call_report(session):
    anril, control = FakeAnril(handover=LAKSHMI), FakeControl(status="queued")
    t = make(session, anril, control)
    await t.hand_to_person()
    await t.settle_transfer()
    assert not any(path == "handover-done" for path, _ in anril.posts)  # Piopiy's "bridged" flag decides


async def test_stop_retries_once_after_one_second(session):
    sleeps = []
    anril = FakeAnril(stop=[{"ok": False}, {"ok": True}])
    assert (await make(session, anril, sleeps=sleeps).stop_calling())["ok"] is True
    assert anril.paths() == ["stop", "stop"] and sleeps == [1]


async def test_stop_fails_twice_tells_model(session):
    anril = FakeAnril(stop={"ok": False})
    out = await make(session, anril).stop_calling()
    assert out["ok"] is False and anril.paths() == ["stop", "stop"]


async def test_note_ok_and_refused(session):
    assert (await make(session, FakeAnril(note={"ok": True})).note_for_team("2 reports, Madurai")) == {"ok": True}
    assert (await make(session, FakeAnril(note={"ok": False})).note_for_team("x"))["ok"] is False


async def test_set_result_sets_summary_line(session):
    t = make(session, FakeAnril(result={"ok": True}))
    await t.set_result(True, "wants it for his son")
    assert t.meter.summary() == "Interested: wants it for his son"


async def test_end_call_waits_for_voice_then_hangs_up(session):
    control = FakeControl()
    t = make(session, FakeAnril(), control)
    t.meter.ai_started()
    await t.end_call()                      # AI still "speaking": gives up waiting after the cap, still hangs up
    assert control.calls == [("hangup", {"reason": "agent_ended"})]
