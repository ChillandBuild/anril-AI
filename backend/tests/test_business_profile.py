"""Tests for business profile parsing, rendering, validation and the missing-heading hints."""

import pytest
from unittest.mock import AsyncMock, patch

from app.services.business_profile import (
    Section, SECTIONS, HARD_WORD_LIMIT, parse, render, word_count, is_structured,
    validate, warnings, missing_headings, blank_profile, _SECTION_BY_KEY, HEADING_ALIASES,
)


def test_sections_are_defined():
    """Verify the 8 sections exist in order."""
    assert len(SECTIONS) == 8
    keys = [s.key for s in SECTIONS]
    assert keys == ["about", "how_to_buy", "who", "voice", "job", "never", "hours_contact", "handover"]
    
    # Check each section has required fields
    for section in SECTIONS:
        assert section.heading  # uppercase
        assert section.label    # display name
        assert section.hint     # user hint
        assert section.word_limit > 0


def test_parse_empty_text():
    """Parse of empty text returns empty sections and other."""
    result = parse("")
    assert result.sections == {}
    assert result.other == ""


def test_parse_single_section():
    """Parse recognizes a heading and captures text under it."""
    text = "ABOUT US\nWe sell widgets"
    result = parse(text)
    assert result.sections.get("about") == "We sell widgets"
    assert result.other == ""


def test_parse_multiple_sections():
    """Parse splits multiple sections correctly."""
    text = """ABOUT US
We sell widgets.

HOW CUSTOMERS BUY
Call or visit."""
    result = parse(text)
    assert result.sections.get("about") == "We sell widgets."
    assert result.sections.get("how_to_buy") == "Call or visit."


def test_parse_heading_with_colon():
    """Headings with trailing colon are recognized."""
    text = "ABOUT US:\nWe sell."
    result = parse(text)
    assert result.sections.get("about") == "We sell."


def test_parse_alias_heading():
    """Old heading aliases are mapped to new section keys."""
    # "WHAT WE OFFER" -> "about"
    text = "WHAT WE OFFER\nWidgets galore"
    result = parse(text)
    assert result.sections.get("about") == "Widgets galore"
    
    # "GREETINGS AND CLOSINGS" -> "voice"
    text = "GREETINGS AND CLOSINGS\nHi there!"
    result = parse(text)
    assert result.sections.get("voice") == "Hi there!"


def test_parse_pre_heading_text_goes_to_other():
    """Text before any heading goes to 'other'."""
    text = "Some intro\nABOUT US\nWe sell"
    result = parse(text)
    assert result.other == "Some intro"
    assert result.sections.get("about") == "We sell"


def test_parse_unknown_heading_goes_to_other():
    """Unknown heading lines go to 'other'."""
    text = "UNKNOWN HEADING\nSome text"
    result = parse(text)
    assert "UNKNOWN HEADING" in result.other


def test_parse_multiple_blocks_same_section():
    """Multiple blocks for one section are joined."""
    text = """ABOUT US
First line.

ABOUT US
Second part."""
    result = parse(text)
    text_val = result.sections.get("about") or ""
    assert "First line." in text_val
    assert "Second part." in text_val


def test_render_empty_sections():
    """Render of empty sections returns empty string."""
    result = render({}, "")
    assert result == ""


def test_render_single_section():
    """Render outputs section heading and text."""
    sections = {"about": "We sell widgets"}
    result = render(sections)
    assert "ABOUT US" in result
    assert "We sell widgets" in result


def test_render_in_sections_order():
    """Render outputs sections in SECTIONS order, not insertion order."""
    sections = {
        "never": "No refunds",
        "about": "We sell",
    }
    result = render(sections)
    # about comes before never in SECTIONS
    assert result.index("ABOUT US") < result.index("WHAT YOU MUST NEVER DO")


def test_render_with_other_text():
    """Render appends 'other' text at the end."""
    sections = {"about": "We sell"}
    result = render(sections, "Free shipping")
    assert "Free shipping" in result
    # Other is appended but will be part of last section when re-parsed
    assert result.endswith("Free shipping")


def test_round_trip_parse_render():
    """parse(render(parse(x))) == parse(x) for structured content."""
    original = """ABOUT US
We are a widget shop.

HOW CUSTOMERS BUY
Call us."""
    
    parsed1 = parse(original)
    rendered = render(parsed1.sections, parsed1.other)
    parsed2 = parse(rendered)
    
    assert parsed1.sections == parsed2.sections
    assert parsed1.other == parsed2.other


def test_word_count():
    """word_count splits on whitespace."""
    assert word_count("") == 0
    assert word_count("one") == 1
    assert word_count("one two three") == 3
    assert word_count("  spaced  out  ") == 2


def test_is_structured_with_sections_no_other():
    """is_structured is True when sections exist and no pre-section other text."""
    sections = {"about": "We sell"}
    text = render(sections)
    assert is_structured(text) is True


def test_is_structured_with_pre_section_text():
    """is_structured is False when pre-section text exists."""
    # Create text with content before any heading
    text = "Some intro\nABOUT US\nWe sell"
    assert is_structured(text) is False


def test_is_structured_empty():
    """is_structured is False for empty text."""
    assert is_structured("") is False


def test_validate_empty():
    """validate of empty sections and other returns no errors."""
    errors = validate({}, "")
    assert errors == []


def test_validate_unknown_key():
    """validate rejects unknown section keys."""
    errors = validate({"unknown_key": "text"}, "")
    assert any("Unknown section" in e for e in errors)


def test_validate_total_word_count_under_limit():
    """validate passes when total words <= HARD_WORD_LIMIT."""
    # 3 words total, limit is 1,000
    sections = {"about": "one two three"}
    errors = validate(sections)
    assert errors == []


def test_validate_total_word_count_exceeds_limit():
    """validate rejects when total words > HARD_WORD_LIMIT."""
    # Create a section with more than 1,000 words
    text = " ".join(["word"] * (HARD_WORD_LIMIT + 10))
    sections = {"about": text}
    errors = validate(sections)
    assert any("Total is" in e and "words" in e and str(HARD_WORD_LIMIT) in e for e in errors)


def test_warnings_empty():
    """warnings of empty sections returns empty list."""
    warns = warnings({})
    assert warns == []


def test_warnings_per_section_over_limit():
    """warnings lists sections exceeding their word limit."""
    # "about" has target 112; add 130 words
    text = " ".join(["word"] * 130)
    sections = {"about": text}
    warns = warnings(sections)
    
    assert len(warns) == 1
    assert warns[0]["key"] == "about"
    assert warns[0]["words"] == 130
    assert warns[0]["limit"] == 112


def test_warnings_multiple_sections():
    """warnings lists multiple sections over their limits."""
    sections = {
        "about": " ".join(["word"] * 130),  # 130 words, target 112
        "how_to_buy": " ".join(["word"] * 90),  # 90 words, target 84
    }
    warns = warnings(sections)
    
    assert len(warns) == 2
    keys = {w["key"] for w in warns}
    assert keys == {"about", "how_to_buy"}


def test_heading_aliases_mapped():
    """All heading aliases map to known section keys."""
    for alias, key in HEADING_ALIASES.items():
        assert key in _SECTION_BY_KEY, f"Alias '{alias}' maps to unknown key '{key}'"


def test_unknown_heading_after_a_section_goes_to_other_not_the_section():
    # Real Astro Tamil shape: handover rules under a heading that is not a section.
    from app.services.business_profile import parse
    text = "WHAT YOU MUST NEVER DO\n- Never guess.\n\nHAND OVER TO A PERSON WHEN\n- They ask for a human."
    parsed = parse(text)
    assert parsed.sections["never"] == "- Never guess."
    assert "HAND OVER TO A PERSON WHEN" in parsed.other
    assert "- They ask for a human." in parsed.other


def test_bullet_in_capitals_is_not_treated_as_a_heading():
    from app.services.business_profile import parse
    parsed = parse("ABOUT US\n- WE SELL SAREES ONLINE\nMore text")
    assert parsed.sections["about"] == "- WE SELL SAREES ONLINE\nMore text"
    assert parsed.other == ""


# ─── 8 sections: hours_contact and handover (blueprint 9B) ─────────────────────

def test_new_sections_have_the_agreed_headings_and_limits():
    hours = _SECTION_BY_KEY["hours_contact"]
    handover = _SECTION_BY_KEY["handover"]
    assert (hours.heading, hours.word_limit) == ("BUSINESS HOURS AND CONTACT", 84)
    assert (handover.heading, handover.word_limit) == ("WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM", 70)


def test_section_limits_stay_inside_the_hard_cap():
    assert sum(s.word_limit for s in SECTIONS) <= HARD_WORD_LIMIT


def test_parse_reads_the_two_new_headings():
    text = (
        "ABOUT US\nWe sell sarees.\n\n"
        "BUSINESS HOURS AND CONTACT\nOpen 10am to 6pm. Call 98765 43210.\n\n"
        "WHAT AIRA SAYS WHEN IT BRINGS IN YOUR TEAM\nOur team will reply here shortly."
    )
    parsed = parse(text)
    assert parsed.sections["hours_contact"] == "Open 10am to 6pm. Call 98765 43210."
    assert parsed.sections["handover"] == "Our team will reply here shortly."
    assert parsed.other == ""


def test_render_puts_the_new_sections_last_in_order_and_round_trips():
    sections = {
        "handover": "Team will reply here.",
        "hours_contact": "Open 10am to 6pm.",
        "about": "We sell sarees.",
    }
    text = render(sections)
    assert text.index("ABOUT US") < text.index("BUSINESS HOURS AND CONTACT") < text.index(
        "WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM")
    assert parse(text).sections == sections


OLD_HANDOVER = "WHAT AIRA SAYS WHEN IT BRINGS IN YOUR TEAM"
NEW_HANDOVER = "WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM"


def test_a_description_with_the_old_aira_handover_heading_still_parses_the_same():
    body = "ABOUT US\nWe sell sarees.\n\n{h}\nOur team will reply here shortly."
    old, new = parse(body.format(h=OLD_HANDOVER)), parse(body.format(h=NEW_HANDOVER))
    assert old == new
    assert new.sections["handover"] == "Our team will reply here shortly."
    assert new.other == ""


def test_the_old_handover_heading_is_seen_even_when_empty():
    from app.services.business_profile import heading_keys, section_key_for_heading
    assert section_key_for_heading(OLD_HANDOVER) == "handover"
    assert section_key_for_heading(OLD_HANDOVER.title()) == "handover"
    assert heading_keys(f"ABOUT US\nx\n\n{OLD_HANDOVER}\n") == {"about", "handover"}
    assert parse(f"ABOUT US\nx\n\n{OLD_HANDOVER}\n").sections["handover"] == ""


def test_rendering_a_description_that_had_the_old_heading_writes_the_new_one():
    text = render(parse(f"{OLD_HANDOVER}\nTeam will reply.").sections)
    assert text == f"{NEW_HANDOVER}\nTeam will reply."


def test_validate_accepts_the_new_keys():
    assert validate({"hours_contact": "Open 10am.", "handover": "Team replies here."}, "") == []


def test_warnings_use_the_new_section_limits():
    warns = warnings({"handover": "word " * 71, "hours_contact": "word " * 85})
    assert {(w["key"], w["limit"]) for w in warns} == {("handover", 70), ("hours_contact", 84)}


def test_heading_keys_reports_a_present_but_empty_heading():
    from app.services.business_profile import heading_keys
    text = "ABOUT US\nx\n\nWHAT AIRA SAYS WHEN IT BRINGS IN YOUR TEAM\n"
    assert heading_keys(text) == {"about", "handover"}
    assert parse(text).sections["handover"] == ""  # the handover heading survives parse, empty
    assert heading_keys("") == set()


# ─── get_handover_line: one reader for the handover wording ────────────────────

HANDOVER_HEADING = "WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM"


def _settings(values: dict):
    return lambda key, fallback=None, tenant_id=None: values.get(key, fallback)


def _handover_line(values: dict) -> str:
    from app.services import business_profile
    with patch.object(business_profile, "get_setting", _settings(values)):
        return business_profile.get_handover_line("tenant-1")


def test_get_handover_line_returns_the_eighth_section():
    description = f"ABOUT US\nWe sell sarees.\n\n{HANDOVER_HEADING}\nOur team will reply here."
    assert _handover_line({"business_description": description}) == "Our team will reply here."


def test_get_handover_line_prefers_the_section_over_the_legacy_setting():
    description = f"{HANDOVER_HEADING}\nSection wording."
    values = {"business_description": description, "handover_line": "Legacy wording."}
    assert _handover_line(values) == "Section wording."


def test_get_handover_line_falls_back_to_legacy_only_when_no_eighth_heading():
    values = {"business_description": "ABOUT US\nWe sell sarees.", "handover_line": "Legacy wording."}
    assert _handover_line(values) == "Legacy wording."


def test_get_handover_line_falls_back_when_there_is_no_description():
    assert _handover_line({"handover_line": "Legacy wording."}) == "Legacy wording."


def test_get_handover_line_present_but_empty_section_does_not_bring_the_legacy_back():
    description = f"ABOUT US\nWe sell sarees.\n\n{HANDOVER_HEADING}\n"
    values = {"business_description": description, "handover_line": "Legacy wording."}
    assert _handover_line(values) == ""


def test_get_handover_line_is_empty_when_nothing_is_set():
    assert _handover_line({}) == ""


def test_get_handover_line_strips_whitespace():
    assert _handover_line({"handover_line": "  Legacy wording.  \n"}) == "Legacy wording."


# ─── a cleared handover section keeps its heading (owner's explicit choice) ─────

def test_render_keeps_an_explicitly_empty_handover_heading():
    text = render({"about": "We sell sarees.", "handover": ""})
    assert text == f"ABOUT US\nWe sell sarees.\n\n{HANDOVER_HEADING}"
    assert _handover_line({"business_description": text, "handover_line": "Legacy wording."}) == ""


def test_render_still_drops_other_empty_sections_and_a_handover_that_was_never_set():
    assert render({"about": "We sell sarees.", "who": "", "hours_contact": " "}) == "ABOUT US\nWe sell sarees."
    assert HANDOVER_HEADING not in render({"about": "x"})
    assert _handover_line({"business_description": render({"about": "x"}), "handover_line": "Legacy."}) == "Legacy."


def test_parse_render_round_trip_keeps_the_empty_handover_heading():
    text = f"ABOUT US\nWe sell sarees.\n\n{HANDOVER_HEADING}"
    parsed = parse(text)
    assert parsed.sections == {"about": "We sell sarees.", "handover": ""}
    assert render(parsed.sections, parsed.other) == text


def test_an_empty_handover_heading_adds_no_words_and_no_validation_errors():
    parsed = parse(f"ABOUT US\nWe sell sarees.\n\n{HANDOVER_HEADING}")
    assert validate(parsed.sections, parsed.other) == []
    assert sum(word_count(t) for t in parsed.sections.values()) == 3


def test_empty_handover_heading_alone_is_not_structured():
    from app.services.business_profile import is_structured
    assert is_structured(HANDOVER_HEADING) is False


# ─── Task 9: one box, 1,000 words, missing-heading hints ───────────────────────

def test_limit_is_1000():
    assert HARD_WORD_LIMIT == 1000


def test_section_targets_are_the_agreed_numbers():
    assert {s.key: s.word_limit for s in SECTIONS} == {
        "about": 112, "how_to_buy": 84, "who": 84, "voice": 168,
        "job": 168, "never": 112, "hours_contact": 84, "handover": 70}


def test_validate_message_uses_the_1000_limit():
    errors = validate({"about": "word " * 1001})
    assert errors == ["Total is 1001 words; the limit is 1000."]


def test_missing_headings_lists_labels_in_section_order():
    text = "ABOUT US\nWe sell sarees.\n\nHOW TO SOUND\nWarm."
    assert missing_headings(text) == [
        "How customers buy", "Who we talk to", "Your job in every conversation",
        "Never do", "Business hours and contact", "What Anril says when it brings in your team"]


def test_missing_headings_empty_text_lists_all_eight():
    assert len(missing_headings("")) == 8


def test_a_heading_with_nothing_under_it_is_not_missing():
    assert "About us" not in missing_headings("ABOUT US\n\nHOW TO SOUND\nWarm.")


def test_an_old_alias_heading_counts_as_present():
    assert "How to sound" not in missing_headings("GREETINGS AND CLOSINGS\nHello!")


def test_blank_profile_has_all_eight_headings_each_with_an_empty_line_after():
    from app.services.business_profile import heading_keys
    text = blank_profile()
    assert missing_headings(text) == []
    assert heading_keys(text) == set(_SECTION_BY_KEY)
    lines = text.split("\n")
    for section in SECTIONS:
        i = lines.index(section.heading)
        assert lines[i + 1] == ""


def test_a_section_over_its_target_is_a_warning_not_an_error():
    sections = {"about": "word " * 200}
    assert validate(sections) == []
    assert [w["key"] for w in warnings(sections)] == ["about"]


def test_propose_conversion_is_gone():
    from app.services import business_profile
    assert not hasattr(business_profile, "propose_conversion")


def test_the_two_reworded_hints():
    assert "Settings" in _SECTION_BY_KEY["hours_contact"].hint
    assert "Prices live on the Services page." in _SECTION_BY_KEY["how_to_buy"].hint
