"""Situations service: paste parser, Tamil-safe keyword match, semantic match, prompt block.
No network and no live database: a fake db, a stubbed match_situations RPC, patched embed functions."""
import asyncio

import pytest

from app.services import business_lines as bl
from app.services import embeddings
from app.services import situations as sit
from fake_supabase import FakeSupabase

T = "tenant-1"
LINE_A = "11111111-1111-1111-1111-111111111111"
LINE_B = "22222222-2222-2222-2222-222222222222"

SPEC_EXAMPLE = """WHEN: Customer says "just tell me" or "stop asking"
DO: Say sorry once, answer in one line, then ask for a day for the demo call.

WHEN: Customer asks if they are talking to a bot
DO: Yes, I'm Anril AI's assistant. Our team is also available Mon–Sat, 10 to 6.
"""


def run(coro):
    return asyncio.run(coro)


# ---------- parser ----------

def test_parse_two_blocks():
    r = sit.parse_paste(SPEC_EXAMPLE)
    assert len(r.cards) == 2 and r.problems == []
    assert r.cards[0]["when"] == 'Customer says "just tell me" or "stop asking"'
    assert r.cards[1]["do"].startswith("Yes, I'm Anril AI's assistant.")


def test_parse_messy():
    text = (
        "when: Customer asks for the price\r\n"
        "DO: Say the team shares pricing on a call.\r\n"
        "\r\n"
        "- WHEN: Customer says “stop”\r\n"
        "- DO: Say sorry once.\r\n"
        "  Then stop asking.\r\n"
        "\r\n\r\n"
        "• When: Customer says hello\r\n"
        "• Do: Greet them back\r\n"
    )
    r = sit.parse_paste(text)
    assert r.problems == []
    assert len(r.cards) == 3
    assert r.cards[0]["when"] == "Customer asks for the price"
    assert r.cards[1]["do"] == "Say sorry once. Then stop asking."
    assert "“" not in r.cards[1]["when"] and '"stop"' in r.cards[1]["when"]


def test_parse_missing_do():
    r = sit.parse_paste("WHEN: Customer asks for a discount")
    assert r.cards == []
    assert len(r.problems) == 1
    assert r.problems[0]["error"] == "This block has no DO: line."
    assert r.problems[0]["block"] == 1
    assert "discount" in r.problems[0]["text"]


def test_parse_missing_when():
    r = sit.parse_paste("DO: Say hello")
    assert r.cards == [] and r.problems[0]["error"] == "This block has no WHEN: line."


def test_parse_too_long():
    r = sit.parse_paste("WHEN: " + "a" * 161 + "\nDO: ok")
    assert r.cards == []
    assert r.problems[0]["error"] == "WHEN is 161 characters; the most is 160."
    r = sit.parse_paste("WHEN: ok\nDO: " + "b" * 801)
    assert r.problems[0]["error"] == "DO is 801 characters; the most is 800."
    ok = sit.parse_paste("WHEN: " + "a" * 160 + "\nDO: " + "b" * 800)
    assert len(ok.cards) == 1 and ok.problems == []


def test_parse_good_and_bad_blocks_together():
    r = sit.parse_paste("WHEN: a thing\nDO: x\n\nWHEN: no do here\n\nWHEN: b thing\nDO: y")
    assert [c["when"] for c in r.cards] == ["a thing", "b thing"]
    assert [p["block"] for p in r.problems] == [2]


def test_parse_bold_labels_and_missing_blank_line():
    r = sit.parse_paste("**WHEN:** Customer is angry\n**DO:** Apologise\nWHEN: Customer says bye\nDO: Say bye")
    assert r.problems == [] and len(r.cards) == 2
    assert r.cards[0]["when"] == "Customer is angry"


def test_parse_empty_and_stray_text():
    assert sit.parse_paste("").cards == [] and sit.parse_paste("  \n\n").problems == []
    r = sit.parse_paste("Here are your situations:")
    assert r.cards == [] and len(r.problems) == 1


# ---------- tokens / keyword score ----------

def test_tokens_tamil():
    assert sit.tokens("விலை என்ன சொல்லுங்க") == ["விலை", "என்ன", "சொல்லுங்க"]


def test_tokens_punctuation_and_case():
    assert sit.tokens("Price, SOLLUNGA! a (just) tell-me?") == ["price", "sollunga", "just", "tell", "me"]


def test_keyword_score_tamil():
    assert sit.keyword_score("விலை என்ன", "விலை என்ன சொல்லுங்க") >= 0.99


def test_keyword_score_partial_and_empty():
    assert sit.keyword_score("just tell me", "price sollunga, just tell me") == 1.0
    assert sit.keyword_score("just tell me", "tell") == pytest.approx(1 / 3)
    assert sit.keyword_score("", "anything") == 0.0
    assert sit.keyword_score("a b", "anything") == 0.0   # one-character tokens are dropped


def test_keyword_score_ignores_when_framing_words():
    # The spec's own example: "Customer", "says" and "or" frame the WHEN and are not counted.
    score = sit.keyword_score("Customer says just tell me or stop asking", "price sollunga, just tell me")
    assert score == pytest.approx(3 / 5)
    assert score >= sit.KEYWORD_CUTOFF
    # A WHEN made only of framing words still scores on them rather than on nothing.
    assert sit.keyword_score("someone asks", "someone asks") == 1.0


def test_keyword_score_tamil_suffix_variants():
    assert sit.keyword_score("விலை", "விலையை சொல்லுங்க") == 1.0            # stem + case ending
    assert sit.keyword_score("தமிழில் பேசும்", "தமிழ் பேசும் ஆள்") == 1.0    # pulli before the ending
    assert sit.keyword_score("பொருத்தம்", "பொருள் வேண்டும்") == 0.0        # shares 4 letters, different word
    assert sit.keyword_score("ஆப்", "ஆப்பிள்") == 0.0                      # stem too short to trust
    assert sit.keyword_score("app", "apply now") == 0.0                    # Latin words match whole only


def test_keyword_score_tamil_known_limits():
    # Pins today's behaviour of the prefix rule (see _same_word); change these only on purpose.
    assert sit.keyword_score("வேலை", "வேலைக்காரி வேண்டும்") == 1.0    # false match: work / servant
    assert sit.keyword_score("ஜாதகம்", "ஜாதகத்தை பாருங்க") == 0.0      # miss: -ம் becomes -த்த


def test_match_mode_value_is_trimmed(monkeypatch):
    settings = {"situations_match_mode": "  Semantic \n", "kb_retrieval_mode": " semantic "}
    monkeypatch.setattr(sit, "get_setting", lambda key, fallback=None, tenant_id=None: settings.get(key, fallback))
    assert sit._match_mode(T) == "semantic"
    settings["kb_retrieval_mode"] = " KEYWORD "
    assert sit._match_mode(T) == "keyword"


# ---------- select_cards ----------

@pytest.fixture
def db(monkeypatch):
    db = FakeSupabase()
    db.calls = []
    db.rpc_rows = []
    monkeypatch.setattr(sit, "get_supabase", lambda: db)
    # These tests cover a tenant that opted in to matching by meaning; the default is keyword (MATCH_MODE).
    monkeypatch.setattr(sit, "get_setting", lambda key, fallback=None, tenant_id=None:
                        "semantic" if key == "situations_match_mode" else fallback)

    def match(params):
        db.calls.append(("match_situations", dict(params)))
        return db.rpc_rows
    db.rpc_handlers["match_situations"] = match

    def set_emb(params):
        db.calls.append(("set_situation_embedding", dict(params)))
        return None
    db.rpc_handlers["set_situation_embedding"] = set_emb

    async def fake_embed_query(text, tenant_id=None):
        db.calls.append(("embed_query", text))
        return [0.1, 0.2]

    async def fake_embed_texts(texts, input_type="document", tenant_id=None):
        db.calls.append(("embed_texts", list(texts), input_type, tenant_id))
        return [[0.1, 0.2] for _ in texts]

    monkeypatch.setattr(embeddings, "embed_query", fake_embed_query)
    monkeypatch.setattr(embeddings, "embed_texts", fake_embed_texts)
    return db


def add_card(db, when, do, line=None, tenant=T, kind="answer"):
    return db.add("ai_teach_items", tenant_id=tenant, kind=kind, prompt=when, reply=do, business_line_id=line)


def calls(db, name):
    return [c for c in db.calls if c[0] == name]


def test_all_in_when_small(db, monkeypatch):
    for i in range(5):
        add_card(db, f"when number {i}", "do " + "x" * 100)
    add_card(db, "a word", "means this", kind="word")          # other kinds never appear
    add_card(db, "other tenant", "nope", tenant="tenant-2")

    async def boom(*a, **k):
        raise AssertionError("embed_query must not be called when everything fits")
    monkeypatch.setattr(embeddings, "embed_query", boom)
    cards, mode = run(sit.select_cards(db, T, "anything", None))
    assert mode == "all" and len(cards) == 5
    assert not calls(db, "match_situations")


def test_no_cards(db):
    assert run(sit.select_cards(db, T, "hello", None)) == ([], "all")
    assert run(sit.situations_block(db, T, "hello", None)) == ("", [])


def _big(db, n=40):
    for i in range(n):
        add_card(db, f"when situation number {i}", "do " + "y" * 80)
    assert sum(len(r["prompt"]) + len(r["reply"]) + 12 for r in db.rows("ai_teach_items")) > sit.ALL_IN_CHARS


def test_matched_when_big(db):
    _big(db)
    ids = [r["id"] for r in db.rows("ai_teach_items")]
    db.rpc_rows = [{"id": ids[i], "prompt": f"when situation number {i}", "reply": "do yyy", "similarity": 0.9 - i / 100}
                   for i in range(4)]
    cards, mode = run(sit.select_cards(db, T, "price sollunga", None))
    assert mode == "semantic" and len(cards) == sit.TOP_N == 3
    assert [c["when"] for c in cards] == [f"when situation number {i}" for i in range(3)]
    (name, params), = calls(db, "match_situations")
    assert params["p_tenant_id"] == T and params["match_count"] == sit.TOP_N
    assert params["min_similarity"] == sit.MIN_SIMILARITY and params["query_embedding"] == "[0.1,0.2]"
    assert "p_line_id" not in params and "p_shared_only" not in params


def test_semantic_rows_below_cutoff_dropped(db):
    _big(db)
    db.rpc_rows = [{"id": "x", "prompt": "w", "reply": "d", "similarity": sit.MIN_SIMILARITY - 0.01}]
    cards, mode = run(sit.select_cards(db, T, "zzzz qqqq", None))
    assert cards == [] and mode == "keyword"


def test_null_embedding_card_still_matches_by_keyword(db):
    _big(db)
    add_card(db, "just tell me", "Say sorry once and answer in one line.")
    db.rpc_rows = []
    cards, mode = run(sit.select_cards(db, T, "price sollunga, just tell me", None))
    assert mode == "keyword"
    assert [c["when"] for c in cards] == ["just tell me"]


def test_jina_down_falls_back_to_keyword(db, monkeypatch):
    _big(db)
    add_card(db, "just tell me", "Say sorry once.")

    async def down(*a, **k):
        raise embeddings.EmbeddingError("Jina 500")
    monkeypatch.setattr(embeddings, "embed_query", down)
    cards, mode = run(sit.select_cards(db, T, "price sollunga, just tell me", None))
    assert mode == "keyword" and [c["when"] for c in cards] == ["just tell me"]


def test_rpc_failure_falls_back_to_keyword(db):
    _big(db)
    add_card(db, "just tell me", "Say sorry once.")

    def broken(params):
        raise RuntimeError("function match_situations does not exist")
    db.rpc_handlers["match_situations"] = broken
    cards, mode = run(sit.select_cards(db, T, "just tell me", None))
    assert mode == "keyword" and len(cards) == 1


def test_keyword_mode_tenant(db, monkeypatch):
    _big(db)
    add_card(db, "just tell me", "Say sorry once.")
    settings = {"situations_match_mode": "semantic", "kb_retrieval_mode": "keyword"}   # keyword search wins
    monkeypatch.setattr(sit, "get_setting", lambda key, fallback=None, tenant_id=None: settings.get(key, fallback))
    db.rpc_rows = [{"id": "x", "prompt": "should not", "reply": "be used", "similarity": 0.99}]
    cards, mode = run(sit.select_cards(db, T, "just tell me", None))
    assert mode == "keyword" and [c["when"] for c in cards] == ["just tell me"]
    assert not calls(db, "match_situations") and not calls(db, "embed_query")


def test_default_mode_is_keyword_without_any_embedding_call(db, monkeypatch):
    _big(db)
    add_card(db, "just tell me", "Say sorry once.")
    monkeypatch.setattr(sit, "get_setting", lambda key, fallback=None, tenant_id=None: fallback)
    db.rpc_rows = [{"id": "x", "prompt": "should not", "reply": "be used", "similarity": 0.99}]
    assert sit.MATCH_MODE == "keyword"
    cards, mode = run(sit.select_cards(db, T, "price sollunga, just tell me", None))
    assert mode == "keyword" and [c["when"] for c in cards] == ["just tell me"]
    assert not calls(db, "match_situations") and not calls(db, "embed_query")


def test_match_mode_setting_failure_uses_default(db, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("settings down")
    monkeypatch.setattr(sit, "get_setting", broken)
    assert sit._match_mode(T) == sit.MATCH_MODE


def test_keyword_top_three_in_order(db, monkeypatch):
    _big(db)
    for w in ("refund policy please", "refund policy", "refund", "refund policy please now"):
        add_card(db, w, "do it")
    monkeypatch.setattr(sit, "get_setting", lambda key, fallback=None, tenant_id=None: "keyword")
    cards, mode = run(sit.select_cards(db, T, "refund policy please", None))
    assert mode == "keyword" and len(cards) == 3
    assert cards[0]["when"] == "refund policy please" and cards[0]["score"] == 1.0
    assert all(c["score"] >= sit.KEYWORD_CUTOFF for c in cards)


def test_line_scope_filters(db):
    add_card(db, "shared card", "do shared", line=None)
    add_card(db, "card for a", "do a", line=LINE_A)
    add_card(db, "card for b", "do b", line=LINE_B)
    scope = bl.LineScope(True, LINE_A, {"id": LINE_A})
    cards, mode = run(sit.select_cards(db, T, "x", scope))
    assert mode == "all"
    assert sorted(c["when"] for c in cards) == ["card for a", "shared card"]
    off = bl.LineScope(False, None, None)
    assert len(run(sit.select_cards(db, T, "x", off))[0]) == 3


def test_line_scope_passed_to_rpc_and_enforced_on_results(db):
    _big(db)
    mine = add_card(db, "card for a", "do a", line=LINE_A)
    theirs = add_card(db, "card for b", "do b", line=LINE_B)
    db.rpc_rows = [
        {"id": theirs["id"], "prompt": "card for b", "reply": "do b", "similarity": 0.95},
        {"id": mine["id"], "prompt": "card for a", "reply": "do a", "similarity": 0.9},
    ]
    scope = bl.LineScope(True, LINE_A, {"id": LINE_A})
    cards, mode = run(sit.select_cards(db, T, "x", scope))
    assert [c["when"] for c in cards] == ["card for a"] and mode == "semantic"
    assert calls(db, "match_situations")[0][1]["p_line_id"] == LINE_A
    unpicked = bl.LineScope(True, None, None)
    run(sit.select_cards(db, T, "x", unpicked))
    assert calls(db, "match_situations")[1][1]["p_shared_only"] is True


# ---------- block / situations_block / embed_item ----------

def test_block_heading():
    cards = [{"when": "a bot?", "do": "say yes"}, {"when": "bye", "do": "say bye"}]
    for mode in ("semantic", "keyword"):
        out = sit.format_block(cards, mode)
        assert out.startswith("\n\nSITUATIONS THAT MATCH THIS MESSAGE")
    out = sit.format_block(cards, "all")
    assert out.startswith("\n\nSITUATIONS (follow the one that fits)")
    assert "- WHEN: a bot? → DO: say yes" in out and "- WHEN: bye → DO: say bye" in out
    assert sit.format_block([], "all") == ""


def test_situations_block_returns_text_and_cards(db):
    add_card(db, "customer asks for price", "say the team shares it")
    text, cards = run(sit.situations_block(db, T, "price?", None))
    assert "- WHEN: customer asks for price → DO: say the team shares it" in text
    assert len(cards) == 1


def test_situations_block_never_raises(db, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(db, "table", boom)
    assert run(sit.situations_block(db, T, "hi", None)) == ("", [])


def test_embed_item_writes_through_rpc(db):
    run(sit.embed_item(T, "item-1", "customer asks for price"))
    assert calls(db, "embed_texts")[0][1:] == (["customer asks for price"], "document", T)
    (_, params), = calls(db, "set_situation_embedding")
    assert params == {"p_tenant_id": T, "p_item_id": "item-1", "p_embedding": "[0.1,0.2]"}


def test_embed_item_is_best_effort(db, monkeypatch):
    async def down(*a, **k):
        raise embeddings.EmbeddingError("Jina down")
    monkeypatch.setattr(embeddings, "embed_texts", down)
    run(sit.embed_item(T, "item-1", "x"))   # no exception
    assert not calls(db, "set_situation_embedding")


# ---------- embed_query cache ----------

def test_embed_query_cache(monkeypatch):
    embeddings.clear_query_cache()
    seen = []

    async def fake_jina(inputs, task, tenant_id):
        seen.append((tuple(inputs), task, tenant_id))
        return [[float(len(seen))] for _ in inputs]
    monkeypatch.setattr(embeddings, "_call_jina", fake_jina)
    a = run(embeddings.embed_query(" hello ", tenant_id="t1"))
    b = run(embeddings.embed_query("hello", tenant_id="t1"))
    assert a == b and len(seen) == 1                       # second call served from the cache
    run(embeddings.embed_query("hello", tenant_id="t2"))
    assert len(seen) == 2                                   # keyed per tenant
    clock = [embeddings.time.monotonic() + 61]
    monkeypatch.setattr(embeddings.time, "monotonic", lambda: clock[0])
    run(embeddings.embed_query("hello", tenant_id="t1"))
    assert len(seen) == 3                                   # expired after 60 s
    embeddings.clear_query_cache()


def test_embed_query_failure_not_cached(monkeypatch):
    embeddings.clear_query_cache()
    n = {"c": 0}

    async def flaky(inputs, task, tenant_id):
        n["c"] += 1
        if n["c"] == 1:
            raise embeddings.EmbeddingError("down")
        return [[1.0]]
    monkeypatch.setattr(embeddings, "_call_jina", flaky)
    with pytest.raises(embeddings.EmbeddingError):
        run(embeddings.embed_query("q", tenant_id="t1"))
    assert run(embeddings.embed_query("q", tenant_id="t1")) == [1.0]
    embeddings.clear_query_cache()


def test_embed_query_cache_is_capped(monkeypatch):
    embeddings.clear_query_cache()

    async def fake_jina(inputs, task, tenant_id):
        return [[1.0] for _ in inputs]
    monkeypatch.setattr(embeddings, "_call_jina", fake_jina)
    for i in range(embeddings._QUERY_CACHE_MAX + 20):
        run(embeddings.embed_query(f"q{i}", tenant_id="t1"))
    assert len(embeddings._query_cache) == embeddings._QUERY_CACHE_MAX
    embeddings.clear_query_cache()
