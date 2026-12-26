"""Config contract, category routing and writer-call planning. Offline only."""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.companion.memory_v3.shared.registry import (
    CATEGORIES,
    ConfigStore,
    MemoryConfig,
    Pricing,
    Registry,
    spec_fingerprint,
    spec_from_dict,
    spec_to_dict,
)
A = "thinkingmachines/inkling-2-mini"
S = "thinkingmachines/inkling-2-small"
D = "deepseek/deepseek-v4.1-flash-1214"
L = "openai/gpt-6-luna"
H = "anthropic/claude-haiku-5.5"
ALL = frozenset(CATEGORIES)


def _spec_writers(semantic, episodic, procedural):
    return {"semantic": semantic, "episodic": episodic, "procedural": procedural}


def _single(model):
    return MemoryConfig("ninai", model, reply_model=D)


def _specialised(sem, epi, proc):
    return MemoryConfig(
        "mem0_oss", reply_model="meta/muse-glimmer-1.5",
        writer_mode="specialised", specialised_writers=_spec_writers(sem, epi, proc),
    )


# ---- A. config validation -------------------------------------------------

@pytest.mark.parametrize("kwargs, message", [
    ({"writer_mode": "batchy", "writer_model": A}, "Unknown writer mode"),
    ({"writer_model": A, "extraction_mode": "stream"}, "Unknown extraction mode"),
    ({"writer_model": None}, "needs writer_model"),
    ({"writer_model": A, "specialised_writers": _spec_writers(A, A, A)},
     "must not set specialised_writers"),
    ({"writer_mode": "specialised", "writer_model": A,
      "specialised_writers": _spec_writers(A, A, A)}, "must not set writer_model"),
    ({"writer_mode": "specialised", "specialised_writers": None}, "need exactly"),
    ({"writer_mode": "specialised", "specialised_writers": {"semantic": A, "episodic": A}},
     "need exactly"),
    ({"writer_mode": "specialised",
      "specialised_writers": {**_spec_writers(A, A, A), "extra": A}}, "need exactly"),
    ({"writer_mode": "specialised", "specialised_writers": _spec_writers(A, "", A)},
     "non-empty model id"),
    ({"writer_mode": "specialised", "specialised_writers": _spec_writers(A, None, A)},
     "non-empty model id"),
])
def test_config_validation_errors(kwargs, message):
    with pytest.raises(ValueError, match=message):
        MemoryConfig("ninai", reply_model=D, **kwargs)


def test_unsupported_engine_and_fixed_embedding_still_rejected():
    with pytest.raises(ValueError):
        MemoryConfig("other", A)
    with pytest.raises(ValueError):
        MemoryConfig("ninai", A, embedding_dims=1536)


def test_positional_construction_is_backward_compatible():
    config = MemoryConfig("ninai", A, D, (), "gemini-embedding-2", 768)
    assert config.writer_mode == "single"
    assert config.writer_model == A and config.reply_model == D
    assert config.extraction_mode is None and config.specialised_writers is None
    assert config.writer_ids() == (A,)
    assert config.writer_for("episodic") == A


def test_specialised_copies_the_dict_and_routes_per_category():
    writers = _spec_writers(D, D, H)
    config = MemoryConfig("mem0_oss", writer_mode="specialised", specialised_writers=writers)
    writers["procedural"] = A  # caller mutation must not leak into the config
    assert config.writer_for("procedural") == H
    assert config.writer_for("semantic") == D
    assert config.writer_ids() == (D, H)


def test_writer_for_rejects_unknown_category():
    with pytest.raises(ValueError):
        _single(A).writer_for("emotional")


# ---- ConfigStore ----------------------------------------------------------

def test_store_rejects_unknown_disabled_and_no_structured_output_models():
    reg = Registry()
    store = ConfigStore(reg)
    with pytest.raises(ValueError, match="Unknown writer model"):
        store.set("t1", _single("nope/model"))
    with pytest.raises(ValueError, match="disabled"):
        ConfigStore(reg.disable(A)).set("t1", _single(A))
    no_json = reg.with_spec(replace(reg.get(A), structured_output="none"))
    with pytest.raises(ValueError, match="no structured output"):
        ConfigStore(no_json).set("t1", _single(A))
    with pytest.raises(ValueError, match="disabled"):
        ConfigStore(reg.disable(H)).set("t1", MemoryConfig("ninai", A, fallback_models=(H,)))
    with pytest.raises(ValueError, match="Unknown writer model"):
        store.set("t1", MemoryConfig("ninai", A, fallback_models=("nope/fallback",)))


def test_version_counter_increments_and_follows_resolve():
    store = ConfigStore(Registry())
    assert store.version("t1", "agent-1") == 0
    store.set("t1", _single(A))
    v1 = store.version("t1", "agent-1")
    assert v1 > 0 and store.version("t1", None) == v1
    store.set("t1", _single(D))  # tenant default changes
    v2 = store.version("t1", "agent-1")
    assert v2 > v1
    store.set("t1", _single(H), agent_id="agent-1")  # agent override wins
    v3 = store.version("t1", "agent-1")
    assert v3 > v2
    store.set("t1", _single(S))  # tenant change does not affect the agent's resolved config
    assert store.version("t1", "agent-1") == v3
    assert store.resolve("t1", "agent-1").writer_model == H


def test_resolve_returns_none_and_version_zero_when_a_writer_is_disabled_later():
    reg = Registry()
    store = ConfigStore(reg)
    store.set("t1", _single(A))
    store.registry = reg.disable(A)
    assert store.resolve("t1", "agent-1") is None
    assert store.version("t1", "agent-1") == 0


def test_resolve_checks_every_specialised_writer():
    reg = Registry()
    store = ConfigStore(reg)
    store.set("t1", _specialised(D, D, H))
    store.registry = reg.disable(H)
    assert store.resolve("t1", "agent-1") is None
    assert store.version("t1", "agent-1") == 0


# ---- spec serialisation ---------------------------------------------------

@pytest.mark.parametrize("model_id", [A, S, D, L, H, "gemini-3.5-flash-lite"])
def test_spec_round_trip_is_equal_and_json_safe(model_id):
    import json

    spec = Registry().get(model_id)
    data = spec_to_dict(spec)
    assert json.loads(json.dumps(data)) == data
    assert spec_from_dict(data) == spec


def test_fingerprint_changes_on_service_tier_and_pricing():
    spec = Registry().get(D)
    base = spec_fingerprint(spec)
    assert spec_fingerprint(replace(spec)) == base
    assert spec_fingerprint(replace(spec, service_tier="flex")) != base
    cheaper = replace(spec, pricing=Pricing(0.01, 0.2, source="changed"))
    assert spec_fingerprint(cheaper) != base


# ---- B. routing -----------------------------------------------------------

# ---- plan() ---------------------------------------------------------------

ROUTES = {
    "m1": frozenset({"semantic"}),
    "m2": frozenset({"episodic"}),
    "m3": frozenset({"procedural"}),
    "m4": ALL,
}
