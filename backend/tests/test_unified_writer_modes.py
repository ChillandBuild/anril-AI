"""Writer modes: config matrix (Part 1) and category, lifecycle and failure behaviour (Part 2).

Offline only. Every writer is a fake callable; nothing touches a provider or the network.
"""

import dataclasses
import json

import pytest

from app.companion.memory_v3.contracts import MemoryKind
from app.companion.memory_v3.shared.registry import MemoryConfig
from tests.unified_memory_fakes import claim, message, scope

SEM, EPI, PROC = "semantic", "episodic", "procedural"
ALL3 = frozenset({SEM, EPI, PROC})
DEEPSEEK = "deepseek/deepseek-v4.1-flash-1214"
MINI = "thinkingmachines/inkling-2-mini"
SMALL = "thinkingmachines/inkling-2-small"
LUNA = "openai/gpt-6-luna"
HAIKU = "anthropic/claude-haiku-5.5"

# letter -> (model for semantic, episodic, procedural), expected writer calls
MATRIX = {
    "A": ((MINI,) * 3, 1),
    "B": ((DEEPSEEK,) * 3, 1),
    "C": ((LUNA,) * 3, 1),
    "D": ((DEEPSEEK, DEEPSEEK, HAIKU), 2),
    "E": ((MINI, MINI, SMALL), 2),
    "F": ((LUNA, LUNA, HAIKU), 2),
    "G": ((MINI, DEEPSEEK, HAIKU), 3),
    "H": ((SMALL, SMALL, SMALL), 1),
}
SINGLE_LETTERS = {"A": MINI, "B": DEEPSEEK, "C": LUNA}

TEXT = "I like tea, tomorrow I will travel, call me Prem"
CLAIMS = [
    claim("m1", "I like tea", "Likes tea", "preference"),
    claim("m1", "tomorrow I will travel", "Will travel tomorrow", "future_plan"),
    claim("m1", "call me Prem", "Call the user Prem", "communication_rule",
          behaviour_field="address", behaviour_value="Prem"),
]


def config_for(engine, letter):
    models, _ = MATRIX[letter]
    if letter in SINGLE_LETTERS:
        return MemoryConfig(engine, SINGLE_LETTERS[letter])
    sem, epi, proc = models
    return MemoryConfig(engine, writer_mode="specialised", specialised_writers={
        SEM: sem, EPI: epi, PROC: proc})


# ---- Part 2: category routing (config D: semantic and episodic share deepseek, procedural is haiku)

def _models(writer):
    return [call["model"] for call in writer.calls]


# ---- Part 2: what gets stored (single config, so every category is in one writer)

from datetime import timedelta  # noqa: E402

from tests.unified_memory_fakes import BASE

ONE = MemoryConfig("ninai", MINI)


def _by_status(c, status):
    return [r.value for r in c.store.export(scope()) if r.status.value == status]


# ---- Part 2: delivery, failure, restart, deletion, config and budget

from app.companion.memory_v3.writers import WriterTimeoutError  # noqa: E402
from tests.unified_memory_fakes import Clock  # noqa: E402

TEA_AND_PREM = ("I like tea, call me Prem.", [
    claim("m1", "I like tea", "Likes tea", "preference"),
    claim("m1", "call me Prem", "Call the user Prem", "communication_rule",
          behaviour_field="address", behaviour_value="Prem")])


class Crash(BaseException):
    """Simulates the worker process dying mid-call: not an Exception, so nothing catches it."""


def _batch_id(c):
    with c.store.db() as db:
        return db.execute("SELECT id FROM batches").fetchone()["id"]


# ---- Part 2: invalid configuration is refused before anything is stored or sent

@pytest.mark.parametrize(("kwargs", "message_part"), [
    (dict(writer_mode="specialised", specialised_writers={SEM: MINI, EPI: MINI}), "exactly"),
    (dict(writer_mode="specialised", specialised_writers={SEM: MINI, EPI: MINI, PROC: MINI, "other": MINI}),
     "exactly"),
    (dict(writer_mode="specialised", specialised_writers={SEM: MINI, EPI: MINI, PROC: "  "}), "non-empty"),
    (dict(writer_mode="specialised", specialised_writers={SEM: MINI, EPI: MINI, PROC: None}), "non-empty"),
    (dict(writer_mode="specialised", writer_model=MINI,
          specialised_writers={SEM: MINI, EPI: MINI, PROC: MINI}), "must not set writer_model"),
    (dict(writer_mode="specialised"), "exactly"),
    (dict(writer_mode="single"), "needs writer_model"),
    (dict(writer_mode="single", writer_model=MINI, specialised_writers={SEM: MINI, EPI: MINI, PROC: MINI}),
     "must not set specialised_writers"),
    (dict(writer_mode="round_robin", writer_model=MINI), "Unknown writer mode"),
    (dict(writer_mode="single", writer_model=MINI, extraction_mode="weekly"), "Unknown extraction mode"),
])
def test_invalid_specialised_config_is_rejected(kwargs, message_part):
    with pytest.raises(ValueError, match=message_part):
        MemoryConfig("ninai", **kwargs)


def test_engine_name_must_be_one_the_code_knows():
    # The registered engine is "mem0_oss". The brief said "mem0"; that name is refused here.
    with pytest.raises(ValueError, match="Unsupported memory engine"):
        MemoryConfig("mem0", MINI)
