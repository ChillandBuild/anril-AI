"""A person's "forget" removes the matching card fact and keeps the rest.
Ported on feat/mem0-production from test_card_v2_forget_owner.py::test_a_persons_forget_still_removes_a_card_fact
(that file tested Card V2 too and stays on feat/ninai). Example: person Karthik ("k1"), card character Leo."""
import asyncio

import pytest

from app.companion import memory_embed, memory_forget, store
from tests.fake_supabase import FakeSupabase

T = "t1"
SUGAR = "Mother has sugar"


@pytest.fixture
def env(monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(store, "get_supabase", lambda: fake)
    leo = fake.add("companions", tenant_id=T, name="Leo", status="live", privacy_mode="A",
                   memory_level=2, memory_engine="card")
    karthik = fake.add("companion_end_users", tenant_id=T, external_user_id="k1")

    def fact(text, tenant=T):
        return fake.add("companion_memory_facts", tenant_id=tenant, companion_id=leo["id"],
                        end_user_id=karthik["id"], section="people", status="active", text=text, engine="card")
    return type("Env", (), {"db": fake, "leo": leo, "karthik": karthik, "fact": staticmethod(fact)})


@pytest.fixture
def forget_llm(monkeypatch):
    """Embedding and search find nothing; the AI confirms every candidate that mentions sugar."""
    async def embed(items, kind, tenant_id):
        return [None for _ in items]

    async def no_chunks(*a, **k):
        return []

    async def llm(messages, **kw):
        body = messages[1]["content"]
        refs = [line.split()[0] for line in body.splitlines()
                if line[:1] == "c" and line[1:2].isdigit() and "sugar" in line.lower()]
        return '{"remove": %s}' % str(refs).replace("'", '"')
    monkeypatch.setattr(memory_embed, "embed", embed)
    monkeypatch.setattr(store, "match_chunks", no_chunks)
    monkeypatch.setattr(memory_forget.ai_reply, "_llm_chat", llm)


def test_a_persons_forget_removes_a_card_fact_and_keeps_the_rest(env, forget_llm):
    env.fact(SUGAR)
    keep = env.fact("Likes tea")
    other_tenant = env.fact(SUGAR, tenant="t2")
    removed = asyncio.run(memory_forget._remove_pieces(T, [str(env.leo["id"])], env.karthik["id"], ["sugar"]))
    assert removed == 1
    assert sorted(r["id"] for r in env.db.rows("companion_memory_facts")) == sorted([keep["id"], other_tenant["id"]])
