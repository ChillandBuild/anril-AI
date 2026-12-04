import json
import re

import pytest

from app.services import knowledge_sort as ks
from app.services.knowledge_sections import Section
from knowledge_sort_helpers import T, add_doc, env, fake_model, section_ids  # noqa: F401  (env is a fixture)

RULES = "Greeting Rules\nAlways say vanakkam first.\nNever send voice notes."
FACTS = "Pricing\nConsultations start from 29 rupees. Link: https://astrotamil.co.in/app/consultation/"


async def _sort(env, doc, **kw):
    params = dict(
        tenant_id=T, document_id=doc["id"], source_text=kw.pop("source_text"), truncated=False,
        campaign_tag_id=None, replaces_document_id=None, origin="upload", user_id="u1",
    )
    params.update(kw)
    return await ks.run_sort(env.db, **params)


# ─── bucket_sections ──────────────────────────────────────────────────────────

def test_buckets_route_each_label():
    # s3 is deliberately MIXED: its price sentence is a verified FACT that must also be
    # cut out of the rules text (mixed_rules_text), leaving only the actual rule behind.
    sections = [
        Section("s1", "fact text 29"),
        Section("s2", "rule text"),
        Section("s3", "Always mention our tagline first.\n\nApproved reply: charges start from 29 rupees."),
        Section("s4", "I agree, I'd replace this section"),
        Section("s5", "unlabelled"),
    ]
    labels = {
        "s1": ks.Label("FACT", [], ""),
        "s2": ks.Label("RULE", [], ""),
        "s3": ks.Label("MIXED", ["charges start from 29 rupees.", "charges start from 49 rupees"], ""),
        "s4": ks.Label("JUNK", [], "pasted AI chat"),
    }
    b = ks.bucket_sections(sections, labels)
    assert b.facts == ["fact text 29", "charges start from 29 rupees."]
    assert b.rules == ["rule text", "Always mention our tagline first.\n\nApproved reply:"]
    assert b.unverified == ["charges start from 49 rupees"]
    assert [x["note"] for x in b.left_out] == ["pasted AI chat", "Anril couldn't tell what this part is, so it was left out."]


def test_mixed_rules_text_removes_copied_facts_and_collapses_blanks():
    section = "Always greet warmly.\n\nConsultations start from 29 rupees.\n\nNever rush the customer."
    result = ks.mixed_rules_text(section, ["Consultations start from 29 rupees."])
    assert result == "Always greet warmly.\n\nNever rush the customer."


def test_mixed_rules_text_removes_an_unverified_fact_too():
    """Even a fact that didn't verify is still text the section no longer needs as a
    rule -- it's cut out unconditionally, not only when it checks out."""
    section = "Follow up within a day.\n\nPrice is 49 rupees."
    assert ks.mixed_rules_text(section, ["Price is 49 rupees."]) == "Follow up within a day."


def test_mixed_rules_text_returns_empty_when_almost_nothing_but_facts():
    section = "Price 29 rupees only."
    assert ks.mixed_rules_text(section, ["Price 29 rupees only."]) == ""


# ─── run_sort ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_all_facts_file_goes_entirely_to_lookup(env, monkeypatch):
    env.set_description("ABOUT US\nWe are AstroTamil.")
    calls = fake_model(monkeypatch, labels=lambda sid, text: ("FACT", []))
    doc = add_doc(env.db)
    review = await _sort(env, doc, source_text=FACTS)

    assert "compile" not in calls
    assert review["proposed_description"] == "ABOUT US\nWe are AstroTamil."
    assert review["proposed_facts"] == FACTS
    assert review["status"] == "pending"


@pytest.mark.asyncio
async def test_kit_placeholders_and_the_example_never_reach_facts(env, monkeypatch):
    fake_model(monkeypatch, labels=lambda sid, text: ("FACT", []))
    doc = add_doc(env.db)
    source = (
        "Pricing\nConsultation Rs 29.\nHome visit: [OWNER TO CHECK]\n\n"
        "Q: Refund?\nA: [OWNER TO CHECK]\n\n"
        "=== EXAMPLE BELOW - DELETE BEFORE UPLOADING ===\nFake Academy fee Rs 85,000"
    )
    review = await _sort(env, doc, source_text=source)

    assert review["proposed_facts"] == "Pricing\nConsultation Rs 29."
    blanks = [item["text"] for item in review["left_out"] if item["note"] == ks.BLANK_NOTE]
    assert blanks == ["Home visit:", "Refund?"]


@pytest.mark.asyncio
async def test_a_kit_file_routes_by_heading_and_only_labels_the_rest(env, monkeypatch):
    calls = fake_model(monkeypatch, labels=lambda sid, text: ("JUNK", []))
    doc = add_doc(env.db)
    source = (
        "Owner notes.\n\nABOUT YOUR BUSINESS\nWe are AstroTamil.\n\nWHO YOUR CUSTOMERS ARE\nFamilies.\n\n"
        "WHAT AIRA MUST NEVER SAY OR PROMISE\n- Never promise results.\n\n"
        "PRODUCTS, SERVICES, PRICES\nConsultation Rs 29."
    )
    review = await _sort(env, doc, source_text=source)

    assert review["proposed_facts"] == "PRODUCTS, SERVICES, PRICES\nConsultation Rs 29."
    assert "We are AstroTamil." in review["proposed_description"]
    assert "Never promise results." in review["proposed_description"]
    assert [item["text"] for item in review["left_out"]] == ["Owner notes."]
    assert calls.count("label") == 1


@pytest.mark.asyncio
async def test_an_all_rules_file_adds_nothing_to_lookup(env, monkeypatch):
    calls = fake_model(monkeypatch, labels=lambda sid, text: ("RULE", []))
    doc = add_doc(env.db)
    review = await _sort(env, doc, source_text=RULES)

    assert "compile" in calls
    assert review["proposed_facts"] == ""
    assert "Always say vanakkam first." in review["proposed_description"]
    assert "always say vanakkam first." in {l.lower() for l in review["proposed_rule_lines"]}


@pytest.mark.asyncio
async def test_a_campaign_file_leaves_its_rules_out(env, monkeypatch):
    fact_line = "Consultations start from 29 rupees. Link: https://astrotamil.co.in/app/consultation/"
    # Short blocks pack into one section, which the model reports as MIXED.
    calls = fake_model(monkeypatch, labels=lambda sid, text: ("MIXED", [fact_line]))
    doc = add_doc(env.db, campaign_tag_id="camp-1")
    review = await _sort(env, doc, source_text=f"{RULES}\n\n{FACTS}", campaign_tag_id="camp-1")

    assert "compile" not in calls
    assert review["left_out_rules"] and "vanakkam" in review["left_out_rules"][0]
    assert review["proposed_facts"] == fact_line


@pytest.mark.asyncio
async def test_replacing_a_file_drops_lines_only_it_claimed(env, monkeypatch):
    env.set_description("ABOUT US\nOld rule from v1.\nShared rule.\nMy own line.")
    add_doc(env.db, id="other", rule_lines=["Shared rule."], sorted_at="x", status="indexed")
    old = add_doc(env.db, id="old", rule_lines=["Old rule from v1.", "Shared rule."], sorted_at="x", status="indexed")
    seen = {}

    async def capture(system, user, *, tenant_id, max_tokens):
        if system is ks._LABEL_SYSTEM:
            return {"sections": [{"id": "s1", "label": "RULE", "facts": []}]}
        seen["user"] = user
        return {"description": "ABOUT US\nShared rule.\nMy own line.\nNew rule from v2.", "conflicts": []}

    monkeypatch.setattr(ks, "_llm_json", capture)
    doc = add_doc(env.db)
    await _sort(env, doc, source_text="New rule from v2.", replaces_document_id=old["id"])

    compile_input = seen["user"].split("NEW RULES:")[0]
    assert "Old rule from v1." not in compile_input
    assert "Shared rule." in compile_input and "My own line." in compile_input


@pytest.mark.asyncio
async def test_a_new_sort_discards_the_older_pending_review(env, monkeypatch):
    fake_model(monkeypatch, labels=lambda sid, text: ("FACT", []))
    doc = add_doc(env.db)
    first = await _sort(env, doc, source_text=FACTS)
    second = await _sort(env, doc, source_text=FACTS)
    statuses = {r["id"]: r["status"] for r in env.db.rows("knowledge_reviews")}
    assert statuses == {first["id"]: "discarded", second["id"]: "pending"}


@pytest.mark.asyncio
async def test_disagreements_are_checked_against_the_description_and_other_files(env, monkeypatch):
    env.set_description("FACTS YOU MAY STATE\n- Consultations start from ₹29.")
    add_doc(env.db, name="Pricing.pdf", full_text="Consultations start from ₹29.", sorted_at="x", status="indexed")
    fake_model(
        monkeypatch,
        labels=lambda sid, text: ("FACT", []),
        disagreements=[
            {"where": "description", "topic": "price", "new_value": "₹49", "existing_value": "₹29",
             "existing_line": "- Consultations start from ₹29.", "proposed_line": "- Consultations start from ₹49."},
            {"where": "file", "document_name": "Pricing.pdf", "topic": "price", "new_value": "₹49", "existing_value": "₹29"},
            {"where": "file", "document_name": "Pricing.pdf", "topic": "invented", "new_value": "₹99", "existing_value": "₹29"},
        ],
    )
    doc = add_doc(env.db)
    review = await _sort(env, doc, source_text="Consultations start from ₹49.")

    kinds = [(d["where"], d["new_value"]) for d in review["fact_disagreements"]]
    assert kinds == [("description", "₹49"), ("file", "₹49")]
    assert review["fact_disagreements"][0]["client_line"] is True  # no document claims that line


# ─── validate_disagreements ───────────────────────────────────────────────────

def test_validate_drops_a_description_disagreement_whose_line_does_not_exist():
    items = [{"where": "description", "new_value": "49", "existing_value": "29",
              "existing_line": "Price is 29 (paraphrased)", "proposed_line": "Price is 49"}]
    assert ks.validate_disagreements(items, new_facts="now 49", description="Price is 29.", other_docs={}, client_line_set=set()) == []


def test_validate_drops_an_unknown_file_and_same_values():
    items = [
        {"where": "file", "document_name": "Nope.pdf", "new_value": "49", "existing_value": "29"},
        {"where": "file", "document_name": "A.pdf", "new_value": "29", "existing_value": "29"},
    ]
    assert ks.validate_disagreements(items, new_facts="29 49", description="", other_docs={"A.pdf": "29"}, client_line_set=set()) == []


def test_validate_rejects_a_proposed_line_with_an_invented_value():
    items = [{"where": "description", "new_value": "49", "existing_value": "29",
              "existing_line": "Price is 29.", "proposed_line": "Price is 59."}]
    assert ks.validate_disagreements(items, new_facts="now 49", description="Price is 29.", other_docs={}, client_line_set=set()) == []


# ─── model output parsing ─────────────────────────────────────────────────────

def test_parse_json_tolerates_code_fences_and_chatter():
    assert ks._parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert ks._parse_json('Sure! {"a": 2} hope that helps') == {"a": 2}
    with pytest.raises(ValueError):
        ks._parse_json("no json here")


@pytest.mark.asyncio
async def test_missing_model_config_becomes_a_plain_message(monkeypatch):
    from app.services import ai_reply

    async def boom(*a, **k):
        raise RuntimeError("ai_reply_model not configured for this client")

    monkeypatch.setattr(ai_reply, "_llm_chat", boom)
    with pytest.raises(ks.SortError, match="no AI model is set up"):
        await ks._llm_json("s", "u", tenant_id=T, max_tokens=10)


@pytest.mark.asyncio
async def test_two_bad_parses_raise_a_sort_error(monkeypatch):
    from app.services import ai_reply

    async def garbage(*a, **k):
        return "not json"

    monkeypatch.setattr(ai_reply, "_llm_chat", garbage)
    with pytest.raises(ks.SortError, match="couldn't read the sorting result"):
        await ks._llm_json("s", "u", tenant_id=T, max_tokens=10)


# ─── contact routing and the deterministic safety net (blueprint 9B) ──────────
# A phone / hours / contact line is ROUTED to "BUSINESS HOURS AND CONTACT", never deleted.
# The say-to-the-customer sentence is offered as suggested_handover for the 8th section.

HOURS_HEADING = "BUSINESS HOURS AND CONTACT"


def _section_text(text: str, heading: str) -> str:
    from app.services.business_profile import parse
    key = {"BUSINESS HOURS AND CONTACT": "hours_contact",
           "WHAT AIRA SAYS WHEN IT BRINGS IN YOUR TEAM": "handover"}[heading]
    return parse(text).sections.get(key, "")


def test_strip_handover_lines_routes_a_phone_and_call_line_to_section_7():
    text = "ABOUT US\nWe are AstroTamil.\n\nHOW CUSTOMERS BUY\nBook on the app.\nTo talk to a person, call 98765 43210."
    cleaned, handover = ks.strip_handover_lines(text, "")
    assert "To talk to a person, call 98765 43210." in _section_text(cleaned, HOURS_HEADING)
    assert "98765" not in cleaned.split(HOURS_HEADING)[0]  # gone from where it was
    assert "Book on the app." in cleaned
    assert handover == "To talk to a person, call 98765 43210."


def test_strip_handover_lines_never_deletes_a_line_the_model_already_has_a_handover_for():
    text = "Call 98765 43210 for help."
    cleaned, handover = ks.strip_handover_lines(text, "WhatsApp us for help.")
    assert "Call 98765 43210 for help." in _section_text(cleaned, HOURS_HEADING)
    assert handover == "WhatsApp us for help."


def test_strip_handover_lines_routes_an_hours_line_to_section_7_and_offers_no_handover():
    text = "ABOUT US\nWe sell sarees.\nWe are open Monday to Saturday, 10am to 6pm."
    cleaned, handover = ks.strip_handover_lines(text, "")
    assert "open Monday to Saturday, 10am to 6pm" in _section_text(cleaned, HOURS_HEADING)
    assert "10am" not in cleaned.split(HOURS_HEADING)[0]
    assert handover == ""


def test_strip_handover_lines_appends_to_an_existing_section_7():
    text = f"{HOURS_HEADING}\nOpen 10am to 6pm.\n\nABOUT US\nWe sell sarees.\nCall us on 98765 43210."
    cleaned, _ = ks.strip_handover_lines(text, "")
    assert _section_text(cleaned, HOURS_HEADING) == "Open 10am to 6pm.\nCall us on 98765 43210."
    assert cleaned.count(HOURS_HEADING) == 1


def test_strip_handover_lines_leaves_a_line_already_in_section_7_or_8_alone():
    text = (f"{HOURS_HEADING}\nCall us on 98765 43210. Open 10am to 6pm.\n\n"
            "WHAT AIRA SAYS WHEN IT BRINGS IN YOUR TEAM\nFor complaints, call 98765 43210.")
    cleaned, handover = ks.strip_handover_lines(text, "")
    assert cleaned == text
    assert handover == ""


def test_strip_handover_lines_is_idempotent_and_loses_no_line():
    text = ("ABOUT US\nWe sell sarees.\nCall us on 98765 43210.\nOpen daily 9am to 8pm.\n\n"
            "WHAT YOU MUST NEVER DO\nNever give discounts.")
    once, _ = ks.strip_handover_lines(text, "")
    twice, _ = ks.strip_handover_lines(once, "")
    assert once == twice
    for line in (l for l in text.split("\n") if l.strip()):
        assert line in once


def test_strip_handover_lines_leaves_a_phone_number_with_no_handover_word_alone():
    text = "Our office is at 98765 43210 Anna Salai."  # an address, not a handover line
    cleaned, handover = ks.strip_handover_lines(text, "")
    assert cleaned == text and handover == ""


def test_strip_handover_lines_on_text_with_nothing_to_route_is_unchanged():
    text = "ABOUT US\nWe sell sarees.\nSend a photo and we reply with the price."
    assert ks.strip_handover_lines(text, "") == (text, "")


def test_compile_prompt_routes_contact_lines_instead_of_banning_them():
    assert "BUSINESS HOURS AND CONTACT" in ks._COMPILE_SYSTEM
    assert "must NEVER appear in the Description" not in ks._COMPILE_SYSTEM
    assert "WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM" in ks._COMPILE_SYSTEM
    assert "WHAT AIRA SAYS" not in ks._COMPILE_SYSTEM
    assert '"handover"' in ks._COMPILE_SYSTEM  # the say-sentence still comes back in this key


@pytest.mark.asyncio
async def test_enforce_section_limits_never_drops_a_phone_number_when_condensing_section_7(monkeypatch):
    async def lossy(system, user, *, tenant_id, max_tokens):
        return {"text": "Open daily."}  # shorter, but the number is gone

    monkeypatch.setattr(ks, "_llm_json", lossy)
    long_contact = "Open daily from nine in the morning until late evening, all week. " * 6 + "Call 98765 43210."
    text = f"{HOURS_HEADING}\n{long_contact}"
    result = await ks.enforce_section_limits(T, text)
    assert "98765 43210" in result


@pytest.mark.asyncio
async def test_run_sort_stores_the_compiled_handover(env, monkeypatch):
    fake_model(monkeypatch, labels=lambda sid, text: ("RULE", []), handover="Reach us on WhatsApp for help.")
    doc = add_doc(env.db)
    review = await _sort(env, doc, source_text=RULES)
    assert review["suggested_handover"] == "Reach us on WhatsApp for help."


@pytest.mark.asyncio
async def test_run_sort_catches_a_handover_line_the_model_left_in(env, monkeypatch):
    calls = []

    async def compile_that_leaks_a_handover_line(system, user, *, tenant_id, max_tokens):
        if system is ks._LABEL_SYSTEM:
            return {"sections": [{"id": "s1", "label": "RULE", "facts": []}]}
        calls.append(system)
        return {
            "description": "ABOUT US\nWe are AstroTamil.\n\nTo talk to a person, call 98765 43210.",
            "conflicts": [],
            "handover": "",
        }

    monkeypatch.setattr(ks, "_llm_json", compile_that_leaks_a_handover_line)
    doc = add_doc(env.db)
    # The line must come from the file: a suggested contact the file doesn't contain
    # is treated as invented and never offered (verified_handover).
    review = await _sort(env, doc, source_text=RULES + "\nTo talk to a person, call 98765 43210.")
    # Routed to section 7, never deleted, and still offered as the suggested say-sentence.
    assert "To talk to a person, call 98765 43210." in _section_text(review["proposed_description"], HOURS_HEADING)
    assert review["suggested_handover"] == "To talk to a person, call 98765 43210."


# ─── enforce_section_limits ────────────────────────────────────────────────────

_LONG_HOW_TO_BUY = "buy now " * 65  # 130 words, over the 60-word how_to_buy limit


@pytest.mark.asyncio
async def test_enforce_section_limits_condenses_only_the_section_over_limit(monkeypatch):
    text = f"ABOUT US\nWe are AstroTamil.\n\nHOW CUSTOMERS BUY\n{_LONG_HOW_TO_BUY.strip()}"
    seen_headings = []

    async def condense(system, user, *, tenant_id, max_tokens):
        seen_headings.append(user.splitlines()[0])
        return {"text": "Book on the app."}

    monkeypatch.setattr(ks, "_llm_json", condense)
    result = await ks.enforce_section_limits(T, text)
    assert seen_headings == ["SECTION: HOW CUSTOMERS BUY"]
    assert "Book on the app." in result
    assert "We are AstroTamil." in result  # untouched section survives as-is


@pytest.mark.asyncio
async def test_enforce_section_limits_leaves_sections_within_limit_alone(monkeypatch):
    text = "ABOUT US\nWe are AstroTamil."

    async def boom(*a, **k):
        raise AssertionError("should not call the model when nothing is over limit")

    monkeypatch.setattr(ks, "_llm_json", boom)
    assert await ks.enforce_section_limits(T, text) == text


@pytest.mark.asyncio
async def test_enforce_section_limits_keeps_the_shorter_version_when_condense_fails_to_fit(monkeypatch):
    text = f"HOW CUSTOMERS BUY\n{_LONG_HOW_TO_BUY.strip()}"

    async def condense_but_still_too_long(system, user, *, tenant_id, max_tokens):
        return {"text": _LONG_HOW_TO_BUY.strip() + " buy"}  # longer than the original

    monkeypatch.setattr(ks, "_llm_json", condense_but_still_too_long)
    result = await ks.enforce_section_limits(T, text)
    assert result == text  # the original (shorter) text wins


@pytest.mark.asyncio
async def test_enforce_section_limits_preserves_other_text_untouched(monkeypatch):
    text = "ABOUT US\nWe are AstroTamil.\n\nRANDOM SECTION\nOdd leftover text."

    async def boom(*a, **k):
        raise AssertionError("nothing is over limit here")

    monkeypatch.setattr(ks, "_llm_json", boom)
    result = await ks.enforce_section_limits(T, text)
    assert result == text


# ─── Suggested handover line must never carry an invented contact (2026-09-24) ──

def test_suggested_handover_with_invented_number_is_replaced_by_the_source_line():
    # Live eval: the model suggested 9840012345; the file says 97890 33445.
    from app.services.knowledge_sort import verified_handover
    source = ("Timings 10am to 9pm.\n"
              "If a client wants to speak to the manager, share Divya's number, 97890 33445, and let her handle it.")
    got = verified_handover("Please reach out to her directly at 9840012345.", source)
    assert "9840012345" not in got
    assert "97890 33445" in got


def test_suggested_handover_without_contact_prefers_the_source_line_with_the_number():
    from app.services.knowledge_sort import verified_handover
    source = "For staff concerns, call Mr. Ganesan on 94430 11223."
    assert "94430 11223" in verified_handover("Please contact Mr. Ganesan directly.", source)


def test_verified_model_handover_is_kept_when_the_source_has_no_phone_line():
    from app.services.knowledge_sort import verified_handover
    source = "If they need help, tell them to use the Support option in the app."
    line = "Use the Support option in the app."
    assert verified_handover(line, source) == line


def test_unverifiable_handover_and_no_source_line_gives_empty():
    from app.services.knowledge_sort import verified_handover
    assert verified_handover("Call us on 90000 00000.", "We sell sarees online.") == ""


def test_handover_sentence_found_for_share_and_give_number_phrasings():
    from app.services.knowledge_sort import verified_handover
    neet = ("If a parent wants to meet the academy director in person or has a serious complaint "
            "about a teacher, share the office number 94430 11223 and tell them to ask for Mr. Ganesan.")
    saree = ("If a customer has a serious complaint, like a wrong item received or damaged in transit, "
             "give them Meena's number directly, 98407 65432, she handles all after-sales issues personally.")
    assert "94430 11223" in verified_handover("", neet)
    assert "98407 65432" in verified_handover("", saree)


# ─── A labelling answer that runs out of room (kelirsm, 2026-12-03); see _LABEL_BATCH_CHARS ───

def _sections(n, chars=900):
    return [Section(id=f"s{i}", text=f"Section {i}. " + "x" * chars) for i in range(1, n + 1)]


@pytest.mark.asyncio
async def test_unreadable_label_answer_splits_the_batch(monkeypatch):
    calls = []

    async def cramped(system, user, *, tenant_id, max_tokens):
        ids = section_ids(user)
        calls.append(ids)
        if len(ids) > 3:  # the model runs out of room on more than 3 sections
            raise ks.UnreadableResultError()
        return {"sections": [{"id": i, "label": "FACT", "facts": []} for i in ids]}

    monkeypatch.setattr(ks, "_llm_json", cramped)
    labels = await ks.label_sections(T, _sections(6))
    assert sorted(labels) == ["s1", "s2", "s3", "s4", "s5", "s6"]
    assert calls == [["s1", "s2", "s3", "s4", "s5", "s6"], ["s1", "s2", "s3"], ["s4", "s5", "s6"]]


@pytest.mark.asyncio
async def test_one_unreadable_section_still_fails_plainly(monkeypatch):
    async def garbage(system, user, *, tenant_id, max_tokens):
        raise ks.UnreadableResultError()

    monkeypatch.setattr(ks, "_llm_json", garbage)
    with pytest.raises(ks.SortError, match="couldn't read the sorting result"):
        await ks.label_sections(T, _sections(1))


@pytest.mark.asyncio
async def test_missing_model_never_splits(monkeypatch):
    calls = []

    async def no_model(system, user, *, tenant_id, max_tokens):
        calls.append(1)
        raise ks.SortError(ks.NO_MODEL_MESSAGE)

    monkeypatch.setattr(ks, "_llm_json", no_model)
    with pytest.raises(ks.SortError, match="no AI model is set up"):
        await ks.label_sections(T, _sections(6))
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_cut_off_model_answer_is_recovered_by_splitting(monkeypatch):
    """End to end through the real _llm_json and parser: only the model is faked."""
    from app.services import ai_reply

    async def runs_out_of_room(messages, **kw):
        ids = section_ids(messages[1]["content"])
        full = json.dumps({"sections": [{"id": i, "label": "FACT", "facts": [], "note": "prices"} for i in ids]})
        return full if len(ids) <= 3 else full[:-40]  # stops mid-entry, like a token cap

    monkeypatch.setattr(ai_reply, "_llm_chat", runs_out_of_room)
    labels = await ks.label_sections(T, _sections(5))
    assert sorted(labels) == ["s1", "s2", "s3", "s4", "s5"]


@pytest.mark.asyncio
async def test_split_survives_a_half_whose_sections_is_not_a_list(monkeypatch):
    async def odd(system, user, *, tenant_id, max_tokens):
        ids = section_ids(user)
        if len(ids) > 2:
            raise ks.UnreadableResultError()
        if "s1" in ids:
            return {"sections": {"id": "s1", "label": "FACT"}}  # an object where a list belongs
        return {"sections": [{"id": i, "label": "RULE", "facts": []} for i in ids]}

    monkeypatch.setattr(ks, "_llm_json", odd)
    labels = await ks.label_sections(T, _sections(4))
    assert sorted(labels) == ["s3", "s4"]


def test_label_batches_hold_six_thousand_chars():
    batches = list(ks._batches(_sections(13, chars=980), ks._LABEL_BATCH_CHARS, size=lambda s: len(s.text)))
    assert [len(b) for b in batches] == [6, 6, 1]


# ─── Naming the cause of an unreadable answer (the sort gate counts failures by kind) ───

@pytest.mark.parametrize("raw, cut", [
    ('{"sections": [{"id": "s1", "label": "FACT", "facts": ["Price is 29', True),
    ('```json\n{"sections": [{"id": "s1"', True),
    ('{"sections": []}', False),
    ("Sorry, I can't help with that.", False),
    ("", False),
    (None, False),
])
def test_looks_cut_off(raw, cut):
    assert ks._looks_cut_off(raw) is cut


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, cut", [('{"sections": [{"id": "s1", "facts": ["Price', True), ("No.", False)])
async def test_unreadable_answer_says_whether_it_was_cut_off(monkeypatch, answer, cut):
    from app.services import ai_reply

    async def model(messages, **kw):
        return answer

    monkeypatch.setattr(ai_reply, "_llm_chat", model)
    with pytest.raises(ks.UnreadableResultError) as e:
        await ks._llm_json("sys", "user", tenant_id=T, max_tokens=100)
    assert e.value.cut_off is cut
    assert str(e.value) == ks.UnreadableResultError.message


def test_fail_kind():
    assert ks._fail_kind(ks.UnreadableResultError(cut_off=True)) == "answer_cut_off"
    assert ks._fail_kind(ks.UnreadableResultError()) == "answer_unreadable"
    assert ks._fail_kind(ks.SortError(ks.NO_MODEL_MESSAGE)) is None
    assert ks._fail_kind(ks.NotFoundError()) is None
    assert ks._fail_kind(ValueError("x")) == "internal:ValueError"


# ─── The big fact-heavy file (kelirsm, 3 Dec 2026) ───────────────────────────────────
# A capped model: it echoes every sentence back as a fact, and its answer stops dead at the token
# cap. That is what made a 32,286-char file unsortable when a batch held 12,000 chars.

def _fact_heavy_sections(n=50, chars=980):
    line = "The Rahu Ketu peyarchi report costs 499 rupees and is delivered in 2 days. "
    return [Section(id=f"s{i}", text=(f"Price list {i}. " + line * 20)[:chars].rstrip()) for i in range(1, n + 1)]


def _capped_model(monkeypatch, chars_per_token):
    from app.services import ai_reply

    calls: list[int] = []

    async def model(messages, *, max_tokens, **kw):
        user = messages[1]["content"]
        calls.append(len(section_ids(user)))
        entries = [
            {"id": sid, "label": "MIXED", "facts": [f.strip() for f in text.split(". ") if f.strip()], "note": "prices"}
            for sid, text in re.findall(r"<<(s\d+)>>\n(.*?)(?=\n\n<<s\d+>>|\Z)", user, flags=re.S)
        ]
        return json.dumps({"sections": entries})[: int(max_tokens * chars_per_token)]

    monkeypatch.setattr(ai_reply, "_llm_chat", model)
    return calls


@pytest.mark.asyncio
# 3.6 chars per token: measured on the kelirsm file (answer cut at 9,148 chars with a 2,500-token cap).
# 1.2: a script that costs three times the tokens per character.
@pytest.mark.parametrize("chars_per_token", [3.6, 1.2])
async def test_a_big_fact_heavy_file_always_sorts(monkeypatch, chars_per_token):
    _capped_model(monkeypatch, chars_per_token)
    sections = _fact_heavy_sections()
    assert sum(len(s.text) for s in sections) >= 48_000  # just under the 50,000-char upload cap
    labels = await ks.label_sections(T, sections)
    assert len(labels) == 50
    assert all(label.label == "MIXED" and label.facts for label in labels.values())


@pytest.mark.asyncio
async def test_a_full_batch_echoed_in_full_fits_the_answer_cap(monkeypatch):
    """Raising _LABEL_BATCH_CHARS, or lowering the labelling max_tokens, without the other fails here."""
    calls = _capped_model(monkeypatch, 3.6)
    sections = _fact_heavy_sections()
    batches = list(ks._batches(sections, ks._LABEL_BATCH_CHARS, size=lambda s: len(s.text)))
    await ks.label_sections(T, sections)
    assert calls == [len(b) for b in batches]  # one call per batch: nothing was cut off, nothing was split


# ─── Review fixes: the kind of a failure must be steady, and must not blame us for the client's AI account ───

@pytest.mark.parametrize("raw, cut", [
    ('{"sections": [{"id": "s1", "facts": []}', True),          # stops right after an inner object closes
    ('{"sections": [{"id": "s1", "note": "ends with a brace }', True),  # the brace is inside a string
    ('{"note": "say \\"hi\\" {ok}"}', False),
    ('{"sections": []}\nHope that helps!', False),
])
def test_looks_cut_off_goes_by_whether_the_object_was_closed(raw, cut):
    assert ks._looks_cut_off(raw) is cut


@pytest.mark.parametrize("status, kind", [
    (401, None), (402, None), (403, None), (404, None), (429, None),  # the client's own key, credits, model or rate limit
    (500, "internal:HTTPStatusError"), (503, "internal:HTTPStatusError"),
])
def test_fail_kind_does_not_count_the_clients_own_ai_account_problems(status, kind):
    import httpx

    request = httpx.Request("POST", "https://ai.invalid/v1")
    exc = httpx.HTTPStatusError("refused", request=request, response=httpx.Response(status, request=request))
    assert ks._fail_kind(exc) == kind
