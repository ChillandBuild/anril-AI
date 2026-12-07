"""Businesses on one number: the "which business?" picker in the inbound chain
(routes/webhook._handle_business_line_message, business_lines.route_inbound, business_line_picker)."""
import asyncio

import pytest

from app.routes import webhook
from app.services import automation_guards, business_lines as bl, choices, deal_turn
from tests.fake_supabase import FakeSupabase

T, LEAD, PHONE = "t1", "lead-1", "919800000000"


@pytest.fixture
def env(monkeypatch):
    settings = {"business_lines_enabled": "true", "business_lines_welcome": "Welcome to Astro Tamil! What are you here for?"}
    monkeypatch.setattr(bl.config_dynamic, "get_setting",
                        lambda key, fallback=None, tenant_id=None: settings.get(key, fallback))
    monkeypatch.setattr(automation_guards, "ai_replies_allowed_for_lead", lambda *a, **k: True)
    sent = []

    async def fake_send_menu(phone, body, menu, *, tenant_id, phone_number_id=None):
        sent.append({"phone": phone, "body": body, "menu": menu, "phone_number_id": phone_number_id})
        return "wamid-1", True

    monkeypatch.setattr(deal_turn, "send_menu", fake_send_menu)
    db = FakeSupabase()
    consult = db.add("business_lines", tenant_id=T, name="Consultation", blurb="Talk to an astrologer", position=0, active=True)
    books = db.add("business_lines", tenant_id=T, name="Astro books", blurb="Books, home delivery", position=1, active=True)
    db.add("leads", id=LEAD, tenant_id=T, business_line_id=None, business_line_asks=0, ai_enabled=True)
    return {"db": db, "sent": sent, "settings": settings, "consult": consult, "books": books}


def _run(env, body, msg_type="text", interactive_id="", pn="pn-1"):
    return asyncio.run(webhook._handle_business_line_message(
        env["db"], T, LEAD, PHONE, msg_type, body, interactive_id, pn))


def _lead(env):
    return next(r for r in env["db"].rows("leads") if r["id"] == LEAD)


def _inbound(env, content, interactive_id=None):
    env["db"].add("messages", tenant_id=T, lead_id=LEAD, direction="inbound", content=content,
                  interactive_id=interactive_id)


def test_first_message_sends_picker_from_the_arrival_number(env):
    assert _run(env, "hi", pn="standby-123") == ("stop", None)
    [s] = env["sent"]
    assert s["phone_number_id"] == "standby-123"
    assert s["body"] == "Welcome to Astro Tamil! What are you here for?"
    assert s["menu"]["kind"] == "buttons"
    assert [b["id"] for b in s["menu"]["buttons"]] == [f"svc:{env['consult']['id']}", f"svc:{env['books']['id']}"]
    assert _lead(env)["business_line_asks"] == 1
    [logged] = [m for m in env["db"].rows("messages") if m.get("direction") == "outbound"]
    assert logged["reply_source"] == "business_picker"
    assert "[Astro books]" in logged["content"]


def test_no_picker_after_two_asks(env):
    _lead(env)["business_line_asks"] = bl.MAX_ASKS
    assert _run(env, "hello again") == ("pass", None)
    assert env["sent"] == []


def test_three_businesses_go_as_a_list_and_a_list_tap_saves_the_line(env):
    third = env["db"].add("business_lines", tenant_id=T, name="Vastu", blurb="Home and office", position=2, active=True)
    assert _run(env, "hi") == ("stop", None)
    menu = env["sent"][0]["menu"]
    assert menu["kind"] == "list"
    rows = menu["sections"][0]["rows"]
    assert rows[2] == {"id": f"svc:{third['id']}", "title": "Vastu", "description": "Home and office"}
    # The tap arrives as list_reply; the webhook reads its id into interactive_id.
    _inbound(env, "Vastu", interactive_id=f"svc:{third['id']}")
    action, text = _run(env, "Vastu", msg_type="interactive", interactive_id=f"svc:{third['id']}")
    assert action == "reply"
    assert _lead(env)["business_line_id"] == third["id"]


def test_tap_on_an_archived_business_sends_the_picker_again(env):
    gone = env["db"].add("business_lines", tenant_id=T, name="Old shop", position=3, active=False)
    assert _run(env, "Old shop", msg_type="interactive", interactive_id=f"svc:{gone['id']}") == ("stop", None)
    assert _lead(env)["business_line_id"] is None


def test_tap_replays_the_earlier_question(env):
    _inbound(env, "Saturn book price?")
    _inbound(env, "Astro books", interactive_id=f"svc:{env['books']['id']}")
    assert _run(env, "Astro books", msg_type="interactive",
                interactive_id=f"svc:{env['books']['id']}") == ("reply", "Saturn book price?")
    assert _lead(env)["business_line_id"] == env["books"]["id"]


def test_tap_after_a_bare_hello_answers_the_business_name(env):
    _inbound(env, "Vanakkam")
    _inbound(env, "Astro books", interactive_id=f"svc:{env['books']['id']}")
    assert _run(env, "Astro books", msg_type="interactive",
                interactive_id=f"svc:{env['books']['id']}") == ("reply", "Astro books")


def test_campaign_business_skips_the_picker(env):
    db = env["db"]
    tag = db.add("broadcast_tags", tenant_id=T, name="Diwali books", business_line_id=env["books"]["id"])
    db.add("lead_tag_interest", tenant_id=T, lead_id=LEAD, tag_id=tag["id"], last_seen="2026-12-01T10:00:00")
    assert _run(env, "hi") == ("pass", None)
    assert env["sent"] == []
    assert _lead(env)["business_line_id"] == env["books"]["id"]


def test_naming_a_business_skips_the_picker(env):
    assert _run(env, "astro books price?") == ("pass", None)
    assert env["sent"] == []
    assert _lead(env)["business_line_id"] == env["books"]["id"]


def test_lead_with_a_business_is_untouched(env):
    _lead(env)["business_line_id"] = env["consult"]["id"]
    assert _run(env, "hi") == ("pass", None)
    assert env["sent"] == []


def test_feature_off_is_untouched(env):
    env["settings"]["business_lines_enabled"] = "false"
    assert _run(env, "hi") == ("pass", None)
    assert env["sent"] == [] and _lead(env)["business_line_asks"] == 0


@pytest.mark.parametrize("msg_type,interactive_id,body", [
    ("button", "quote_accept:11111111-1111-1111-1111-111111111111", "Accept"),
    ("interactive", "po_confirm:22222222-2222-2222-2222-222222222222", "Confirm"),
    ("interactive", "choice:2", "Evening"),
    ("interactive", "shop:catalogue", "View catalogue"),
    ("interactive", "", "Name: Priya, City: Chennai"),   # a WhatsApp Form submission
])
def test_other_taps_and_forms_are_never_swallowed(env, msg_type, interactive_id, body):
    assert _run(env, body, msg_type=msg_type, interactive_id=interactive_id) == ("pass", None)
    assert env["sent"] == [] and _lead(env)["business_line_asks"] == 0


def test_supplier_gets_no_picker(env):
    env["db"].add("suppliers", tenant_id=T, phone=PHONE, name="Paper Co", archived=False)
    assert _run(env, "PO 12 shipped") == ("pass", None)
    assert env["sent"] == []


def test_hi_then_a_question_sends_one_picker(env):
    assert _run(env, "hi") == ("stop", None)
    _inbound(env, "price of saturn remedies?")
    assert _run(env, "price of saturn remedies?") == ("pass", None)   # AI answers from Shared
    assert len(env["sent"]) == 1 and _lead(env)["business_line_asks"] == 1


def test_asked_again_only_after_another_reply(env):
    assert _run(env, "hi") == ("stop", None)
    env["db"].add("messages", tenant_id=T, lead_id=LEAD, direction="outbound", content="We are open 9-6", reply_source="ai")
    assert _run(env, "ok") == ("stop", None)
    assert _lead(env)["business_line_asks"] == 2
    env["db"].add("messages", tenant_id=T, lead_id=LEAD, direction="outbound", content="Sure", reply_source="ai")
    assert _run(env, "hmm") == ("pass", None)


def test_failed_send_does_not_use_an_ask(env, monkeypatch):
    async def failing(*a, **k):
        return None, False
    monkeypatch.setattr(deal_turn, "send_menu", failing)
    assert _run(env, "hi") == ("pass", None)
    assert _lead(env)["business_line_asks"] == 0


def test_replay_ignores_messages_after_the_picker_and_photos(env):
    _inbound(env, "Saturn book price?")
    assert _run(env, "Saturn book price?") == ("stop", None)
    env["db"].add("messages", tenant_id=T, lead_id=LEAD, direction="inbound", content="[image]", media_type="image")
    _inbound(env, "Astro books", interactive_id=f"svc:{env['books']['id']}")
    assert _run(env, "Astro books", msg_type="interactive",
                interactive_id=f"svc:{env['books']['id']}") == ("reply", "Saturn book price?")


@pytest.mark.parametrize("hello", ["hi sir", "Hello anna", "hlo", "namaste", "🙏"])
def test_hello_variants_replay_the_business_name(env, hello):
    _inbound(env, hello)
    assert _run(env, hello) == ("stop", None)
    _inbound(env, "Astro books", interactive_id=f"svc:{env['books']['id']}")
    assert _run(env, "Astro books", msg_type="interactive",
                interactive_id=f"svc:{env['books']['id']}") == ("reply", "Astro books")


def test_feature_off_reads_no_tables(env, monkeypatch):
    env["settings"]["business_lines_enabled"] = "false"
    monkeypatch.setattr(env["db"], "table", lambda name: (_ for _ in ()).throw(AssertionError(f"read {name}")))
    assert _run(env, "hi") == ("pass", None)


def test_a_photo_is_never_swallowed(env):
    assert _run(env, "", msg_type="image") == ("pass", None)
    assert env["sent"] == []


def test_staff_took_over_no_picker(env):
    _lead(env)["ai_enabled"] = False
    assert _run(env, "hi") == ("pass", None)
    assert env["sent"] == [] and _lead(env)["business_line_asks"] == 0


def test_build_menu_custom_ids_and_descriptions():
    menu = choices.build_menu(["A", "B", "C"], ids=["svc:1", "svc:2", "svc:3"], descriptions=["one", "", "three"])
    assert [r["id"] for r in menu["sections"][0]["rows"]] == ["svc:1", "svc:2", "svc:3"]
    assert menu["sections"][0]["rows"][0]["description"] == "one"
    assert "description" not in menu["sections"][0]["rows"][1]
    assert choices.build_menu(["A", "B"])["buttons"][0]["id"] == "choice:1"
    with pytest.raises(ValueError):
        choices.build_menu(["A", "B"], ids=["x"])


# ── Only new leads get the picker (Prem, 2026-12-04): a lead who was already talking when the
# feature was switched on is never interrupted by it. Names and campaigns still sort them silently.
SWITCHED_ON = "2026-12-04T10:00:00+00:00"


def test_lead_from_before_switch_on_gets_no_picker(env):
    env["settings"]["business_lines_enabled_at"] = SWITCHED_ON
    _lead(env)["created_at"] = "2026-11-20T08:00:00+00:00"
    assert _run(env, "hi") == ("pass", None)
    assert env["sent"] == [] and _lead(env)["business_line_asks"] == 0


def test_lead_created_after_switch_on_gets_the_picker(env):
    env["settings"]["business_lines_enabled_at"] = SWITCHED_ON
    _lead(env)["created_at"] = "2026-12-04T10:05:00+00:00"
    assert _run(env, "hi") == ("stop", None)
    assert len(env["sent"]) == 1


def test_lead_from_before_switch_on_is_still_sorted_by_name(env):
    env["settings"]["business_lines_enabled_at"] = SWITCHED_ON
    _lead(env)["created_at"] = "2026-11-20T08:00:00+00:00"
    assert _run(env, "astro books price?") == ("pass", None)
    assert _lead(env)["business_line_id"] == env["books"]["id"] and env["sent"] == []


def test_switch_on_dates_in_any_iso_shape_compare_safely():
    assert bl._when("2026-12-04T10:00:00.123456+00:00") < bl._when("2026-12-04T10:00:01Z")
    assert bl._when("2026-12-04T10:00:00") == bl._when("2026-12-04T10:00:00+00:00")   # naive = UTC
    assert bl._when("not a date") is None and bl._when(None) is None
