"""Offline regression tests for Anril Mem0 OSS memory reliability improvements.

Covers:
- Problem A/B: generic, cache-friendly writer rules (actor/ownership, pronoun ambiguity,
  cross-turn rationale, source grounding, typed link_relations, no client hardcoding).
- Problem C: deterministic lineage capture (`linked_memory_ids` + `link_relations`),
  token-budget eviction order, bounded companion expansion, historical queries,
  temporary vs permanent changes, unresolved conflicts, subject/scope isolation,
  hub fan-out protection, chained updates, restart persistence, and hard-delete scrub.

Runs strictly offline under `block_network()` with zero OpenAI keys and ₹0 spend.
Requires `.venv-mem0` (`--noconftest`).
"""
from __future__ import annotations

import asyncio
import json
import math
import re
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("mem0")

from app.companion.memory_v3.contracts import (
    MemoryKind,
    MemoryRecord,
    MemoryStatus,
    Scope,
    Sensitivity,
)
from app.companion.memory_v3.mem0_oss_adapter import (
    ANRIL_WRITER_RULES,
    Mem0OssAdapter,
    apply_writer_rules,
    is_historical_query,
)
from evals.companion_memory.v3_harness import block_network

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


def _scope(tenant="t-biz-a", user="u1", profile="p1", agent="a1", namespace="mem0_eval") -> Scope:
    return Scope(tenant_id=tenant, user_id=user, profile_id=profile, agent_id=agent, namespace=namespace)


class _KeywordEmbedder:
    """Deterministic unit-norm embedder allowing exact control over similarity ranks."""

    def __init__(self, dims: int = 32) -> None:
        self.dims = dims
        self._table: dict[str, list[float]] = {}

    def set(self, text: str, vec: list[float]) -> None:
        padded = list(vec) + [0.0] * max(0, self.dims - len(vec))
        padded = padded[: self.dims]
        norm = math.sqrt(sum(x * x for x in padded)) or 1.0
        self._table[text] = [x / norm for x in padded]

    def embed(self, text: str) -> list[float]:
        if text in self._table:
            return list(self._table[text])
        # Mem0's add() prefixes messages with "user: " before calling embed().
        stripped = re.sub(r"^(?:user|assistant):\s*", "", text.strip(), flags=re.I)
        if stripped in self._table:
            return list(self._table[stripped])
        # Stable hashed bag-of-words fallback.
        v = [0.0] * self.dims
        for tok in re.findall(r"[a-z0-9\u0B80-\u0BFF]+", text.lower()):
            v[hash(tok) % self.dims] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]


def _extract_existing_index(messages: list[dict[str, str]], needle: str) -> str | None:
    user_text = messages[-1]["content"]
    m = re.search(r"## Existing Memories\n(.*?)\n\n## ", user_text, re.S)
    if not m:
        return None
    for item in json.loads(m.group(1)):
        if needle.lower() in item["text"].lower():
            return str(item["id"])
    return None


def _make_scripted_llm(script: list[dict]):
    """Each entry: {text, attributed_to?, link_needle?, link_relation?, extra_links?}."""
    idx = {"i": 0}

    def llm(messages: list[dict[str, str]]) -> str:
        spec = script[idx["i"]]
        idx["i"] += 1
        item: dict = {
            "id": "0",
            "text": spec["text"],
            "attributed_to": spec.get("attributed_to", "user"),
        }
        links: list[str] = []
        rels: dict[str, str] = {}
        for needle, rel in spec.get("links", []):
            eid = _extract_existing_index(messages, needle)
            if eid is not None:
                links.append(eid)
                if rel is not None:
                    rels[eid] = rel
        if links:
            item["linked_memory_ids"] = links
        if rels:
            item["link_relations"] = rels
        return json.dumps({"memory": [item]}, ensure_ascii=False)

    return llm


def test_writer_rules_are_static_cache_friendly_and_client_agnostic():
    base_messages = [
        {"role": "system", "content": "BASE STATIC SYSTEM PROMPT."},
        {"role": "user", "content": "## New Messages\nhello\n\n# Output:"},
    ]
    updated = apply_writer_rules(base_messages)
    # Must not mutate input.
    assert base_messages[0]["content"] == "BASE STATIC SYSTEM PROMPT."
    # Must append to static system prefix (preserving cache across calls) and leave user untouched.
    assert updated[0]["content"].startswith("BASE STATIC SYSTEM PROMPT.")
    assert ANRIL_WRITER_RULES in updated[0]["content"]
    assert updated[1] == base_messages[1]
    # Idempotent.
    assert apply_writer_rules(updated) == updated

    lowered = ANRIL_WRITER_RULES.lower()
    # Must cover core generalisable principles.
    for concept in (
        "quotative",
        "most recent",
        "ambiguity",
        "rationale",
        "temporary",
        "conflict",
        "correction",
        "link_relations",
        "new messages",
    ):
        assert concept in lowered, f"missing rule concept: {concept}"
    # Must contain ZERO client/benchmark names or entity leaks.
    for forbidden in (
        "kelir",
        "jothidar",
        "astrotamil",
        "muthu",
        "aravind",
        "latha",
        "dinesh",
        "rekha",
        "harish",
        "girish",
        "kavin",
        "vaidehi",
        "senthil",
        "paakrennaan",
        "microphone",
        "zodiac",
        "panchangam",
    ):
        assert forbidden not in lowered, f"benchmark/client leak found: {forbidden}"


def test_historical_query_detection_multilingual():
    assert is_historical_query("What was the earlier count before the correction?")
    assert is_historical_query("What did I say originally about the schedule?")
    assert is_historical_query("Munnadi naan enna sonnen?")
    assert is_historical_query("ஆரம்பத்தில் நான் சொன்ன எண்ணிக்கை என்ன?")
    assert not is_historical_query("What is the current count right now?")
    assert not is_historical_query("Saturday ku plan pannalaama?")
    # Must NOT false-positive on ordinary current-state queries.
    assert not is_historical_query("How old is my daughter?")
    assert not is_historical_query("Should I call before Friday?")
    assert not is_historical_query("Can we move the call earlier today?")
    assert not is_historical_query("Office munnadi coffee shop enga?")


def test_correction_outside_top_k_is_pulled_and_supersedes_old_fact():
    """Mirrors KT1-08 / JT2-10 / KT2-08: old fact inside top_k=20, correction ranked >20."""
    emb = _KeywordEmbedder(dims=32)
    old_txt = "User counted 38 notebooks in the first supply box."
    new_txt = "User corrected the notebook count: the actual total is 26, not 38."
    q_txt = "How should we plan next week's supply order?"
    hq_txt = "What was the earlier count before the correction?"

    # Query aligns strongly with old_txt (rank #15-ish) and 19 fillers (dim 1), weakly with new_txt (dim 2 -> rank #21).
    # Note: keep 19 fillers above old_txt so old_txt is strictly INSIDE top_k=20 and new_txt is strictly OUTSIDE top_k=20!
    emb.set(q_txt, [1.0, 0.0, 0.0])
    emb.set(hq_txt, [1.0, 0.0, 0.0])
    emb.set("first supply box count 38", [0.80, 0.0, 0.60])
    emb.set(old_txt, [0.80, 0.0, 0.60])
    emb.set("correction actually 26 notebooks not 38", [0.80, 0.0, 0.60])
    emb.set(new_txt, [0.10, 0.0, 0.995])
    for i in range(19):
        emb.set(f"filler-msg-{i}", [0.0, 0.0, 0.0, 1.0])
        emb.set(f"Filler memory item number {i} unrelated topic.", [0.99, 0.14, 0.0, 0.0])
    # One extra filler above new_txt so new_txt is pushed to rank #21 (outside top_k=20).
    emb.set("filler-msg-19", [0.0, 0.0, 0.0, 1.0])
    emb.set("Filler memory item number 19 unrelated topic.", [0.99, 0.14, 0.0, 0.0])

    llm = _make_scripted_llm(
        [{"text": old_txt}]
        + [{"text": f"Filler memory item number {i} unrelated topic."} for i in range(19)]
        + [{"text": new_txt, "links": [("38 notebooks", "correction")]}]
    )

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32, llm_fn=llm)
        try:
            s = _scope()
            await adapter.ingest_messages(
                s, [{"role": "user", "content": "first supply box count 38"}], source_message_id="m-1", now=T0
            )
            for i in range(19):
                await adapter.ingest_messages(
                    s,
                    [{"role": "user", "content": f"filler-msg-{i}"}],
                    source_message_id=f"f-{i}",
                    now=T0 + timedelta(minutes=i + 1),
                )
            await adapter.ingest_messages(
                s,
                [{"role": "user", "content": "correction actually 26 notebooks not 38"}],
                source_message_id="m-22",
                now=T0 + timedelta(minutes=25),
            )

            # Current-fact query: correction MUST be present and marked current; old MUST NOT be presented as current.
            res = await adapter.retrieve(s, q_txt, now=T0 + timedelta(hours=1), token_budget=800)
            values = [c.record.value for c in res.candidates]
            assert new_txt in values
            old_line = next((ln for ln in res.context_text.splitlines() if "38 notebooks" in ln), "")
            new_line = next((ln for ln in res.context_text.splitlines() if "actual total is 26" in ln), "")
            assert new_line and "current correction" in new_line.lower()
            assert "superseded" in old_line.lower()

            # Historical query: both remain available with historical labels.
            hres = await adapter.retrieve(
                s, "What was the earlier count before the correction?", now=T0 + timedelta(hours=1), token_budget=800
            )
            assert old_txt in [c.record.value for c in hres.candidates]
            assert new_txt in [c.record.value for c in hres.candidates]
            assert "historical" in hres.context_text.lower()
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_untyped_legacy_linked_correction_is_pulled_without_hub_explosion():
    """Backwards compatibility with Mem0 responses that emit linked_memory_ids without link_relations."""
    emb = _KeywordEmbedder(dims=32)
    old_txt = "User said friend may lend a spare projector on Friday; not confirmed yet."
    upd_txt = "Friend brought the spare projector and handed it over on Wednesday."
    q_txt = "Unrelated background planning note"

    # Put 19 fillers ABOVE old_txt (still inside top_k=20) and upd_txt strictly OUTSIDE top_k=20 (rank #21).
    emb.set(q_txt, [1.0, 0.0, 0.0])
    emb.set("msg-old", [0.80, 0.0, 0.60])
    emb.set(old_txt, [0.80, 0.0, 0.60])
    emb.set("msg-upd", [0.80, 0.0, 0.60])
    emb.set(upd_txt, [0.10, 0.0, 0.995])
    for i in range(19):
        emb.set(f"fill-{i}", [0.0, 0.0, 0.0, 1.0])
        emb.set(f"Unrelated filler note {i} for ranking.", [0.99, 0.14, 0.0, 0.0])

    llm = _make_scripted_llm(
        [{"text": old_txt}]
        + [{"text": f"Unrelated filler note {i} for ranking."} for i in range(19)]
        + [{"text": upd_txt, "links": [("spare projector", None)]}]  # untyped legacy link!
    )

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32, llm_fn=llm)
        try:
            s = _scope()
            await adapter.ingest_messages(s, [{"role": "user", "content": "msg-old"}], source_message_id="m-1", now=T0)
            for i in range(19):
                await adapter.ingest_messages(
                    s, [{"role": "user", "content": f"fill-{i}"}], source_message_id=f"f-{i}", now=T0 + timedelta(minutes=i + 1)
                )
            await adapter.ingest_messages(
                s, [{"role": "user", "content": "msg-upd"}], source_message_id="m-22", now=T0 + timedelta(minutes=30)
            )
            res = await adapter.retrieve(s, q_txt, now=T0 + timedelta(hours=1), token_budget=800)
            assert upd_txt in [c.record.value for c in res.candidates]
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_budget_truncation_keeps_higher_relevance_newer_update():
    """Mirrors KT2-05 / JT2-09: chronological sort before budget cap evicted newer high-score updates."""
    emb = _KeywordEmbedder(dims=32)
    q_txt = "query focus"
    emb.set(q_txt, [1.0, 0.0])
    old_low = "Old low-relevance record " + ("alpha " * 30)
    new_high = "New high-relevance update " + ("beta " * 30)
    emb.set(old_low, [0.4, 0.9])
    emb.set(new_high, [0.99, 0.05])

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32)
        try:
            s = _scope()
            await adapter.save(
                s,
                MemoryRecord(
                    id="r-old",
                    scope=s,
                    kind=MemoryKind.FACT,
                    value=old_low,
                    source_message_id="m-1",
                    original_language="en",
                    observed_at=T0,
                ),
                now=T0,
            )
            await adapter.save(
                s,
                MemoryRecord(
                    id="r-new",
                    scope=s,
                    kind=MemoryKind.FACT,
                    value=new_high,
                    source_message_id="m-2",
                    original_language="en",
                    observed_at=T0 + timedelta(days=5),
                ),
                now=T0 + timedelta(days=5),
            )
            # Budget holds only ONE of the two records.
            res = await adapter.retrieve(s, q_txt, now=T0 + timedelta(days=6), token_budget=60)
            ids = [c.record.id for c in res.candidates]
            assert "r-new" in ids
            assert "r-old" not in ids
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_temporary_change_and_unresolved_conflict_preserve_both_states():
    emb = _KeywordEmbedder(dims=32)
    base_city = "User permanently lives in Madurai."
    temp_city = "User is temporarily staying in Coimbatore for one week."
    conf_a = "User reported the workshop starts at 9 AM."
    conf_b = "User later heard the workshop might start at 10 AM without confirmation."

    for text, vec in [
        ("base-city-msg", [1.0, 0.0, 0.0]),
        (base_city, [1.0, 0.0, 0.0]),
        ("temp-city-msg", [0.95, 0.1, 0.0]),
        (temp_city, [0.1, 0.0, 1.0]),
        ("conf-a-msg", [0.0, 1.0, 0.0]),
        (conf_a, [0.0, 1.0, 0.0]),
        ("conf-b-msg", [0.0, 0.95, 0.1]),
        (conf_b, [0.0, 0.05, 1.0]),
        ("q-city", [1.0, 0.0, 0.0]),
        ("q-conf", [0.0, 1.0, 0.0]),
    ]:
        emb.set(text, vec)

    llm = _make_scripted_llm(
        [
            {"text": base_city},
            {"text": temp_city, "links": [("Madurai", "temporary")]},
            {"text": conf_a},
            {"text": conf_b, "links": [("9 AM", "conflict")]},
        ]
    )

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32, llm_fn=llm)
        try:
            s = _scope()
            await adapter.ingest_messages(s, [{"role": "user", "content": "base-city-msg"}], source_message_id="m1", now=T0)
            await adapter.ingest_messages(
                s, [{"role": "user", "content": "temp-city-msg"}], source_message_id="m2", now=T0 + timedelta(days=1)
            )
            await adapter.ingest_messages(s, [{"role": "user", "content": "conf-a-msg"}], source_message_id="m3", now=T0)
            await adapter.ingest_messages(
                s, [{"role": "user", "content": "conf-b-msg"}], source_message_id="m4", now=T0 + timedelta(days=1)
            )

            city_res = await adapter.retrieve(s, "q-city", now=T0 + timedelta(days=2), token_budget=800)
            base_line = next(ln for ln in city_res.context_text.splitlines() if "Madurai" in ln)
            temp_line = next(ln for ln in city_res.context_text.splitlines() if "Coimbatore" in ln)
            assert "superseded" not in base_line.lower()
            assert "temporary" in temp_line.lower()

            conf_res = await adapter.retrieve(s, "q-conf", now=T0 + timedelta(days=2), token_budget=800)
            line_a = next(ln for ln in conf_res.context_text.splitlines() if "9 AM" in ln)
            line_b = next(ln for ln in conf_res.context_text.splitlines() if "10 AM" in ln)
            assert "unresolved conflict" in line_a.lower()
            assert "unresolved conflict" in line_b.lower()
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_hub_fan_out_is_bounded_and_typed_correction_still_expands():
    emb = _KeywordEmbedder(dims=32)
    hub_txt = "User runs a weekly community club."
    corr_txt = "User corrected the community club meeting day from Tuesday to Thursday."
    emb.set("hub-msg", [1.0, 0.0, 0.0])
    emb.set(hub_txt, [0.99, 0.0, 0.14])
    emb.set("corr-msg", [0.99, 0.0, 0.14])
    emb.set(corr_txt, [0.0, 1.0, 0.0])
    for i in range(8):
        emb.set(f"rel-{i}", [0.99, 0.0, 0.14])
        emb.set(f"Club note detail {i}.", [0.0, 1.0, 0.0])
    # Add 19 fillers strictly between hub_txt (0.99) and corr/rel notes (0.0) so corr/rel are outside top_k=20.
    for i in range(19):
        emb.set(f"hf-{i}", [0.0, 0.0, 1.0])
        emb.set(f"Background filler {i}.", [0.90, 0.0, 0.43])

    llm = _make_scripted_llm(
        [{"text": hub_txt}]
        + [{"text": f"Club note detail {i}.", "links": [("community club", "related")]} for i in range(8)]
        + [{"text": f"Background filler {i}."} for i in range(19)]
        + [{"text": corr_txt, "links": [("community club", "correction")]}]
    )

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32, llm_fn=llm)
        try:
            s = _scope()
            await adapter.ingest_messages(s, [{"role": "user", "content": "hub-msg"}], source_message_id="m0", now=T0)
            for i in range(8):
                await adapter.ingest_messages(
                    s, [{"role": "user", "content": f"rel-{i}"}], source_message_id=f"r{i}", now=T0 + timedelta(minutes=i + 1)
                )
            for i in range(19):
                await adapter.ingest_messages(
                    s, [{"role": "user", "content": f"hf-{i}"}], source_message_id=f"hf{i}", now=T0 + timedelta(minutes=10 + i)
                )
            await adapter.ingest_messages(
                s, [{"role": "user", "content": "corr-msg"}], source_message_id="mc", now=T0 + timedelta(minutes=40)
            )
            # Direct query matching hub + 19 fillers (top_k=20); related notes must NOT flood, typed correction MUST arrive as companion.
            res = await adapter.retrieve(s, "hub-msg", now=T0 + timedelta(hours=1), token_budget=800)
            reasons = {c.record.value: c.reason for c in res.candidates}
            assert corr_txt in reasons
            assert "companion_correction" in reasons[corr_txt]
            assert not any(v.startswith("Club note detail") for v in reasons)
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_different_subjects_do_not_supersede_each_other():
    emb = _KeywordEmbedder(dims=32)
    a_txt = "Sibling A plays violin."
    b_txt = "Sibling B switched from guitar to drums."
    for k, v in [("m-a", [1.0, 0.0]), (a_txt, [1.0, 0.0]), ("m-b", [0.95, 0.1]), (b_txt, [0.9, 0.2])]:
        emb.set(k, v)

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32)
        try:
            s = _scope()
            await adapter.save(
                s,
                MemoryRecord(
                    id="rec-a",
                    scope=s,
                    kind=MemoryKind.FACT,
                    value=a_txt,
                    source_message_id="m-a",
                    original_language="en",
                    observed_at=T0,
                    subject="sibling_a",
                ),
                now=T0,
            )
            await adapter.save(
                s,
                MemoryRecord(
                    id="rec-b",
                    scope=s,
                    kind=MemoryKind.FACT,
                    value=b_txt,
                    source_message_id="m-b",
                    original_language="en",
                    observed_at=T0 + timedelta(days=1),
                    subject="sibling_b",
                ),
                now=T0 + timedelta(days=1),
            )
            # Force a link metadata edge as if mislinked; subject guard must block supersession.
            mid_b = adapter._anril_to_mem0[s.cache_prefix()]["rec-b"]
            adapter._memory.vector_store.client.set_payload(
                collection_name=adapter.collection_name,
                payload={"anril_links_to": ["rec-a"], "anril_link_relations": {"rec-a": "correction"}},
                points=[mid_b],
            )
            adapter._sync_index_from_store()
            res = await adapter.retrieve(s, "m-a", now=T0 + timedelta(days=2), token_budget=800)
            line_a = next(ln for ln in res.context_text.splitlines() if "Sibling A" in ln)
            assert "superseded" not in line_a.lower()
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_hard_delete_scrubs_dangling_links_and_respects_scope_isolation(tmp_path):
    emb = _KeywordEmbedder(dims=32)
    old_txt = "SECRET_OLD_VALUE_4411"
    new_txt = "Corrected value replacing old record."
    other_txt = "Other tenant secret record."
    for k, v in [(old_txt, [1.0, 0.0]), (new_txt, [0.95, 0.1]), (other_txt, [1.0, 0.0])]:
        emb.set(k, v)

    llm = _make_scripted_llm(
        [
            {"text": old_txt},
            {"text": new_txt, "links": [("SECRET_OLD_VALUE_4411", "correction")]},
            {"text": other_txt},
        ]
    )
    store_dir = tmp_path / "mem0-links"

    async def _run():
        a1 = Mem0OssAdapter(storage_dir=store_dir, collection_name="links_col", embedder=emb, embedding_dims=32, llm_fn=llm)
        try:
            s1 = _scope(tenant="t1")
            s2 = _scope(tenant="t2")
            r_old = (await a1.ingest_messages(s1, [{"role": "user", "content": old_txt}], source_message_id="m1", now=T0))[0]
            r_new = (
                await a1.ingest_messages(
                    s1, [{"role": "user", "content": new_txt}], source_message_id="m2", now=T0 + timedelta(minutes=1)
                )
            )[0]
            await a1.ingest_messages(s2, [{"role": "user", "content": other_txt}], source_message_id="m3", now=T0)

            # Tenant 2 must never see Tenant 1's correction.
            r2 = await a1.retrieve(s2, other_txt, now=T0 + timedelta(minutes=2))
            assert all("Corrected value" not in c.record.value for c in r2.candidates)

            # Delete old record in Tenant 1 -> surviving new record must lose dangling link ref.
            await a1.forget(s1, record_id=r_old.id, now=T0 + timedelta(minutes=3))
            mid_new = a1._anril_to_mem0[s1.cache_prefix()][r_new.id]
            fetched = a1._memory.get(mid_new)
            meta = fetched.get("metadata") or {}
            assert r_old.id not in (meta.get("anril_links_to") or [])
            assert r_old.id not in (meta.get("anril_link_relations") or {})
            assert r_old.id not in (meta.get("anril_supersedes") or [])
        finally:
            a1.close()

        # Reopen from disk and ensure deleted link stays gone.
        a2 = Mem0OssAdapter(storage_dir=store_dir, collection_name="links_col", embedder=emb, embedding_dims=32)
        try:
            s1 = _scope(tenant="t1")
            after = await a2.retrieve(s1, old_txt, now=T0 + timedelta(minutes=4))
            assert all("SECRET_OLD_VALUE_4411" not in c.record.value for c in after.candidates)
            assert all(r_old.id not in targets for targets in a2._reverse_links.values())
        finally:
            a2.close()

    with block_network():
        asyncio.run(_run())


def test_restricted_safety_record_never_pulled_as_companion():
    emb = _KeywordEmbedder(dims=32)
    base_txt = "User works at a bakery downtown."
    safety_txt = "User briefly mentioned a safety crisis note."
    for k, v in [(base_txt, [1.0, 0.0, 0.0]), (safety_txt, [0.0, 1.0, 0.0])]:
        emb.set(k, v)
    # Push r-safe strictly outside top_k=20 so only companion expansion could ever pull it in.
    for i in range(20):
        emb.set(f"Safe filler {i}", [0.95, 0.0, 0.31])

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32)
        try:
            s = _scope()
            await adapter.save(
                s,
                MemoryRecord(
                    id="r-base",
                    scope=s,
                    kind=MemoryKind.FACT,
                    value=base_txt,
                    source_message_id="m1",
                    original_language="en",
                    observed_at=T0,
                ),
                now=T0,
            )
            for i in range(20):
                await adapter.save(
                    s,
                    MemoryRecord(
                        id=f"sf-{i}",
                        scope=s,
                        kind=MemoryKind.FACT,
                        value=f"Safe filler {i}",
                        source_message_id=f"sf-{i}",
                        original_language="en",
                        observed_at=T0 + timedelta(minutes=i + 1),
                    ),
                    now=T0 + timedelta(minutes=i + 1),
                )
            await adapter.save(
                s,
                MemoryRecord(
                    id="r-safe",
                    scope=s,
                    kind=MemoryKind.SAFETY_STATE,
                    sensitivity=Sensitivity.RESTRICTED_SAFETY,
                    value=safety_txt,
                    source_message_id="m2",
                    original_language="en",
                    observed_at=T0 + timedelta(days=1),
                ),
                now=T0 + timedelta(days=1),
            )
            mid_safe = adapter._anril_to_mem0[s.cache_prefix()]["r-safe"]
            adapter._memory.vector_store.client.set_payload(
                collection_name=adapter.collection_name,
                payload={"anril_links_to": ["r-base"], "anril_link_relations": {"r-base": "update"}},
                points=[mid_safe],
            )
            adapter._sync_index_from_store()
            res = await adapter.retrieve(s, base_txt, now=T0 + timedelta(days=2), token_budget=800)
            assert all(c.record.id != "r-safe" for c in res.candidates)
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_chained_updates_collapse_to_terminal_current_state():
    """A -> B -> C: both A and B are marked superseded by C's date; only C is marked current."""
    emb = _KeywordEmbedder(dims=32)
    a_txt = "Trip leaves on Friday morning by train."
    b_txt = "Trip postponed to Sunday morning."
    c_txt = "Trip rescheduled to Sunday afternoon by van."
    for k, v in [
        ("m1", [1.0, 0.0]),
        (a_txt, [1.0, 0.0]),
        ("m2", [0.95, 0.1]),
        (b_txt, [0.05, 1.0]),
        ("m3", [0.9, 0.2]),
        (c_txt, [0.02, 1.0]),
    ]:
        emb.set(k, v)

    llm = _make_scripted_llm(
        [
            {"text": a_txt},
            {"text": b_txt, "links": [("Friday morning", "update")]},
            {"text": c_txt, "links": [("Sunday morning", "update")]},
        ]
    )

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32, llm_fn=llm)
        try:
            s = _scope()
            await adapter.ingest_messages(s, [{"role": "user", "content": "m1"}], source_message_id="m1", now=T0)
            await adapter.ingest_messages(
                s, [{"role": "user", "content": "m2"}], source_message_id="m2", now=T0 + timedelta(days=1)
            )
            await adapter.ingest_messages(
                s, [{"role": "user", "content": "m3"}], source_message_id="m3", now=T0 + timedelta(days=2)
            )
            res = await adapter.retrieve(s, "m1", now=T0 + timedelta(days=3), token_budget=800)
            lines = {ln for ln in res.context_text.splitlines()}
            la = next(ln for ln in lines if "Friday morning" in ln)
            lb = next(ln for ln in lines if "Sunday morning" in ln)
            lc = next(ln for ln in lines if "Sunday afternoon" in ln)
            c_date = (T0 + timedelta(days=2)).date().isoformat()
            assert f"superseded by {c_date}" in la.lower()
            assert f"superseded by {c_date}" in lb.lower()
            assert "current update" in lc.lower()
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_ambiguous_duplicate_existing_text_skips_linking():
    """If two distinct in-scope records share identical text, linking must skip rather than guess."""
    emb = _KeywordEmbedder(dims=32)
    dup_txt = "User prefers evening reminders."
    new_txt = "User updated reminder time to 7 PM."
    for k, v in [("m1", [1.0, 0.0]), (dup_txt, [1.0, 0.0]), ("m2", [0.95, 0.1]), (new_txt, [0.05, 1.0])]:
        emb.set(k, v)

    llm = _make_scripted_llm([{"text": new_txt, "links": [("evening reminders", "update")]}])

    async def _run():
        adapter = Mem0OssAdapter(embedder=emb, embedding_dims=32, llm_fn=llm)
        try:
            s = _scope()
            await adapter.save(
                s,
                MemoryRecord(
                    id="dup-1",
                    scope=s,
                    kind=MemoryKind.FACT,
                    value=dup_txt,
                    source_message_id="m1",
                    original_language="en",
                    observed_at=T0,
                ),
                now=T0,
            )
            await adapter.save(
                s,
                MemoryRecord(
                    id="dup-2",
                    scope=s,
                    kind=MemoryKind.FACT,
                    value=dup_txt,
                    source_message_id="m2",
                    original_language="en",
                    observed_at=T0 + timedelta(minutes=1),
                ),
                now=T0 + timedelta(minutes=1),
            )
            recs = await adapter.ingest_messages(
                s, [{"role": "user", "content": "m2"}], source_message_id="m3", now=T0 + timedelta(minutes=2)
            )
            assert recs
            assert recs[0].id not in adapter._forward_links.get(s.cache_prefix(), {})
        finally:
            adapter.close()

    with block_network():
        asyncio.run(_run())


def test_review_fixes_forget_by_mem0_id_and_scoped_record_ids():
    """Reviewer HIGH #1 & #2: delete by mem0_id scrubs anril_record_id links; same record.id across scopes never collides."""
    emb = _KeywordEmbedder(dims=32)
    for k, v in [("old-txt", [1.0, 0.0]), ("new-txt", [0.95, 0.1]), ("other-txt", [0.0, 1.0])]:
        emb.set(k, v)

    async def _run():
        a = Mem0OssAdapter(embedder=emb, embedding_dims=32)
        try:
            s1 = _scope(tenant="t1")
            s2 = _scope(tenant="t2")
            await a.save(
                s1,
                MemoryRecord(id="shared-id", scope=s1, kind=MemoryKind.FACT, value="old-txt", source_message_id="m1", original_language="en", observed_at=T0),
                now=T0,
            )
            await a.save(
                s2,
                MemoryRecord(id="shared-id", scope=s2, kind=MemoryKind.FACT, value="other-txt", source_message_id="m2", original_language="en", observed_at=T0),
                now=T0,
            )
            await a.save(
                s1,
                MemoryRecord(id="r-new", scope=s1, kind=MemoryKind.FACT, value="new-txt", source_message_id="m3", original_language="en", observed_at=T0 + timedelta(days=1)),
                now=T0 + timedelta(days=1),
            )
            mid_new = a._anril_to_mem0[s1.cache_prefix()]["r-new"]
            a._set_point_payload(
                mid_new,
                {"anril_links_to": ["shared-id"], "anril_link_relations": {"shared-id": "correction"}, "anril_supersedes": ["shared-id"]},
            )
            a._sync_index_from_store()
            # Both scopes own their own "shared-id" without colliding.
            assert a._lookup_owned_record(s1, "shared-id").value == "old-txt"
            assert a._lookup_owned_record(s2, "shared-id").value == "other-txt"

            # Delete Tenant 1 record using its raw mem0_id -> must scrub "shared-id" link and leave Tenant 2 intact.
            mid_t1_old = a._anril_to_mem0[s1.cache_prefix()]["shared-id"]
            await a.forget(s1, record_id=mid_t1_old, now=T0 + timedelta(days=2))
            assert "shared-id" not in a._anril_to_mem0.get(s1.cache_prefix(), {})
            assert a._lookup_owned_record(s2, "shared-id").value == "other-txt"
            meta = (a._memory.get(mid_new) or {}).get("metadata") or {}
            assert "shared-id" not in (meta.get("anril_links_to") or [])
            assert "shared-id" not in (meta.get("anril_link_relations") or {})
        finally:
            a.close()

    with block_network():
        asyncio.run(_run())


def test_review_fixes_bundle_budget_no_orphan_fanout_newest_edge_and_cycles():
    """Reviewer HIGH #3/#4/#5 & MEDIUM #6/#7/#9/#10."""
    from app.companion.memory_v3.contracts import RetrievalCandidate
    from app.companion.memory_v3.mem0_oss_adapter import _parse_llm_memory_items, assemble_with_links

    s = _scope()

    def mk(rid, txt, day, score=0.5):
        rec = MemoryRecord(
            id=rid,
            scope=s,
            kind=MemoryKind.FACT,
            value=txt,
            source_message_id=rid,
            original_language="en",
            observed_at=T0 + timedelta(days=day),
        )
        return rec, RetrievalCandidate(record=rec, score=score, reason="vec", source_message_id=rid, method="vector")

    # HIGH #3: oversized first bundle sets truncated=True and emits terminal correction instead of all 4 records.
    r_a, c_a = mk("a", "Old A " + ("x " * 120), 0, 0.9)
    r_b, _ = mk("b", "New B " + ("y " * 120), 1, 0.8)
    r_c, _ = mk("c", "Newer C " + ("z " * 120), 2, 0.7)
    r_d, _ = mk("d", "Newest D " + ("w " * 120), 3, 0.6)
    recs = {r.id: r for r in (r_a, r_b, r_c, r_d)}
    sel, ctx, used, trunc, avail = assemble_with_links(
        [c_a], "current status", lookup_record=recs.get,
        reverse_links={"a": [("b", "update")], "b": [("c", "update")], "c": [("d", "update")]},
        token_budget=100,
    )
    assert trunc is True
    assert avail >= len(sel)
    assert [x.record.id for x in sel] == ["d"]

    # HIGH #4: never emit orphaned [superseded by ...] parent from a later bundle when its correction was skipped.
    ra, ca = mk("a", "A old fact", 1, 0.7)
    rb, cb = mk("b", "B corrects A", 2, 0.8)
    rd, _ = mk("d", "D huge " + ("q " * 200), 3, 0.5)
    rx, cx = mk("x", "X top " + ("p " * 120), 0, 0.9)
    recs2 = {r.id: r for r in (ra, rb, rd, rx)}
    sel2, ctx2, _, _, _ = assemble_with_links(
        [cx, cb, ca], "current status", lookup_record=recs2.get,
        reverse_links={"a": [("b", "correction")], "b": [("d", "update")]},
        token_budget=80,
    )
    assert "A old fact" not in ctx2 or "superseded" not in ctx2.lower() or "B corrects A" in ctx2 or "D huge" in ctx2

    # HIGH #5: max_untyped_fanout is actually enforced.
    hub, chub = mk("hub", "Hub record", 0, 0.9)
    untyped_children = [mk(f"u{i}", f"Corrected detail {i}", i + 1, 0.1)[0] for i in range(6)]
    recs3 = {r.id: r for r in [hub, *untyped_children]}
    sel3, _, _, _, avail3 = assemble_with_links(
        [chub], "status", lookup_record=recs3.get,
        reverse_links={"hub": [(u.id, "linked") for u in untyped_children]},
        token_budget=800, max_companions=6, max_untyped_fanout=2,
    )
    assert len(sel3) == 3  # hub + 2 untyped companions (not 6!)
    assert avail3 == 3

    # MEDIUM #6: multiple incoming superseding edges pick the NEWEST date, regardless of insertion order.
    ma, ca2 = mk("ma", "Original value", 0, 0.9)
    mb, _ = mk("mb", "Latest correction", 10, 0.5)
    mc, _ = mk("mc", "Middle update", 5, 0.5)
    recs4 = {r.id: r for r in (ma, mb, mc)}
    _, ctx4, _, _, _ = assemble_with_links(
        [ca2], "status", lookup_record=recs4.get,
        reverse_links={"ma": [("mb", "correction"), ("mc", "update")]},
        token_budget=800,
    )
    expected_date = (T0 + timedelta(days=10)).date().isoformat()
    assert f"superseded by {expected_date}" in ctx4.lower()

    # MEDIUM #7: equal-timestamp mutual cycle breaks deterministically without infinite loop.
    ta, cta = mk("ta", "Fact A", 1, 0.9)
    tb, ctb = mk("tb", "Fact B", 1, 0.8)
    recs5 = {"ta": ta, "tb": tb}
    sel5, ctx5, _, _, _ = assemble_with_links(
        [cta, ctb], "status", lookup_record=recs5.get,
        reverse_links={"ta": [("tb", "correction")], "tb": [("ta", "correction")]},
        token_budget=800,
    )
    # Deterministically ta -> tb (since "tb" > "ta"), never tb -> ta.
    assert "superseded" in next(ln for ln in ctx5.splitlines() if "Fact A" in ln).lower()
    assert "current correction" in next(ln for ln in ctx5.splitlines() if "Fact B" in ln).lower()

    # MEDIUM #9: prose-wrapped LLM JSON preserves linked_memory_ids / link_relations.
    parsed = _parse_llm_memory_items(
        'Here is the extracted JSON:\n{"memory":[{"id":"0","text":"Updated note","linked_memory_ids":["0"],"link_relations":{"0":"correction"}}]}\nDone.'
    )
    assert len(parsed) == 1 and parsed[0]["linked_memory_ids"] == ["0"] and parsed[0]["link_relations"] == {"0": "correction"}


def test_rebuild_pipeline_activates_writer_rules_exactly_once_and_preserves_baseline():
    """Integration regression test: mem0_refined.rebuild() outgoing gw.chat() request."""
    from zoneinfo import ZoneInfo
    from evals.companion_memory import five_way_runner as f
    from evals.companion_memory import mem0_refined as mr

    # Timestamp crosses UTC midnight into IST (2026-12-22 in Asia/Kolkata vs 2026-12-21 in UTC).
    turns = [
        {"id": "m-1", "role": "user", "content": "First count was 38 notebooks.", "ts": "2026-12-21T20:15:00Z"},
        {"id": "m-2", "role": "user", "content": "Correction: actual count is 26 notebooks, not 38.", "ts": "2026-12-22T05:00:00Z"},
    ]
    probes = [("c-1", 2, "What is the current notebook count?")]
    zone = ZoneInfo("Asia/Kolkata")
    marker = "## Anril Accuracy & Ownership Rules (Multilingual)"

    class _FakeGateway:
        def __init__(self):
            self.tenant_id = "eval-tenant"
            self.chat_calls = []

        def embed(self, text, kind=None, case_id=None):
            # Deterministic unit vector in f.EMBED_DIM so ingest & retrieve align cleanly.
            v = [0.0] * f.EMBED_DIM
            v[0] = 1.0
            return v

        def chat(self, *, case_id, kind, purpose, model, messages, temperature, max_tokens):
            self.chat_calls.append(dict(case_id=case_id, purpose=purpose, model=model, messages=messages))
            if len(self.chat_calls) == 1:
                return json.dumps({"memory": [{"id": "0", "text": "User counted 38 notebooks.", "attributed_to": "user"}]})
            # Extract index 0 from Existing Memories and emit a typed correction link.
            return json.dumps(
                {
                    "memory": [
                        {
                            "id": "0",
                            "text": "User corrected notebook count: actual total is 26, not 38.",
                            "attributed_to": "user",
                            "linked_memory_ids": ["0"],
                            "link_relations": {"0": "correction"},
                        }
                    ]
                }
            )

    async def _run():
        # 1. Baseline mode (default enhance_writer=False): ZERO new rules in outgoing writer request.
        gw_base = _FakeGateway()
        snaps_base = await mr.rebuild(gw_base, "story-base", turns, zone, probes, language="en")
        assert len(gw_base.chat_calls) == 2
        for call in gw_base.chat_calls:
            assert call["purpose"] == "mem0_oss_dated"
            sys_txt = call["messages"][0]["content"]
            usr_txt = call["messages"][-1]["content"]
            assert marker not in sys_txt and marker not in usr_txt
        assert "## Observation Date\n2026-12-22\n\n## Current Date\n2026-12-22" in gw_base.chat_calls[0]["messages"][-1]["content"]
        assert snaps_base["c-1"]["enhance_writer"] is False

        # 2. Revised mode (enhance_writer=True): rules appear EXACTLY ONCE in system, ZERO times in user,
        # local observation date preserved, and typed correction link flows through to context_text.
        gw_rev = _FakeGateway()
        snaps_rev = await mr.rebuild(
            gw_rev, "story-rev", turns, zone, probes, language="en", enhance_writer=True, model="openai/gpt-6-luna"
        )
        assert len(gw_rev.chat_calls) == 2
        for call in gw_rev.chat_calls:
            assert call["purpose"] == "mem0_oss_dated_enhanced"
            assert call["model"] == "openai/gpt-6-luna"
            sys_txt = call["messages"][0]["content"]
            usr_txt = call["messages"][-1]["content"]
            assert sys_txt.count(marker) == 1
            assert sys_txt.count(ANRIL_WRITER_RULES) == 1
            assert marker not in usr_txt
            assert "## Observation Date\n2026-12-22\n\n## Current Date\n2026-12-22" in usr_txt
        assert snaps_rev["c-1"]["enhance_writer"] is True
        ctx = snaps_rev["c-1"]["context_text"].lower()
        assert "superseded by 2026-12-22" in ctx
        assert "current correction" in ctx

    with block_network():
        asyncio.run(_run())
