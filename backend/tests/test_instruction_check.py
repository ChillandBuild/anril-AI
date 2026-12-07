"""The no-AI "reads like instructions" check: counts lines that talk TO the assistant."""
from app.services.instruction_check import InstructionScore, score


def test_rulebook_flags():
    text = "\n".join(
        [
            "Never say any price",
            "Always reply in Tamil",
            "❌ Don't share the phone number",
            "You are Anril's assistant",
            "Do not promise a delivery date",
            "Respond in English if the customer writes in English",
            "You must not discuss competitors",
            "Avoid long messages",
            "Ask for the pincode first, you are not to guess",
            "Never guarantee results",
        ]
    )
    result = score(text)
    assert result.lines_total == 10
    assert result.lines_flagged == 10
    assert result.looks_like_instructions is True


def test_price_list_not_flagged():
    text = "\n".join(f"Logo design ₹{2999 + i}" for i in range(30))
    result = score(text)
    assert result.lines_total == 30
    assert result.lines_flagged == 0
    assert result.looks_like_instructions is False


def test_tanglish_tamil_words():
    for line in ("Price pathi sollatheenga", "விலை சொல்லாதீர்கள்", "Kandippa call pannunga"):
        result = score(line)
        assert result.lines_flagged == 1, line
        assert result.lines_total == 1


def test_other_listed_tamil_words_flag():
    for line in ("இதை சொல்லக் கூடாது", "பெயர் வேண்டாம்", "எப்போதும் வணக்கம் சொல்லு", "eppavum polite", "koodathu", "solla koodadhu"):
        assert score(line).lines_flagged == 1, line


def test_check_mark_bullet_is_not_an_instruction():
    # Clients use the check mark as a bullet in fact lists; only the cross is a "don't" marker.
    assert score("✅ Free delivery above ₹500").lines_flagged == 0
    assert score("❌ Free delivery on COD").lines_flagged == 1


def test_empty_text():
    assert score("") == InstructionScore(0, 0, False)
    assert score("\n  \n\n") == InstructionScore(0, 0, False)


def test_bullets_stripped_and_blank_lines_ignored():
    result = score("- Never say price\n\n* Always reply in Tamil\n• Open 10 AM\n")
    assert result.lines_total == 3
    assert result.lines_flagged == 2


def test_line_counts_once_even_with_many_matches():
    result = score("Never, never, always avoid this. Do not. ❌")
    assert (result.lines_flagged, result.lines_total) == (1, 1)


def test_english_words_need_word_boundaries():
    # "never" inside "nevertheless", "avoidance", "alwayss" must not match
    assert score("Nevertheless the class starts at 5").lines_flagged == 0
    assert score("Tax avoidance is not our topic here").lines_flagged == 0


def test_curly_apostrophe_dont():
    assert score("Don’t share the number").lines_flagged == 1


def test_few_instruction_lines_in_a_long_fact_file_not_flagged():
    text = "\n".join([f"Course {i} fee ₹{1000 + i}" for i in range(100)] + ["Never say a rank is guaranteed"])
    assert score(text).looks_like_instructions is False


def test_mixed_file_with_enough_rules_flags():
    text = "\n".join([f"Course {i} fee ₹{1000 + i}" for i in range(30)] + [f"Never discuss topic {i}" for i in range(6)])
    assert score(text).looks_like_instructions is True


def test_threshold_boundary_is_pinned():
    from app.services.instruction_check import MIN_LINES, MIN_RATIO

    total = round(MIN_LINES / MIN_RATIO)  # exactly MIN_LINES flagged at exactly MIN_RATIO
    assert MIN_LINES / total == MIN_RATIO
    facts = [f"Fee ₹{i}" for i in range(total - MIN_LINES)]
    rules = [f"Never say {i}" for i in range(MIN_LINES)]
    at_edge = score("\n".join(facts + rules))
    assert (at_edge.lines_flagged, at_edge.lines_total) == (MIN_LINES, total)
    assert at_edge.looks_like_instructions is True
    # one line fewer flagged (same total): below both MIN_LINES and MIN_RATIO
    below = score("\n".join(facts + ["Fee ₹0"] + rules[1:]))
    assert (below.lines_flagged, below.lines_total) == (MIN_LINES - 1, total)
    assert below.looks_like_instructions is False
