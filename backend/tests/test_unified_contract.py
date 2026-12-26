"""Record contract, engine conversions, model registry and mocked provider compatibility.

These prove adapter, schema and pipeline behaviour only. They say nothing about how well
any model understands Tamil, Tanglish or English.
"""

import json

import pytest

from app.companion.memory_v3.contracts import MemoryKind
from app.companion.memory_v3.shared.registry import ConfigStore, MemoryConfig, Registry
from tests.unified_memory_fakes import claim, message, scope

IDS = Registry().ids()


def test_the_eight_models_are_registered_and_none_is_production_ready():
    assert IDS == (
        "thinkingmachines/inkling-2-mini", "thinkingmachines/inkling-2-small",
        "deepseek/deepseek-v4.1-flash-1214", "openai/gpt-6-luna", "meta/muse-ember-1.1",
        "meta/muse-glimmer-1.5", "gemini-3.5-flash-lite", "anthropic/claude-haiku-5.5")
    for model in IDS:
        spec = Registry().get(model)
        assert not spec.production_ready and not spec.pricing.verified
        assert spec.evaluation_status == "not_evaluated"


def test_config_is_per_agent_with_no_silent_default_or_switch():
    configs = ConfigStore(Registry())
    assert configs.resolve("t1", "a1") is None
    configs.set("t1", MemoryConfig("ninai", IDS[0]))
    configs.set("t1", MemoryConfig("mem0_oss", IDS[1]), agent_id="a2")
    assert configs.resolve("t1", "a1").writer_model == IDS[0]
    assert configs.resolve("t1", "a2").engine == "mem0_oss"
    assert configs.resolve("t2", "a1") is None
    assert configs.resolve("t1", "a1").fallback_models == ()
    with pytest.raises(ValueError):
        MemoryConfig("zep", IDS[0])
    with pytest.raises(ValueError):
        MemoryConfig("ninai", IDS[0], embedding_dims=1536)


# --- mocked providers -------------------------------------------------------------------------

GOOD = {"claims": [claim("m1", "I like tea", "Likes tea", "preference")]}


def _body(spec, text, finish=True, model=None, usage=True):
    model = model or spec.model_id
    if spec.provider == "google":
        body = {"modelVersion": model, "candidates": [
            {"content": {"parts": [{"text": text}]}, "finishReason": "STOP" if finish else "MAX_TOKENS"}]}
        if usage:
            body["usageMetadata"] = {"promptTokenCount": 90, "candidatesTokenCount": 30}
        return body
    body = {"model": model, "choices": [
        {"message": {"content": text}, "finish_reason": "stop" if finish else "length"}]}
    if usage:
        body["usage"] = {"prompt_tokens": 90, "completion_tokens": 30}
    return body


def _claims(*changes):
    return json.dumps({"claims": [{**GOOD["claims"][0], **change} for change in changes]})


CASES = {
    "valid": (lambda s: (200, _body(s, json.dumps(GOOD))), "done", 1),
    "empty": (lambda s: (200, _body(s, '{"claims":[]}')), "partial", 0),  # silence is not "no memory"
    "declared_no_memory": (lambda s: (200, _body(
        s, '{"claims":[],"message_outcomes":[{"message_id":"m1","status":"no_memory"}]}')), "done", 0),
    "duplicates": (lambda s: (200, _body(s, json.dumps({"claims": GOOD["claims"] * 2}))), "done", 1),
    "missing_field": (lambda s: (200, _body(s, '{"claims":[{"kind":"fact"}]}')), "partial", 0),
    "wrong_types": (lambda s: (200, _body(s, '{"claims":["tea", 5, null]}')), "partial", 0),
    "bad_type": (lambda s: (200, _body(s, json.dumps({"claims": [{**GOOD["claims"][0], "kind": "mood"}]}))), "done", 0),
    "malformed": (lambda s: (200, _body(s, "Sure! here you go")), "parked", 0),
    "truncated": (lambda s: (200, _body(s, json.dumps(GOOD), finish=False)), "parked", 0),
    "wrong_model": (lambda s: (200, _body(s, json.dumps(GOOD), model="someone/else")), "parked", 0),
    "unsupported_param": (lambda s: (400, {"error": {"message": "response_format"}}), "parked", 0),
    "server_error": (lambda s: (500, {}), "parked", 0),
    "rate_limit": (lambda s: (429, {}), "retry", 0),
    "no_usage": (lambda s: (200, _body(s, json.dumps(GOOD), usage=False)), "done", 1),
    "multiple": (lambda s: (200, _body(s, _claims({}, {"value": "Likes hot tea", "kind": "fact"}))), "done", 2),
    "fabricated_source": (lambda s: (200, _body(s, _claims({"message_id": "m99"}))), "partial", 0),
    "bad_evidence": (lambda s: (200, _body(s, _claims({"quote": "I love coffee"}))), "done", 0),
    "invented_opposite": (lambda s: (200, _body(s, _claims({}, {"value": "Dislikes tea", "polarity": "dislike"}))), "done", 1),
}
