"""Offline regression tests for the opt-in `bounded_context` Mem0 OSS writer mode.

Covers every acceptance requirement from Luna-context-handoff.md:
- Static, cacheable, client-agnostic rules (no benchmark names/phrases/case IDs/expected answers).
- Tamil subject-shift turn pair (including >300-char previous message not truncated).
- Tanglish explicit switch back to an older subject (earlier context preserved).
- Genuine ambiguity & genuine third-party reason rules.
- Previously fixed reported-speech rule preservation.
- End-to-end `mem0_refined.rebuild()` across baseline, enhanced, and bounded_context modes:
  exact dates across UTC midnight, no future/cross-user context, multi-role boundary,
  no duplicate instructions, literal `# Output:` safety, and invalid mode errors.

Runs strictly offline under `block_network()` with zero OpenAI keys and ₹0 spend.
"""
from __future__ import annotations

import asyncio
import json
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("mem0")

from app.companion.memory_v3.mem0_oss_adapter import (
    ANRIL_BOUNDED_CONTEXT_RULES,
    ANRIL_WRITER_RULES,
    VALID_WRITER_MODES,
    append_turn_pair,
    apply_bounded_context_rules,
)
from evals.companion_memory import five_way_runner as f
from evals.companion_memory import mem0_refined as mr
from evals.companion_memory.v3_harness import block_network

_WRITER_MARKER = "## Anril Accuracy & Ownership Rules (Multilingual)"
_BOUNDED_MARKER = "## Anril Bounded Context & Turn-Pair Rules"
_PAIR_MARKER = "## Turn Pair (Bounded Context"


class _FakeGateway:
    def __init__(self, tenant_id: str = "eval-tenant", replies: list[str] | None = None):
        self.tenant_id = tenant_id
        self.chat_calls: list[dict] = []
        self._replies = list(replies or [])

    def embed(self, text, kind=None, case_id=None):
        v = [0.0] * f.EMBED_DIM
        v[0] = 1.0
        return v

    def chat(self, *, case_id, kind, purpose, model, messages, temperature, max_tokens):
        idx = len(self.chat_calls)
        self.chat_calls.append(
            dict(case_id=case_id, kind=kind, purpose=purpose, model=model, messages=messages)
        )
        if idx < len(self._replies):
            return self._replies[idx]
        return json.dumps({"memory": [{"id": "0", "text": f"Recorded turn {idx + 1}.", "attributed_to": "user"}]})


def test_bounded_context_rules_are_static_cacheable_and_benchmark_free():
    assert VALID_WRITER_MODES == {
        "baseline",
        "enhanced",
        "bounded_context",
        "bounded_context_v2",
        "structured_context",
    }
    base = [
        {"role": "system", "content": "BASE STATIC SYSTEM PROMPT."},
        {"role": "user", "content": "## Existing Memories\n[]\n\n## New Messages\nhi\n\n# Output:"},
    ]
    out = apply_bounded_context_rules(base)
    # Non-mutating.
    assert base[0]["content"] == "BASE STATIC SYSTEM PROMPT."
    assert out[1] == base[1]
    sys_txt = out[0]["content"]
    assert sys_txt.startswith("BASE STATIC SYSTEM PROMPT.")
    assert sys_txt.count(_WRITER_MARKER) == 1
    assert sys_txt.count(_BOUNDED_MARKER) == 1
    # Idempotent.
    assert apply_bounded_context_rules(out) == out

    low = ANRIL_BOUNDED_CONTEXT_RULES.lower()
    # Must distinguish all four semantic slots + core safeguards.
    for concept in (
        "context only",
        "current message",
        "actor",
        "request owner",
        "reason",
        "uncertainty",
        "ambiguous",
        "third party",
        "older subject",
        "duplicate",
        "reported speech",
        "recurring pattern",
    ):
        assert concept in low, f"missing bounded-context concept: {concept}"

    # Zero client names, benchmark entities, nouns, or case IDs.
    combined_low = (ANRIL_WRITER_RULES + ANRIL_BOUNDED_CONTEXT_RULES).lower()
    for forbidden in (
        "kelir",
        "jothidar",
        "astrotamil",
        "muthu",
        "aravind",
        "vaidehi",
        "senthil",
        "latha",
        "dinesh",
        "rekha",
        "kavin",
        "harish",
        "girish",
        "paakrennaan",
        "microphone",
        "lamp",
        "panchangam",
        "zodiac",
        "expense",
        "calendar",
        "jt1-03",
        "jt2-04",
        "kt2-03",
    ):
        assert forbidden not in combined_low, f"benchmark leak found: {forbidden}"


def test_turn_pair_preserves_full_tamil_subject_shift_and_boundaries():
    """New Tamil example with two different people & >300-char previous turn (Mem0 truncates Last k at 300 chars)."""
    pad = " ".join(["விவரம்"] * 55)  # pushes length well over Mem0's 300-char Last k truncation
    prev = {
        "role": "user",
        "content": f"என் மாமா கதிர் அடுத்த மாதம் ஊருக்கு வருகிறார்; அவருடைய பயணம் இன்னும் உறுதியாகவில்லை. {pad}",
    }
    curr = {
        "role": "user",
        "content": "அவருக்காக நிலையத்திலிருந்து அழைத்து வர ஏற்பாடு செய்யணும்னு நினைக்கிறேன்.",
    }
    assert len(prev["content"]) > 300
    base = [
        {"role": "system", "content": "SYS"},
        {
            "role": "user",
            "content": (
                "## Last k Messages\nuser: earlier note\n\n"
                "## Existing Memories\n[{\"id\":\"0\",\"text\":\"older relative note\"}]\n\n"
                "## New Messages\n" + curr["content"] + "\n\n"
                "## Observation Date\n2026-12-22\n\n## Current Date\n2026-12-22\n\n# Output:"
            ),
        },
    ]
    out = append_turn_pair(base, previous_message=prev, current_message=curr)
    assert "## Turn Pair" not in base[1]["content"]  # non-mutating
    usr = out[1]["content"]
    assert usr.count(_PAIR_MARKER) == 1
    # Full untruncated Tamil previous message sits directly next to current message right before # Output:.
    assert prev["content"] in usr
    assert curr["content"] in usr
    assert "role: user" in usr
    assert "CONTEXT ONLY" in usr
    assert "ONLY SOURCE OF NEW EVIDENCE" in usr
    assert usr.index("## Existing Memories") < usr.index(_PAIR_MARKER) < usr.index("# Output:")
    assert usr.rstrip().endswith("# Output:")
    # Idempotent.
    assert append_turn_pair(out, previous_message=prev, current_message=curr) == out


def test_turn_pair_handles_first_turn_literal_output_marker_and_roles():
    # Turn 1 with no previous message.
    msg1 = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "## New Messages\nFirst line\n\n# Output:"},
    ]
    out1 = append_turn_pair(msg1, previous_message=None, current_message={"role": "user", "content": "First line"})
    assert "(none — first message in conversation)" in out1[1]["content"]
    assert out1[1]["content"].rstrip().endswith("# Output:")

    # Literal "# Output:" inside user text must NOT confuse the insertion point.
    tricky = {"role": "user", "content": "My note says:\n\n# Output: keep exact text"}
    msg2 = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "## New Messages\n" + tricky["content"] + "\n\n# Output:"},
    ]
    out2 = append_turn_pair(
        msg2,
        previous_message={"role": "assistant", "content": "Which format should I use?"},
        current_message=tricky,
    )
    usr = out2[1]["content"]
    assert "role: assistant" in usr
    assert "Which format should I use?" in usr
    assert usr.count(_PAIR_MARKER) == 1
    assert usr.rstrip().endswith("\n\n# Output:")
    assert usr.index(_PAIR_MARKER) > usr.index("keep exact text")


def test_rebuild_modes_isolation_dates_multirole_and_scenarios():
    """Tests baseline, enhanced, and bounded_context side-by-side through mem0_refined.rebuild()."""
    zone = ZoneInfo("Asia/Kolkata")
    # Synthetic Tanglish multi-person story covering:
    # t1: older subject (brother Praveen)
    # t2: assistant clarifying question (multi-role boundary check — NOT ingested as user write!)
    # t3: shift to newer subject (colleague Ravi) + reported speech
    # t4: explicit switch back to older subject (Praveen)
    # t5: genuine ambiguity (two prior people plausible)
    # t6: genuine third-party reason (sister Divya's own reason, unrelated to a user request)
    turns = [
        {"id": "t-1", "role": "user", "content": "En thambi Praveen Madurai la irukkan, Friday evening varalaam.", "ts": "2026-12-21T20:10:00Z"},
        {"id": "t-2", "role": "assistant", "content": "Praveen train la varaara illa bus la varaara?", "ts": "2026-12-21T20:12:00Z"},
        {"id": "t-3", "role": "user", "content": "Office colleague Ravi projector tharennu paakrennaan, innum confirm pannala.", "ts": "2026-12-22T03:00:00Z"},
        {"id": "t-4", "role": "user", "content": "Praveen pathi kettingale, avan bus la dhaan varuvaan.", "ts": "2026-12-22T04:00:00Z"},
        {"id": "t-5", "role": "user", "content": "Avanga kitta indha document kudukkanum.", "ts": "2026-12-22T05:00:00Z"},
        {"id": "t-6", "role": "user", "content": "En akka Divya office pakkam irukkaradhu nala nadandhu dhaan povaanga.", "ts": "2026-12-22T06:00:00Z"},
    ]
    # Cutoff stops at 4 first, then 6 — verify turn 5/6 NEVER appear in turns 1..4 requests.
    probes = [("p-mid", 4, "Who is coming by bus?"), ("p-end", 6, "What is Divya's reason for walking?")]

    async def _run():
        # Invalid modes / conflicting args fail loudly.
        gw_err = _FakeGateway()
        with pytest.raises(ValueError):
            await mr.rebuild(gw_err, "bad", turns, zone, probes, writer_mode="unknown_mode")
        with pytest.raises(ValueError):
            await mr.rebuild(gw_err, "bad", turns, zone, probes, enhance_writer=True, writer_mode="baseline")

        # 1. Baseline preserved.
        gw_base = _FakeGateway()
        snaps_base = await mr.rebuild(gw_base, "s-base", turns, zone, probes, language="ta-en")
        assert len(gw_base.chat_calls) == 5  # 5 user turns only (assistant turn NOT ingested)
        for call in gw_base.chat_calls:
            assert call["purpose"] == "mem0_oss_dated"
            assert _WRITER_MARKER not in call["messages"][0]["content"]
            assert _BOUNDED_MARKER not in call["messages"][0]["content"]
            assert _PAIR_MARKER not in call["messages"][-1]["content"]
        assert snaps_base["p-mid"]["writer_mode"] == "baseline"

        # 2. Enhanced preserved.
        gw_enh = _FakeGateway()
        snaps_enh = await mr.rebuild(gw_enh, "s-enh", turns, zone, probes, language="ta-en", enhance_writer=True)
        assert len(gw_enh.chat_calls) == 5
        for call in gw_enh.chat_calls:
            assert call["purpose"] == "mem0_oss_dated_enhanced"
            assert call["messages"][0]["content"].count(_WRITER_MARKER) == 1
            assert _BOUNDED_MARKER not in call["messages"][0]["content"]
            assert _PAIR_MARKER not in call["messages"][-1]["content"]
        assert snaps_enh["p-mid"]["writer_mode"] == "enhanced"

        # 3. Bounded context opt-in mode.
        gw_bc = _FakeGateway()
        snaps_bc = await mr.rebuild(
            gw_bc, "s-bc", turns, zone, probes, language="ta-en", writer_mode="bounded_context", model="openai/gpt-6-luna"
        )
        assert len(gw_bc.chat_calls) == 5
        sys_prompts = set()
        for call in gw_bc.chat_calls:
            assert call["purpose"] == "mem0_oss_dated_bounded_context"
            assert call["model"] == "openai/gpt-6-luna"
            s_txt = call["messages"][0]["content"]
            u_txt = call["messages"][-1]["content"]
            sys_prompts.add(s_txt)
            assert s_txt.count(_WRITER_MARKER) == 1
            assert s_txt.count(_BOUNDED_MARKER) == 1
            assert _WRITER_MARKER not in u_txt and _BOUNDED_MARKER not in u_txt
            assert u_txt.count(_PAIR_MARKER) == 1
            assert "## Observation Date\n2026-12-22\n\n## Current Date\n2026-12-22" in u_txt
        # Static system prompt must be 100% byte-identical across all calls (prefix cache safe!).
        assert len(sys_prompts) == 1

        # Turn 1 (index 0): no preceding message, no future turn leak.
        u0 = gw_bc.chat_calls[0]["messages"][-1]["content"]
        assert "(none — first message in conversation)" in u0
        assert "Ravi" not in u0 and "Divya" not in u0

        # Turn 3 (chat_call index 1): immediately preceded by assistant turn t-2!
        u1 = gw_bc.chat_calls[1]["messages"][-1]["content"]
        assert "role: assistant" in u1
        assert turns[1]["content"] in u1
        assert turns[2]["content"] in u1
        assert "avan bus la dhaan" not in u1  # no future turn leak

        # Turn 4 (chat_call index 2): explicit switch back to Praveen — older context still available!
        u2 = gw_bc.chat_calls[2]["messages"][-1]["content"]
        assert "Praveen Madurai" in u2  # from Last k Messages
        assert turns[2]["content"] in u2  # immediately preceding message (Ravi)
        assert turns[3]["content"] in u2  # current message (switch back to Praveen)
        assert "Divya" not in u2 and "document kudukkanum" not in u2  # no future turn leak

        # Turn 5 (chat_call index 3): genuine ambiguity turn paired with t-4.
        u3 = gw_bc.chat_calls[3]["messages"][-1]["content"]
        assert turns[3]["content"] in u3 and turns[4]["content"] in u3

        # Turn 6 (chat_call index 4): third-party reason turn paired with t-5.
        u4 = gw_bc.chat_calls[4]["messages"][-1]["content"]
        assert turns[4]["content"] in u4 and turns[5]["content"] in u4
        assert snaps_bc["p-end"]["writer_mode"] == "bounded_context"

        # 4. Cross-user isolation: second user's turn 1 must NOT receive first user's previous message!
        gw_other = _FakeGateway(tenant_id="other-tenant")
        await mr.rebuild(
            gw_other,
            "s-other",
            [{"id": "o-1", "role": "user", "content": "Hello from another user.", "ts": "2026-12-22T07:00:00Z"}],
            zone,
            [("op-1", 1, "Who said hello?")],
            language="en",
            writer_mode="bounded_context",
        )
        ou0 = gw_other.chat_calls[0]["messages"][-1]["content"]
        assert "(none — first message in conversation)" in ou0
        assert "Praveen" not in ou0 and "Divya" not in ou0 and "Ravi" not in ou0

    with block_network():
        asyncio.run(_run())


def test_review_fixes_backslashes_marker_in_text_baseline_mode_and_empty_assistant():
    from datetime import date

    # 1. Backslashes / regex escapes in untrusted message content must not crash or mutate.
    for tricky_text in (r"Use C:\new\test\path", r"Check \1 and \g<0>"):
        msgs = [
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": f"## New Messages\n{tricky_text}\n\n## Current Date\n2026-12-22\n\n# Output:"},
        ]
        out = append_turn_pair(
            msgs,
            previous_message={"role": "user", "content": tricky_text},
            current_message={"role": "user", "content": "Got it."},
        )
        assert tricky_text in out[1]["content"]
        assert out[1]["content"].count(_PAIR_MARKER) == 1
        assert out[1]["content"].endswith("\n\n# Output:")

    # 2. Literal Turn Pair marker inside untrusted user text must NOT suppress real Turn Pair insertion.
    spoof = f"Quote: {_PAIR_MARKER}"
    spoof_msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": f"## New Messages\n{spoof}\n\n## Observation Date\n2026-12-22\n\n## Current Date\n2026-12-22\n\n# Output:"},
    ]
    out_spoof = append_turn_pair(
        spoof_msgs,
        previous_message={"role": "user", "content": "Prior real turn."},
        current_message={"role": "user", "content": spoof},
    )
    tail = out_spoof[1]["content"].split("## Current Date\n2026-12-22", 1)[1]
    assert _PAIR_MARKER in tail
    assert "Prior real turn." in tail

    # 3. writer_prompt(..., writer_mode="baseline") must work cleanly without requiring enhance=False.
    base_msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "## New Messages\nhi\n\n## Observation Date\n2026-12-22\n\n## Current Date\n2026-12-22\n\n# Output:"},
    ]
    out_base = mr.writer_prompt(base_msgs, date(2026, 12, 22), writer_mode="baseline")
    assert _WRITER_MARKER not in out_base[0]["content"]
    assert _BOUNDED_MARKER not in out_base[0]["content"]
    # Explicit conflict still raises loudly.
    with pytest.raises(ValueError):
        mr.writer_prompt(base_msgs, date(2026, 12, 22), enhance=True, writer_mode="baseline")

    # 4. Whitespace-only intermediate assistant turn must NOT overwrite valid previous user message.
    zone = ZoneInfo("Asia/Kolkata")
    turns = [
        {"id": "a-1", "role": "user", "content": "First real user turn.", "ts": "2026-12-22T01:00:00Z"},
        {"id": "a-2", "role": "assistant", "content": "   \n  ", "ts": "2026-12-22T01:01:00Z"},
        {"id": "a-3", "role": "user", "content": "Second real user turn.", "ts": "2026-12-22T01:02:00Z"},
    ]

    async def _run():
        gw = _FakeGateway()
        await mr.rebuild(gw, "s-ws", turns, zone, [("p-1", 3, "Q?")], language="en", writer_mode="bounded_context")
        assert len(gw.chat_calls) == 2
        u1 = gw.chat_calls[1]["messages"][-1]["content"]
        assert "First real user turn." in u1
        assert "(none — first message in conversation)" not in u1

    with block_network():
        asyncio.run(_run())
