"""Businesses on one number: the reply prompt, offers, catalogue and packages menu carry only
Shared plus the lead's business. Deploy safety: with the feature off (scope None or inactive) the
prompt and every query are what they were before migration 369."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from app.services import ai_reply, ai_teach, business_lines as bl, deal_turn, intake
from tests.fake_supabase import FakeSupabase

T, LEAD = "t1", "lead-1"
BOOKS_ABOUT = "We sell Tamil astrology books and ship them home."
CONSULT_ABOUT = "One-to-one consultation with an astrologer."
LINE_BOOKS = {"id": "line-books", "name": "Astro books", "about": BOOKS_ABOUT}
LINE_CONSULT = {"id": "line-consult", "name": "Consultation", "about": CONSULT_ABOUT}
ACTIVE_BOOKS = bl.LineScope(True, "line-books", LINE_BOOKS)
ACTIVE_NONE = bl.LineScope(True, None, None)
INACTIVE = bl.LineScope(False, None, None)


@pytest.fixture(autouse=True)
def _fresh_teach_cache():
    ai_teach.clear_cache()
    yield
    ai_teach.clear_cache()


@pytest.fixture
def db():
    db = FakeSupabase()
    db.add("business_lines", id="line-consult", tenant_id=T, name="Consultation", blurb="", about=CONSULT_ABOUT, position=0, active=True)
    db.add("business_lines", id="line-books", tenant_id=T, name="Astro books", blurb="", about=BOOKS_ABOUT, position=1, active=True)
    return db


def _build(db, scope, config=None):
    """The whole reply prompt with only the unrelated outside reads stubbed."""
    config = config if config is not None else {"enabled": False}
    with patch.object(ai_reply, "get_master_prompt", return_value="MASTER"), \
         patch.object(ai_reply, "get_setting", return_value="We are Astro Tamil."), \
         patch("app.services.brain_overview.goals_block", return_value=""), \
         patch.object(ai_reply, "_handover_rule_block", return_value=""), \
         patch.object(ai_reply, "_fetch_conversation_summary", return_value=""), \
         patch.object(ai_reply, "_fetch_call_context", return_value=None), \
         patch.object(ai_reply, "_resolve_reply_language_mode", return_value="english"), \
         patch("app.services.business_details.get_business_details", return_value={}), \
         patch("app.services.interested_in.prompt_line", return_value=""), \
         patch("app.services.courses.lead_line", return_value=""), \
         patch("app.services.courses.prompt_block", return_value=""), \
         patch("app.services.properties.prompt_block", return_value=""), \
         patch("app.services.booking_ai.prompt_block", return_value=""), \
         patch("app.services.open_hours.prompt_block", return_value=""), \
         patch("app.services.form_answers_ai.prompt_block", return_value=""), \
         patch("app.config_dynamic.get_setting", return_value=""), \
         patch.object(intake, "get_intake_config", return_value=config):
        kwargs = {} if scope is None else {"line_scope": scope}
        prompt, _mode, _active = ai_reply.build_reply_system_prompt(
            db, LEAD, T, {"phone": "+910000000000"}, "price?", **kwargs)
    return prompt


def test_prompt_has_only_own_about(db):
    prompt = _build(db, ACTIVE_BOOKS)
    assert "YOU ARE ANSWERING FOR: Astro books\n" + BOOKS_ABOUT in prompt
    assert "Only talk about Astro books. If the customer asks about another of our businesses" in prompt
    assert CONSULT_ABOUT not in prompt
    # right after the BUSINESS DESCRIPTION block, before anything else
    assert prompt.index("BUSINESS DESCRIPTION:") < prompt.index("YOU ARE ANSWERING FOR") < prompt.index("LEAD CONTEXT")


def test_unpicked_prompt_lists_names_no_about(db):
    prompt = _build(db, ACTIVE_NONE)
    assert "THIS NUMBER SERVES: Consultation, Astro books. The customer has not picked one yet" in prompt
    assert BOOKS_ABOUT not in prompt and CONSULT_ABOUT not in prompt
    assert "YOU ARE ANSWERING FOR" not in prompt


@pytest.mark.parametrize("scope", [None, INACTIVE])
def test_inactive_prompt_unchanged(db, scope):
    """No scope and an inactive scope give the very prompt (and the very queries) of before the feature."""
    seen = []
    real_table = db.table
    db.table = lambda name: (seen.append(name), real_table(name))[1]
    prompt = _build(db, scope)
    assert "YOU ARE ANSWERING FOR" not in prompt and "THIS NUMBER SERVES" not in prompt
    assert "business_lines" not in seen      # zero extra reads when the feature is off
    # the active prompt is the inactive one plus exactly the one inserted block
    active = _build(db, ACTIVE_BOOKS)
    block = bl.prompt_block(db, T, ACTIVE_BOOKS)
    assert active.replace(block, "", 1) == prompt


def test_inactive_teach_selects_have_no_line_column(db):
    selects = []
    real_table = db.table

    def spy(name):
        q = real_table(name)
        real_select = q.select
        q.select = lambda cols="*", **kw: (selects.append((name, cols)), real_select(cols, **kw))[1]
        return q

    db.table = spy
    ai_teach.prompt_block(db, T, line_scope=None)
    ai_teach.clear_cache()
    ai_teach.prompt_block(db, T, line_scope=INACTIVE)
    assert [c for n, c in selects if n in ("ai_offers", "ai_teach_items")]
    assert not [c for n, c in selects if "business_line_id" in c]


def _teach(db):
    for line, title in (("line-books", "Books offer 20 percent"), ("line-consult", "Consult offer free first call"), (None, "Shared Diwali offer")):
        db.add("ai_offers", tenant_id=T, title=title, details="", starts_on="2020-01-01", ends_on="2999-01-01",
               deleted_at=None, business_line_id=line)
    db.add("ai_teach_items", tenant_id=T, kind="word", prompt="delivery time", reply="Books: 5 days.",
           business_line_id="line-books", updated_at="2026-01-01", match_key="delivery time")
    db.add("ai_teach_items", tenant_id=T, kind="word", prompt="call length", reply="Consult: 30 minutes.",
           business_line_id="line-consult", updated_at="2026-01-02", match_key="call length")


def test_teach_keeps_shared_and_own_rows_only(db):
    _teach(db)
    block = ai_teach.prompt_block(db, T, line_scope=ACTIVE_BOOKS)
    assert "Books offer 20 percent" in block and "Shared Diwali offer" in block and "Books: 5 days." in block
    assert "Consult offer" not in block and "Consult: 30 minutes." not in block
    ai_teach.clear_cache()
    shared_only = ai_teach.prompt_block(db, T, line_scope=ACTIVE_NONE)
    assert "Shared Diwali offer" in shared_only
    assert "Books offer" not in shared_only and "Consult offer" not in shared_only


def test_teach_cache_does_not_leak(db):
    _teach(db)
    now = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
    consult = bl.LineScope(True, "line-consult", LINE_CONSULT)
    a = ai_teach.prompt_block(db, T, now, line_scope=ACTIVE_BOOKS)
    b = ai_teach.prompt_block(db, T, now, line_scope=consult)      # inside the 60 s window
    unpicked = ai_teach.prompt_block(db, T, now, line_scope=ACTIVE_NONE)
    off = ai_teach.prompt_block(db, T, now)
    assert "Books offer" in a and "Consult offer" not in a
    assert "Consult offer" in b and "Books offer" not in b
    assert "Books offer" not in unpicked and "Consult offer" not in unpicked
    # the feature-off block (cached under its own key) still shows everything, as before
    assert "Books offer" in off and "Consult offer" in off


def _catalog(db, scope, *, candidates=None):
    """Which catalogue items _build_catalog_context hands to the prompt, for one scope."""
    for iid, line in (("i-books", "line-books"), ("i-consult", "line-consult"), ("i-shared", None)):
        db.add("catalog_items", id=iid, tenant_id=T, name=iid, item_type="product", description="", status="ready",
               price_paise=100, price_note=None, stock_quantity=5, business_line_id=line, embedding=None)
    shown = {}

    async def fake_match(db_, tenant_id, message):
        return [{"id": i, "name": i} for i in candidates]

    def fake_prompt(items, directive, rules, **_kwargs):
        shown["ids"] = [i["id"] for i in items]
        return "", [], {}, 0

    with patch.object(ai_reply, "_load_catalog_ai_rules", return_value={"can_recommend": True}),          patch("app.services.keeps_stock.stock_features_on", return_value=True), \
         patch.object(ai_reply, "_attach_variants", side_effect=lambda db_, t, items: items), \
         patch.object(ai_reply, "catalog_prompt", side_effect=fake_prompt), \
         patch.object(ai_reply, "match_catalog_items", side_effect=fake_match), \
         patch.object(ai_reply, "contention_set", side_effect=lambda c: c), \
         patch.object(ai_reply, "classify_gate", return_value="confident"):
        asyncio.run(ai_reply._build_catalog_context(db, T, "price?", line_scope=scope))
    return shown["ids"]


def test_catalog_filters_other_line(db):
    # full listing (nothing embedded yet, so the original fallback path)
    assert sorted(_catalog(db, ACTIVE_BOOKS)) == ["i-books", "i-shared"]


def test_catalog_filters_matched_candidates(db):
    ids = _catalog(db, ACTIVE_BOOKS, candidates=["i-consult", "i-books", "i-shared"])
    assert sorted(ids) == ["i-books", "i-shared"]


def test_catalog_unpicked_sees_shared_only(db):
    assert _catalog(db, ACTIVE_NONE) == ["i-shared"]


def test_catalog_inactive_scope_lists_everything_without_the_line_column(db):
    selects = []
    real_table = db.table

    def spy(name):
        q = real_table(name)
        real_select = q.select
        q.select = lambda cols="*", **kw: (selects.append((name, cols)), real_select(cols, **kw))[1]
        return q

    db.table = spy
    assert sorted(_catalog(db, None)) == ["i-books", "i-consult", "i-shared"]
    assert not [c for n, c in selects if "business_line_id" in c]


PKGS = [
    {"key": "book-pack", "name": "Book pack", "amount_paise": 50000, "description": "", "business_line_id": "line-books"},
    {"key": "call-30", "name": "Call 30 min", "amount_paise": 90000, "description": "", "business_line_id": "line-consult"},
    {"key": "gift", "name": "Gift card", "amount_paise": 10000, "description": ""},   # Shared
]
CFG = {"enabled": True, "service_noun": "consultation", "packages": PKGS, "fields": []}


def test_packages_menu_filtered(db, monkeypatch):
    """The booking menu route_intake sends lists Shared packages plus the lead's business only."""
    monkeypatch.setattr(bl.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: "true" if key == "business_lines_enabled" else fallback)
    db.add("leads", id=LEAD, tenant_id=T, business_line_id="line-books")
    sent = []

    async def capture_buttons(phone, text, buttons, *a, **k):
        sent.append([b["title"] if "title" in b else str(b) for b in buttons])

    async def run():
        from unittest.mock import AsyncMock
        with patch.object(intake, "get_intake_config", return_value=CFG), \
             patch.object(intake, "_get_active_session", return_value={"id": "s1", "status": "offer_pending", "collected_data": {}}), \
             patch.object(intake, "_update_session"), \
             patch.object(intake, "_is_affirmative", return_value=True), \
             patch.object(intake, "resolve_language_mode", return_value="english"), \
             patch.object(intake, "gather_context", new=AsyncMock(return_value=([], ""))), \
             patch.object(intake, "collector_identity", return_value=""), \
             patch.object(intake, "compose_wrapped", new=AsyncMock(side_effect=lambda *a, **k: k["block"])), \
             patch.object(intake, "_send_buttons_and_log", new=AsyncMock(side_effect=capture_buttons)), \
             patch.object(intake, "_send_and_log", new=AsyncMock(side_effect=lambda p, t, *a, **k: sent.append(t))):
            await intake.route_intake(lead_id=LEAD, tenant_id=T, phone="+91", body="yes", db=db)

    asyncio.run(run())
    flat = " ".join(str(x) for x in sent)
    assert "Book pack" in flat and "Gift card" in flat
    assert "Call 30 min" not in flat


def test_scoped_config_and_deal_context_hide_other_packages(db):
    assert bl.scoped_config(CFG, None) is CFG and bl.scoped_config(CFG, INACTIVE) is CFG
    assert [p["key"] for p in bl.scoped_config(CFG, ACTIVE_BOOKS)["packages"]] == ["book-pack", "gift"]
    assert [p["key"] for p in bl.scoped_config(CFG, ACTIVE_NONE)["packages"]] == ["gift"]
    with patch.object(intake, "get_intake_config", return_value=CFG):
        ctx = deal_turn.build_context(db, T, LEAD, "+91", line_scope=ACTIVE_BOOKS)
        unscoped = deal_turn.build_context(db, T, LEAD, "+91")
    assert [p["key"] for p in ctx.config["packages"]] == ["book-pack", "gift"]
    assert len(unscoped.config["packages"]) == 3


def test_deal_prompt_lists_only_the_leads_packages(db):
    prompt = _build(db, ACTIVE_BOOKS, config={**CFG, "payments": {}})
    assert "Book pack" in prompt and "Gift card" in prompt
    assert "Call 30 min" not in prompt
    assert "Call 30 min" in _build(db, None, config={**CFG, "payments": {}})


def test_generate_reply_computes_the_scope_once_and_threads_it(db, monkeypatch):
    """One scope_for_lead per reply; the same scope reaches knowledge, catalogue and the prompt."""
    monkeypatch.setattr(bl.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: "true" if key == "business_lines_enabled" else fallback)
    db.add("leads", id=LEAD, tenant_id=T, business_line_id="line-books", ai_enabled=True, segment="C",
           phone="+910000000000", score=5)
    seen, scope_calls = {}, []

    class Stop(BaseException):
        pass

    real_scope = bl.scope_for_lead

    async def fake_knowledge(tenant_id, query=None, campaign_tag_id=None, line_scope=None):
        seen["knowledge"] = line_scope
        return ""

    async def fake_catalog(db_, tenant_id, message, line_scope=None):
        seen["catalog"] = line_scope
        return "", [], {}, 0

    def fake_prompt(*a, line_scope=None, **k):
        seen["prompt"] = line_scope
        raise Stop

    with patch.object(ai_reply, "get_supabase", return_value=db), \
         patch.object(ai_reply, "check_quota", return_value=True), \
         patch.object(ai_reply, "get_inbox_config", return_value={}), \
         patch.object(ai_reply, "get_knowledge_context", fake_knowledge), \
         patch.object(ai_reply, "_build_catalog_context", fake_catalog), \
         patch.object(ai_reply, "build_reply_system_prompt", fake_prompt), \
         patch.object(bl, "scope_for_lead", side_effect=lambda *a: scope_calls.append(a) or real_scope(*a)), \
         patch.object(intake, "note_lead_message", return_value=None):
        try:
            asyncio.run(ai_reply.generate_reply(lead_id=LEAD, message="price?"))
        except Stop:
            pass
    assert len(scope_calls) == 1
    assert "prompt" in seen, "generate_reply never reached the prompt build"
    assert seen["knowledge"] is seen["catalog"] is seen["prompt"]
    assert seen["prompt"].active and seen["prompt"].line_id == "line-books"


def test_prompt_is_still_built_when_the_business_reads_fail(db, monkeypatch):
    """scope_for_lead raising falls back to Shared-only; a second failed business_lines read
    (the names for the "which one?" line) must not stop the prompt either."""
    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(bl, "active_lines", boom)
    prompt = _build(db, ACTIVE_NONE)
    assert "MASTER" in prompt and "LEAD CONTEXT" in prompt
    assert "THIS NUMBER SERVES" not in prompt


def test_generate_reply_falls_back_to_shared_only_when_scope_read_fails(db, monkeypatch):
    seen = {}

    class Stop(BaseException):
        pass

    def fake_prompt(*a, line_scope=None, **k):
        seen["prompt"] = line_scope
        raise Stop

    async def fake_knowledge(tenant_id, query=None, campaign_tag_id=None, line_scope=None):
        return ""

    async def fake_catalog(db_, tenant_id, message, line_scope=None):
        return "", [], {}, 0

    db.add("leads", id=LEAD, tenant_id=T, ai_enabled=True, segment="C", phone="+910000000000", score=5)
    with patch.object(ai_reply, "get_supabase", return_value=db), \
         patch.object(ai_reply, "check_quota", return_value=True), \
         patch.object(ai_reply, "get_inbox_config", return_value={}), \
         patch.object(ai_reply, "get_knowledge_context", fake_knowledge), \
         patch.object(ai_reply, "_build_catalog_context", fake_catalog), \
         patch.object(ai_reply, "build_reply_system_prompt", fake_prompt), \
         patch.object(bl, "scope_for_lead", side_effect=RuntimeError("db down")), \
         patch.object(intake, "note_lead_message", return_value=None):
        try:
            asyncio.run(ai_reply.generate_reply(lead_id=LEAD, message="price?"))
        except Stop:
            pass
    assert seen["prompt"] == bl.LineScope(True, None, None)


def test_what_anril_saw_survives_a_failed_scope_read(db, monkeypatch):
    from app.services.brain import lead_context
    db.add("leads", id=LEAD, tenant_id=T, name="Vivek", segment="C", score=5)
    monkeypatch.setattr(bl, "scope_for_lead", lambda *a: (_ for _ in ()).throw(RuntimeError("db down")))
    seen = {}

    def fake_prompt(*a, line_scope=None, **k):
        seen["scope"] = line_scope
        return "PROMPT", "english", False

    with patch.object(ai_reply, "build_reply_system_prompt", fake_prompt), \
         patch.object(ai_reply, "_resolve_campaign", return_value=(None, None)), \
         patch.object(ai_reply, "_fetch_conversation_summary", return_value=""), \
         patch.object(ai_reply, "_fetch_call_context", return_value=[]), \
         patch.object(lead_context, "build_gates", return_value=[]), \
         patch.object(lead_context, "_deal_state", return_value={}), \
         patch.object(lead_context, "_orders", return_value=[]):
        out = asyncio.run(lead_context.build_what_aira_saw(db, T, LEAD))
    assert out["system_prompt"] == "PROMPT"
    assert seen["scope"] == bl.LineScope(True, None, None)


def _run_reply_capturing_scope(db, *, message, channel):
    seen = {}

    class Stop(BaseException):
        pass

    async def fake_knowledge(tenant_id, query=None, campaign_tag_id=None, line_scope=None):
        seen["knowledge"] = line_scope
        return ""

    async def fake_catalog(db_, tenant_id, message, line_scope=None):
        return "", [], {}, 0

    def fake_prompt(*a, line_scope=None, **k):
        seen["prompt"] = line_scope
        raise Stop

    with patch.object(ai_reply, "get_supabase", return_value=db), \
         patch.object(ai_reply, "check_quota", return_value=True), \
         patch.object(ai_reply, "get_inbox_config", return_value={}), \
         patch.object(ai_reply, "get_knowledge_context", fake_knowledge), \
         patch.object(ai_reply, "_build_catalog_context", fake_catalog), \
         patch.object(ai_reply, "build_reply_system_prompt", fake_prompt), \
         patch.object(intake, "note_lead_message", return_value=None):
        try:
            asyncio.run(ai_reply.generate_reply(lead_id=LEAD, message=message, channel=channel,
                                                ig_user_id="ig-1"))
        except Stop:
            pass
    return seen


def test_instagram_lead_naming_a_business_gets_it_in_the_same_reply(db, monkeypatch):
    """Non-WhatsApp channels have no picker: naming a business in words puts the lead on it, and
    this very reply already uses that business's scope."""
    monkeypatch.setattr(bl.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: "true" if key == "business_lines_enabled" else fallback)
    db.add("leads", id=LEAD, tenant_id=T, business_line_id=None, ai_enabled=True, segment="C", score=5,
           source="instagram")
    seen = _run_reply_capturing_scope(db, message="price of Astro books?", channel="instagram")
    assert db.rows("leads")[0]["business_line_id"] == "line-books"
    assert seen["prompt"] == ACTIVE_BOOKS._replace(line=seen["prompt"].line)
    assert seen["prompt"].line["about"] == BOOKS_ABOUT
    assert seen["knowledge"] is seen["prompt"]
    assert "YOU ARE ANSWERING FOR: Astro books" in bl.prompt_block(db, T, seen["prompt"])


def test_no_name_in_the_message_keeps_the_lead_unpicked(db, monkeypatch):
    monkeypatch.setattr(bl.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: "true" if key == "business_lines_enabled" else fallback)
    db.add("leads", id=LEAD, tenant_id=T, business_line_id=None, ai_enabled=True, segment="C", score=5)
    seen = _run_reply_capturing_scope(db, message="what do you sell?", channel="instagram")
    assert db.rows("leads")[0]["business_line_id"] is None
    assert seen["prompt"] == ACTIVE_NONE


def test_claim_by_text_feature_off_makes_no_query():
    """Off (or a lead who already has a business): the very same scope back, no database touched."""
    class NoDb:
        def table(self, *a, **k):
            raise AssertionError("no query expected")
    assert bl.claim_by_text(NoDb(), T, LEAD, INACTIVE, "Astro books") is INACTIVE
    assert bl.claim_by_text(NoDb(), T, LEAD, ACTIVE_BOOKS, "Consultation") is ACTIVE_BOOKS


def test_failed_name_match_falls_back_to_the_current_scope(db, monkeypatch):
    monkeypatch.setattr(bl.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: "true" if key == "business_lines_enabled" else fallback)
    db.add("leads", id=LEAD, tenant_id=T, business_line_id=None, ai_enabled=True, segment="C", score=5)
    monkeypatch.setattr(bl, "set_lead_line", lambda *a: (_ for _ in ()).throw(RuntimeError("db down")))
    seen = _run_reply_capturing_scope(db, message="Astro books please", channel="instagram")
    assert seen["prompt"] == ACTIVE_NONE


# ── Old leads are never asked "which business?" (Prem, 2026-12-04): a lead from before the switch-on
# gets the names (so the AI can help if they name one) but no instruction to ask.
def test_old_unpicked_lead_is_not_asked_which_business(db):
    prompt = _build(db, bl.LineScope(True, None, None, ask=False))
    assert "THIS NUMBER SERVES: Consultation, Astro books." in prompt
    assert "ask which one" not in prompt and "Do not ask the customer which one they need" in prompt


def test_scope_for_lead_marks_old_leads_not_to_ask(db, monkeypatch):
    settings = {"business_lines_enabled": "true", "business_lines_enabled_at": "2026-12-04T10:00:00+00:00"}
    monkeypatch.setattr(bl.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: settings.get(key, fallback))
    db.add("leads", id="old", tenant_id=T, business_line_id=None, created_at="2026-11-20T08:00:00+00:00")
    db.add("leads", id="new", tenant_id=T, business_line_id=None, created_at="2026-12-04T10:05:00+00:00")
    assert bl.scope_for_lead(db, T, "old") == bl.LineScope(True, None, None, ask=False)
    assert bl.scope_for_lead(db, T, "new") == bl.LineScope(True, None, None, ask=True)
