from app.services.description_diff import lines_of, normalize, normalize_text


def test_lines_of_ignores_one_trailing_newline_and_normalises_endings():
    assert lines_of("a\r\nb\n") == ["a", "b"]
    assert lines_of("a\n\n") == ["a", ""]
    assert lines_of("") == []


def test_normalize_collapses_spacing():
    assert normalize("  Never   predict. ") == "Never predict."
    assert normalize(None) == ""


def test_normalize_text_ignores_blank_lines_and_spacing():
    assert normalize_text("A  line.\n\n\nB.") == normalize_text("A line.\nB.  ")
    assert normalize_text("A.") != normalize_text("B.")
