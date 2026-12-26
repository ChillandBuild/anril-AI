"""Offline Phase 2 regression tests for Approaches A, B, and C (development fixtures ONLY).

Does NOT touch or reference `causal-holdout-30-v1/`.
Note: Mocked extraction responses test wiring, validation, rendering, isolation, and prompt
contracts deterministically — they do NOT prove real LLM extraction accuracy.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("mem0")

from app.companion.memory_v3.mem0_oss_adapter import (
    ANRIL_BOUNDED_CONTEXT_RULES,
    ANRIL_WRITER_RULES,
    VALID_WRITER_MODES,
)
from app.companion.memory_v3.structured_writer import (
    ANRIL_STRUCTURED_CONTEXT_RULES,
    STRUCTURED_MAX_TOKENS,
    apply_structured_context_rules,
    render_semantic_memory_text,
    schema_summary,
    validate_and_convert_structured_response,
)
from app.companion.memory_v3.writer_modes import (
    ANRIL_BOUNDED_CONTEXT_V2_RULES,
    append_turn_pair_v2,
    apply_bounded_context_v2_rules,
    prompt_diff_summary,
)
from evals.companion_memory import five_way_runner as f
from evals.companion_memory import mem0_refined as mr
from evals.companion_memory.v3_harness import block_network

IST = ZoneInfo("Asia/Kolkata")


class _MockGateway:
    def __init__(self, tenant_id: str = "dev-tenant", replies: list[str] | None = None):
        self.tenant_id = tenant_id
        self.chat_calls: list[dict] = []
        self._replies = list(replies or [])

    def embed(self, text, kind=None, case_id=None):
        v = [0.0] * f.EMBED_DIM
        for tok in re.findall(r"[a-z0-9\u0B80-\u0BFF]+", str(text).lower()):
            v[hash(tok) % f.EMBED_DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def chat(self, *, case_id, kind, purpose, model, messages, temperature, max_tokens):
        idx = len(self.chat_calls)
        self.chat_calls.append(
            dict(
                case_id=case_id,
                kind=kind,
                purpose=purpose,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        )
        if idx < len(self._replies):
            return self._replies[idx]
        return json.dumps({"memory": [{"id": "0", "text": f"Dev note {idx + 1}.", "attributed_to": "user"}]})


def test_01_02_03_structured_request_reason_third_party_and_ambiguous_causality():
    # 1. Previous request followed by a new reason.
    r1 = validate_and_convert_structured_response(
        json.dumps(
            {
                "memory": [
                    {
                        "id": "0",
                        "attributed_to": "user",
                        "linked_memory_ids": ["0"],
                        "link_relations": {"0": "related"},
                        "semantic": {
                            "request_owner": "User",
                            "action": "Requested plain-label packaging",
                            "supporting_fact": "Sister prefers minimal text",
                            "reason": "Easier for the recipient to scan quickly",
                            "reason_for": "user_request",
                            "source_message_ids": ["m-4", "m-5"],
                            "evidence_type": "explicit",
                        },
                    }
                ]
            }
        ),
        allowed_source_ids={"m-4", "m-5"},
    )
    assert r1.ok and len(r1.items) == 1
    assert "reason for user_request: Easier for the recipient to scan quickly" in r1.items[0]["text"]
    assert "requested by User" in r1.items[0]["text"]
    assert r1.items[0]["linked_memory_ids"] == ["0"]
    assert r1.items[0]["link_relations"] == {"0": "related"}

    # 2. Third party's independent reason stays owned by third party action.
    r2 = validate_and_convert_structured_response(
        json.dumps(
            {
                "memory": [
                    {
                        "id": "0",
                        "attributed_to": "user",
                        "semantic": {
                            "actor": "Neighbour Karthik",
                            "action": "Takes the early shuttle",
                            "reason": "His shift opens before sunrise",
                            "reason_for": "third_party_action",
                            "source_message_ids": ["m-6"],
                            "evidence_type": "explicit",
                        },
                    }
                ]
            }
        ),
        allowed_source_ids={"m-6"},
    )
    assert r2.ok and len(r2.items) == 1
    assert "Neighbour Karthik" in r2.items[0]["text"]
    assert "reason for third_party_action: His shift opens before sunrise" in r2.items[0]["text"]

    # 3. Ambiguous causal relationship preserved explicitly as unknown.
    r3 = validate_and_convert_structured_response(
        json.dumps(
            {
                "memory": [
                    {
                        "id": "0",
                        "attributed_to": "user",
                        "semantic": {
                            "actor": "User",
                            "action": "Mentioned quiet seating",
                            "reason": "Avoid noise",
                            "reason_for": "unknown",
                            "evidence_type": "unknown",
                            "uncertainty": "unclear whether reason applies to prior request or separate habit",
                        },
                    }
                ]
            }
        )
    )
    assert r3.ok and len(r3.items) == 1
    assert "reason for unknown" in r3.items[0]["text"]
    assert "uncertainty:" in r3.items[0]["text"]


def test_04_to_10_competing_subjects_tamil_omitted_tanglish_reported_negation_condition_switch_delayed():
    # Competing subjects, Tamil omitted subjects, Tanglish reported speech, negation, conditional, switch, delayed clarification.
    raw = json.dumps(
        {
            "memory": [
                {
                    "id": "0",
                    "attributed_to": "user",
                    "semantic": {
                        "actor": "Colleague Balu",
                        "action": "Offered to confirm delivery slot",
                        "commitment_status": "tentative",
                        "evidence_type": "reported",
                        "uncertainty": "Not confirmed yet",
                        "source_message_ids": ["m-3"],
                    },
                },
                {
                    "id": "1",
                    "attributed_to": "user",
                    "semantic": {
                        "actor": "User",
                        "action": "Attend the Saturday workshop",
                        "negated": True,
                        "condition": "If afternoon travel is delayed",
                        "commitment_status": "conditional",
                        "evidence_type": "explicit",
                        "source_message_ids": ["m-9"],
                    },
                },
            ]
        }
    )
    parsed = validate_and_convert_structured_response(raw, allowed_source_ids={"m-3", "m-9"})
    assert parsed.ok and len(parsed.items) == 2
    t0, t1 = parsed.items[0]["text"], parsed.items[1]["text"]
    assert "[reported]" in t0 and "status: tentative" in t0 and "uncertainty: Not confirmed yet" in t0
    assert "[NEGATED]" in t1 and "condition: If afternoon travel is delayed" in t1 and "status: conditional" in t1

    # Verify Approach B prompt carries explicit rules for Tamil/Tanglish, omitted subjects, switches, delayed reasons, no duplication.
    v2_low = ANRIL_BOUNDED_CONTEXT_V2_RULES.lower()
    for phrase in (
        "may be referenced",
        "earlier request",
        "not** require duplicating",
        "third party",
        "proximity alone",
        "uncertain",
        "most recent compatible referent",
        "switches back to an older subject",
        "reported speech",
        "negations",
        "dependencies",
    ):
        assert phrase in v2_low, f"missing v2 rule phrase: {phrase}"

    # Verify Approach B is strictly leaner than Approach A.
    diff = prompt_diff_summary()
    assert diff["delta"]["system_addendum_chars"] < 0
    assert diff["approach_b"]["system_addendum_chars"] < diff["approach_a"]["system_addendum_chars"]


def test_11_12_13_14_15_no_unsupported_causality_source_linkage_malformed_and_missing_optional():
    # 12. Bare person name as reason_for rejected deterministically.
    bad_bare = validate_and_convert_structured_response(
        json.dumps(
            {
                "memory": [
                    {
                        "id": "0",
                        "semantic": {
                            "actor": "Ananya",
                            "action": "Ordered mild tea",
                            "reason": "Easier digestion",
                            "reason_for": "Ananya",
                        },
                    }
                ]
            }
        )
    )
    assert not bad_bare.ok
    assert any(e.code == "reason_for_is_bare_person" for e in bad_bare.errors)

    # Reason missing target rejected.
    bad_missing = validate_and_convert_structured_response(
        json.dumps({"memory": [{"id": "0", "semantic": {"action": "Sent summary", "reason": "Save time"}}]})
    )
    assert not bad_missing.ok
    assert any(e.code == "reason_missing_target" for e in bad_missing.errors)

    # 13. Invalid/future source_message_id rejected.
    bad_src = validate_and_convert_structured_response(
        json.dumps(
            {"memory": [{"id": "0", "semantic": {"action": "Note", "source_message_ids": ["m-99"]}}]}
        ),
        allowed_source_ids={"m-1", "m-2"},
    )
    assert not bad_src.ok
    assert any(e.code == "invalid_source_message_id" for e in bad_src.errors)

    # 14. Malformed & truncated JSON rejected (never silently accepted).
    for broken in ("{not valid json", '{"memory": [{"id": "0"', '{"wrong": []}', "plain prose"):
        res = validate_and_convert_structured_response(broken)
        assert not res.ok
        assert res.items == []
        assert len(res.errors) >= 1

    # 15. Missing optional fields & empty memory list both valid.
    empty_ok = validate_and_convert_structured_response('{"memory": []}')
    assert empty_ok.ok and empty_ok.items == [] and empty_ok.errors == []

    minimal_text_only = validate_and_convert_structured_response(
        json.dumps({"memory": [{"id": "0", "text": "Plain standalone observation."}]})
    )
    assert not minimal_text_only.ok
    assert minimal_text_only.stats["text_only"] == 1
    assert any(e.code == "text_only_unstructured" for e in minimal_text_only.errors)

    # Simple standalone preference/fact passes cleanly without inventing actor/motive.
    minimal_ok = validate_and_convert_structured_response(
        json.dumps(
            {
                "memory": [
                    {
                        "id": "0",
                        "semantic": {"action": "Prefers warm beverages in the morning", "evidence_type": "explicit"},
                    }
                ]
            }
        )
    )
    assert minimal_ok.ok and minimal_ok.stats["fully_structured"] == 1

    # Schema summary exposes realistic token budget > Approach A's 400.
    ss = schema_summary()
    assert ss["recommended_max_tokens"] == STRUCTURED_MAX_TOKENS > 400
    assert render_semantic_memory_text({}, fallback_text="Fallback stays intact.") == "Fallback stays intact."


def test_16_17_18_19_20_all_three_modes_wired_through_rebuild_and_baseline_preserved():
    assert VALID_WRITER_MODES == {
        "baseline",
        "enhanced",
        "bounded_context",
        "bounded_context_v2",
        "structured_context",
    }
    turns = [
        {"id": "m-1", "role": "user", "content": "பயணத்துக்கு முன்னாடி சின்ன பெட்டியை எடுத்து வைக்கணும்.", "ts": "2026-12-21T20:10:00Z"},
        {"id": "m-2", "role": "user", "content": "Maama Prakash paathukirennaan, confirm pannala.", "ts": "2026-12-22T03:00:00Z"},
        {"id": "m-3", "role": "user", "content": "Earlier I said 12 packets, actually it is 8 packets.", "ts": "2026-12-22T04:00:00Z"},
    ]
    probes = [("p-1", 3, "How many packets now?")]

    async def _run():
        # 20. Baseline, enhanced, and Approach A remain unchanged.
        gw_base = _MockGateway()
        s_base = await mr.rebuild(gw_base, "u-base", turns, IST, probes, language="ta-en")
        assert all(c["purpose"] == "mem0_oss_dated" and c["max_tokens"] == 400 for c in gw_base.chat_calls)
        assert all(ANRIL_WRITER_RULES not in c["messages"][0]["content"] for c in gw_base.chat_calls)
        assert s_base["p-1"]["writer_mode"] == "baseline"

        gw_enh = _MockGateway()
        s_enh = await mr.rebuild(gw_enh, "u-enh", turns, IST, probes, language="ta-en", enhance_writer=True)
        assert all(c["purpose"] == "mem0_oss_dated_enhanced" and c["max_tokens"] == 400 for c in gw_enh.chat_calls)
        assert all(c["messages"][0]["content"].count(ANRIL_WRITER_RULES) == 1 for c in gw_enh.chat_calls)
        assert all(ANRIL_BOUNDED_CONTEXT_RULES not in c["messages"][0]["content"] for c in gw_enh.chat_calls)
        assert s_enh["p-1"]["writer_mode"] == "enhanced"

        gw_a = _MockGateway()
        s_a = await mr.rebuild(gw_a, "u-a", turns, IST, probes, language="ta-en", writer_mode="bounded_context")
        assert all(c["purpose"] == "mem0_oss_dated_bounded_context" and c["max_tokens"] == 400 for c in gw_a.chat_calls)
        assert all(
            c["messages"][0]["content"].count(ANRIL_WRITER_RULES) == 1
            and c["messages"][0]["content"].count(ANRIL_BOUNDED_CONTEXT_RULES) == 1
            for c in gw_a.chat_calls
        )
        assert s_a["p-1"]["writer_mode"] == "bounded_context"

        # Approach B: bounded_context_v2 (single de-duplicated rule block, NOT stacked with Approach A!).
        gw_b = _MockGateway()
        s_b = await mr.rebuild(gw_b, "u-b", turns, IST, probes, language="ta-en", writer_mode="bounded_context_v2")
        assert len({c["messages"][0]["content"] for c in gw_b.chat_calls}) == 1
        for c in gw_b.chat_calls:
            assert c["purpose"] == "mem0_oss_dated_bounded_context_v2"
            assert c["max_tokens"] == 400
            sc, uc = c["messages"][0]["content"], c["messages"][-1]["content"]
            assert sc.count(ANRIL_BOUNDED_CONTEXT_V2_RULES) == 1
            assert ANRIL_WRITER_RULES not in sc and ANRIL_BOUNDED_CONTEXT_RULES not in sc
            assert "## Observation Date\n2026-12-22\n\n## Current Date\n2026-12-22" in uc
            assert "may be referenced to attach a new reason" in uc
        # 17. No future-message leakage into turn 1.
        assert "Prakash" not in gw_b.chat_calls[0]["messages"][-1]["content"]
        assert "packets" not in gw_b.chat_calls[0]["messages"][-1]["content"]
        assert s_b["p-1"]["writer_mode"] == "bounded_context_v2"

        # Approach C: structured_context (uses STRUCTURED_MAX_TOKENS, records malformed error without storing it,
        # preserves valid correction link!).
        gw_c = _MockGateway(
            replies=[
                json.dumps({"memory": [{"id": "0", "attributed_to": "user", "semantic": {"actor": "User", "action": "Pack small box before travel", "source_message_ids": ["m-1"]}}]}),
                "{malformed json from model",  # Stage 3 MUST reject & log, NOT crash or store!
                json.dumps(
                    {
                        "memory": [
                            {
                                "id": "0",
                                "attributed_to": "user",
                                "linked_memory_ids": ["0"],
                                "link_relations": {"0": "correction"},
                                "semantic": {
                                    "actor": "User",
                                    "action": "Corrected packet count to 8 instead of 12",
                                    "source_message_ids": ["m-3"],
                                    "evidence_type": "explicit",
                                },
                            }
                        ]
                    }
                ),
            ]
        )
        s_c = await mr.rebuild(gw_c, "u-c", turns, IST, probes, language="ta-en", writer_mode="structured_context")
        assert len({c["messages"][0]["content"] for c in gw_c.chat_calls}) == 1
        for c in gw_c.chat_calls:
            assert c["purpose"] == "mem0_oss_dated_structured_context"
            assert c["max_tokens"] == STRUCTURED_MAX_TOKENS
            assert c["messages"][0]["content"].count(ANRIL_STRUCTURED_CONTEXT_RULES) == 1
            assert "## Observation Date\n2026-12-22\n\n## Current Date\n2026-12-22" in c["messages"][-1]["content"]
        assert s_c["p-1"]["writer_mode"] == "structured_context"
        assert s_c["p-1"]["max_tokens"] == STRUCTURED_MAX_TOKENS
        # Turn 2 malformed output was explicitly captured as validation failure, NOT stored!
        assert len(s_c["p-1"]["validation_errors"]) == 1
        assert s_c["p-1"]["validation_errors"][0]["code"] == "invalid_json"
        assert s_c["p-1"]["validation_errors"][0]["turn_id"] == "m-2"
        assert all(src != "m-2" for src, _ in s_c["p-1"]["stored"])
        # Turn 3 valid correction was stored!
        assert any("8 instead of 12" in txt for _, txt in s_c["p-1"]["stored"])

        # 18. Cross-user isolation: fresh rebuild sees zero prior user content.
        gw_other = _MockGateway(tenant_id="other-tenant")
        await mr.rebuild(
            gw_other,
            "u-other",
            [{"id": "o-1", "role": "user", "content": "Unrelated user line.", "ts": "2026-12-22T09:00:00Z"}],
            IST,
            [("op", 1, "Q?")],
            language="en",
            writer_mode="bounded_context_v2",
        )
        assert "Prakash" not in gw_other.chat_calls[0]["messages"][-1]["content"]
        assert "packets" not in gw_other.chat_calls[0]["messages"][-1]["content"]

    with block_network():
        asyncio.run(_run())


def test_approaches_b_and_c_are_generic_and_backslash_safe():
    combined = (ANRIL_BOUNDED_CONTEXT_V2_RULES + ANRIL_STRUCTURED_CONTEXT_RULES).lower()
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
        "jt2-04",
        "jt1-03",
        "kt2-03",
        "bookkeeping",
        "calendar",
        "microphone",
        "panchangam",
    ):
        assert forbidden not in combined, f"leak found: {forbidden}"

    tricky = r"Check C:\new\test\path and \1 \g<0>"
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": f"## New Messages\n{tricky}\n\n## Current Date\n2026-12-22\n\n# Output:"},
    ]
    out_b = append_turn_pair_v2(
        apply_bounded_context_v2_rules(msgs),
        previous_message={"role": "user", "content": tricky},
        current_message={"role": "user", "content": "Confirmed."},
    )
    assert tricky in out_b[1]["content"]
    assert out_b[1]["content"].endswith("\n\n# Output:")
    assert apply_structured_context_rules(msgs)[0]["content"].count(ANRIL_STRUCTURED_CONTEXT_RULES) == 1
