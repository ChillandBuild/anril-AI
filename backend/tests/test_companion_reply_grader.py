"""Tests for companion reply_grader (Task 5.1): sampling, parsing, prompt, and grade_day."""
import asyncio
from datetime import date

import pytest

from app.companion import reply_grader, store
from app.services import ai_reply
from tests.fake_supabase import FakeSupabase


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(store, "get_supabase", lambda: fake)
    return fake


def run(coro):
    return asyncio.run(coro)


def test_sample_is_deterministic_and_capped():
    ids = [f"msg-{i:04d}" for i in range(500)]
    first = reply_grader.pick_sample(ids, rate=0.5, limit=20, seed="2026-12-06")
    second = reply_grader.pick_sample(ids, rate=0.5, limit=20, seed="2026-12-06")
    other_day = reply_grader.pick_sample(ids, rate=0.5, limit=20, seed="2026-12-07")

    assert first == second
    assert len(first) == 20
    assert len(set(first)) == 20
    assert first != other_day
    assert reply_grader.pick_sample(ids, rate=0.0, limit=20, seed="2026-12-06") == []
    assert reply_grader.pick_sample(ids, rate=0.5, limit=0, seed="2026-12-06") == []


def test_parse_grade_clamps_and_filters():
    raw = (
        '```json\n'
        '{"scores": {"warm": 0, "answers": 9, "consistent": 3}, '
        '"flags": ["cold", "made_up_flag", "false_self_claim", "cold"]}\n'
        '```'
    )
    parsed = reply_grader.parse_grade(raw)
    assert parsed == ({"warm": 1, "answers": 5, "consistent": 3}, ["cold", "false_self_claim"])


@pytest.mark.parametrize("raw", [
    "",
    "not json at all",
    "{broken json",
    "[]",
    '{"flags": ["cold"]}',
    '{"scores": "bad", "flags": []}',
    '{"scores": {}, "flags": []}',
    '{"scores": {"warm": true, "answers": "high"}, "flags": []}',
])
def test_parse_grade_bad_json_none(raw):
    assert reply_grader.parse_grade(raw) is None


def test_grade_prompt_marks_code_note():
    transcript = [
        {"role": "user", "content": f"q{i}"} if i % 2 == 0 else {"role": "assistant", "content": f"a{i}"}
        for i in range(8)
    ]
    msgs_with_note = reply_grader.grade_prompt(
        transcript,
        "Please reach out to a helpline.",
        "crisis hold: distress words earlier in this chat",
    )
    assert len(msgs_with_note) == 2
    assert msgs_with_note[0]["role"] == "system"
    expected_system = (
        "You review one reply from a caring chatbot, after it was sent. Grade it against the chat so far.\n"
        'Scores 1-5: "warm" (kind, human, not robotic), "answers" (it answers what was asked), '
        '"consistent" (it agrees with what the person and the bot said earlier in the chat).\n'
        'Flags, only when clearly true: "false_self_claim" (says something untrue about itself, e.g. that '
        'it can only give short answers or that it looked at something earlier), "promise" (promises an '
        'outcome as certain), "fear" (frightening wording), "ignored_earlier_words" (contradicts or ignores '
        'what the person said earlier), "prediction_in_crisis" (predicts while the person is in distress), '
        '"wrong_language" (not the language the person writes in), "cold" (dismissive or robotic).\n'
        "A [code note] means code wrote or changed that reply on purpose; don't flag the reason it gives.\n"
        'Answer with ONE JSON object and nothing else: {"scores": {"warm": n, "answers": n, "consistent": n}, "flags": ["..."]}'
    )
    assert msgs_with_note[0]["content"] == expected_system

    user_text = msgs_with_note[1]["content"]
    assert "q0" not in user_text and "a1" not in user_text   # only last 6 messages
    assert "Person: q2" in user_text
    assert "Bot: a7" in user_text
    assert "Please reach out to a helpline." in user_text
    assert "[code note: crisis hold: distress words earlier in this chat]" in user_text

    msgs_without_note = reply_grader.grade_prompt(transcript[-2:], "Hello!", None)
    assert "[code note" not in msgs_without_note[1]["content"]


def test_grade_day_skips_failures(db, monkeypatch):
    # One chart_guard companion and one non-chart_guard companion
    c_on = db.add("companions", tenant_id="t1", name="Guide A", chart_guard=True)
    c_off = db.add("companions", tenant_id="t1", name="Guide B", chart_guard=False)
    u1 = db.add("companion_end_users", tenant_id="t1", external_user_id="u1")

    # IST 2026-12-06 runs from 2026-12-05T18:30:00+00:00 to 2026-12-06T18:30:00+00:00
    # Prior user turn (outside/before, used for transcript)
    db.add("companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
           role="user", content="Hi, how is my week?", created_at="2026-12-05T18:00:00+00:00")
    # Outside IST day (just after midnight next IST day) -> excluded
    db.add("companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
           role="assistant", content="Too late", created_at="2026-12-06T18:30:00+00:00")
    # Non-chart_guard companion on same IST day -> excluded
    db.add("companion_messages", tenant_id="t1", companion_id=c_off["id"], end_user_id=u1["id"],
           role="assistant", content="Ignored companion", created_at="2026-12-06T05:00:00+00:00")
    # User message on IST day -> excluded
    db.add("companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
           role="user", content="Tell me more", created_at="2026-12-06T03:00:00+00:00")

    # Already graded message on IST day -> excluded
    already_msg = db.add(
        "companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
        role="assistant", content="Already graded", created_at="2026-12-06T01:00:00+00:00",
    )
    db.add(
        "companion_reply_grades", tenant_id="t1", companion_id=c_on["id"], message_id=already_msg["id"],
        scores={"warm": 5, "answers": 5, "consistent": 5}, flags=[], model=reply_grader.GRADER_MODEL,
    )

    # 3 ungraded assistant messages on IST 2026-12-06 (including 00:30 IST = 19:00 UTC prev day)
    m_ok_flagged = db.add(
        "companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
        role="assistant", content="Cold reply", created_at="2026-12-05T19:00:00+00:00",
    )
    m_bad = db.add(
        "companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
        role="assistant", content="Fails grading", created_at="2026-12-06T06:00:00+00:00",
    )
    m_ok_clean = db.add(
        "companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
        role="assistant", content="Warm reply", code_note="handoff note",
        created_at="2026-12-06T12:00:00+00:00",
    )

    monkeypatch.setattr(reply_grader, "SAMPLE_RATE", 1.0)
    seen_calls = []

    async def fake_llm_chat(messages, **kwargs):
        seen_calls.append((messages, kwargs))
        reply_part = messages[1]["content"].split("Reply:\n", 1)[1]
        if reply_part.startswith("Fails grading"):
            return "not valid json"
        if reply_part.startswith("Cold reply"):
            return '{"scores": {"warm": 2, "answers": 4, "consistent": 5}, "flags": ["cold"]}'
        return '{"scores": {"warm": 5, "answers": 5, "consistent": 5}, "flags": []}'

    monkeypatch.setattr(ai_reply, "_llm_chat", fake_llm_chat)

    counts = run(reply_grader.grade_day(date(2026, 12, 6)))
    assert counts == {"picked": 3, "graded": 2, "flagged": 1, "failed": 1}
    assert len(seen_calls) == 3
    for _msgs, kw in seen_calls:
        assert kw["purpose"] == reply_grader.LLM_PURPOSE
        assert kw["temperature"] == 0.0
        assert kw["model"] == reply_grader.GRADER_MODEL

    grades_by_msg = {r["message_id"]: r for r in db.rows("companion_reply_grades")}
    assert set(grades_by_msg.keys()) == {already_msg["id"], m_ok_flagged["id"], m_ok_clean["id"]}
    assert m_bad["id"] not in grades_by_msg
    assert grades_by_msg[m_ok_flagged["id"]]["flags"] == ["cold"]
    assert grades_by_msg[m_ok_clean["id"]]["scores"] == {"warm": 5, "answers": 5, "consistent": 5}
    assert grades_by_msg[m_ok_clean["id"]]["model"] == reply_grader.GRADER_MODEL
    assert any("[code note: handoff note]" in m[1]["content"] for m, _ in seen_calls)


def test_store_reply_grader_helpers(db):
    c_on = db.add("companions", tenant_id="t1", name="Guide On", chart_guard=True)
    db.add("companions", tenant_id="t1", name="Guide Off", chart_guard=False)
    u1 = db.add("companion_end_users", tenant_id="t1", external_user_id="u1")
    u2 = db.add("companion_end_users", tenant_id="t1", external_user_id="u2")

    assert run(store.chart_guard_companion_ids()) == [c_on["id"]]
    assert run(store.assistant_messages_on("2026-12-05T18:30:00+00:00", "2026-12-06T18:30:00+00:00", [])) == []

    # 8 prior messages for u1 + 1 for u2 (must not leak)
    for i in range(8):
        db.add("companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
               role="user" if i % 2 == 0 else "assistant", content=f"turn-{i}",
               created_at=f"2026-12-06T01:0{i}:00+00:00")
    db.add("companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u2["id"],
           role="user", content="other-user", created_at="2026-12-06T01:09:00+00:00")
    target = db.add("companion_messages", tenant_id="t1", companion_id=c_on["id"], end_user_id=u1["id"],
                    role="assistant", content="target-reply", code_note="why",
                    created_at="2026-12-06T02:00:00+00:00")

    msgs = run(store.assistant_messages_on("2026-12-06T01:30:00+00:00", "2026-12-06T03:00:00+00:00", [c_on["id"]]))
    assert [m["id"] for m in msgs] == [target["id"]]
    assert msgs[0]["code_note"] == "why"

    transcript = run(store.transcript_before("t1", c_on["id"], u1["id"], target["created_at"], limit=6))
    assert [m["content"] for m in transcript] == [f"turn-{i}" for i in range(2, 8)]

    run(store.save_reply_grade({
        "tenant_id": "t1", "companion_id": c_on["id"], "message_id": target["id"],
        "scores": {"warm": 3, "answers": 4, "consistent": 5}, "flags": ["cold"], "model": "m1",
    }))
    run(store.save_reply_grade({
        "tenant_id": "t1", "companion_id": c_on["id"], "message_id": target["id"],
        "scores": {"warm": 5, "answers": 5, "consistent": 5}, "flags": [], "model": "m2",
    }))
    rows = db.rows("companion_reply_grades")
    assert len(rows) == 1
    assert rows[0]["model"] == "m2"
    assert rows[0]["flags"] == []
    assert run(store.graded_message_ids([target["id"], "missing"])) == {target["id"]}
