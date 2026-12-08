"""AstroTamil 8 Dec item 3: "இப்போ தெளிவான அறிகுறி இல்ல; next: …" went out word for word (7 of 26 replies on 7 Dec).
Code still writes and checks the one canonical line; vary_no_sign rewords it as the reply leaves, never the same way
as an earlier reply, and never with the English "next:"."""
from app.companion.packs import astrology
from app.companion.packs.astrology import NO_SIGN_LINES, vary_no_sign, window_period_problem, window_problem

SPAN = "செவ்வாய் தசை - சுக்கிரன் புத்தி, மே 2027 - ஜூலை 2028"
CANON = f"இப்போ தெளிவான அறிகுறி இல்ல; next: {SPAN}\n\nஉங்க 7-ம் இடம் கும்பம்."


def _opener(i):
    return NO_SIGN_LINES[i][0]


def test_four_wordings_first_is_todays_line():
    assert len(NO_SIGN_LINES) == 4
    assert _opener(0) == "இப்போ தெளிவான அறிகுறி இல்ல"
    assert len({o for o, _ in NO_SIGN_LINES}) == 4 and len({n for _, n in NO_SIGN_LINES}) == 4


def test_first_time_uses_wording_one_and_drops_english_next():
    out = vary_no_sign(CANON, [])
    assert out.startswith(f"{_opener(0)}; {NO_SIGN_LINES[0][1]}: {SPAN}")
    assert "next:" not in out and out.endswith("உங்க 7-ம் இடம் கும்பம்.")


def test_never_the_wording_of_an_earlier_reply():
    earlier = [f"{_opener(0)}; {NO_SIGN_LINES[0][1]}: {SPAN}"]
    assert vary_no_sign(CANON, earlier).startswith(_opener(1))


def test_all_used_picks_the_one_used_longest_ago():
    earlier = [f"{_opener(i)} ..." for i in (2, 0, 3, 1)]   # oldest first: wording 3 (index 2) is the oldest
    assert vary_no_sign(CANON, earlier).startswith(_opener(2))


def test_good_period_next_is_reworded_too():
    text = f"நல்ல வாய்ப்பு இருக்கு: செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை; next: {SPAN}"
    out = vary_no_sign(text, [])
    assert out == f"நல்ல வாய்ப்பு இருக்கு: செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை; {NO_SIGN_LINES[0][1]}: {SPAN}"


def test_a_reply_without_the_line_is_unchanged():
    text = "வாய்ப்பு அதிகம்: செவ்வாய் தசை - புதன் புத்தி, டிசம்பர் 2026 வரை"
    assert vary_no_sign(text, [_opener(0)]) == text
    assert vary_no_sign(None, []) is None


def test_checks_accept_every_wording():
    from test_companion_linked_periods import RULES, _chart
    marriage = astrology.linked_periods(_chart(), RULES[2])   # nothing running, next: சுக்கிரன் புத்தி
    profit = astrology.linked_periods(_chart(), RULES[0])     # புதன் புத்தி running: no-sign is wrong
    for opener, nxt in NO_SIGN_LINES:
        line = f"{opener}; {nxt}: {SPAN}"
        assert window_problem(line, "VERDICT") is None, opener
        assert window_period_problem(line, marriage) is None, opener
        assert window_period_problem(line, profit), opener


def test_spoken_tamil_fixes_planet_and_bhukti_spelling():
    assert astrology.spoken_tamil("சக்கிரன் புக்தி, சக்கிர தசை") == "சுக்கிரன் புத்தி, சுக்கிர தசை"
    assert astrology.spoken_tamil("சுக்கிரன் புத்தி") == "சுக்கிரன் புத்தி"   # already right: untouched


def test_unvary_gives_back_the_canonical_line():
    for i in range(4):
        assert astrology.unvary_no_sign(vary_no_sign(CANON, [_opener(j) for j in range(i)])) == CANON


def test_raw_dates_become_tamil_month_and_year():
    """Pre-push eval 8 Dec: 7 of ~510 replies showed the app's raw date ("சனி தசை - புதன் புத்தி, 2029-12-02")."""
    assert astrology.month_year_dates("நல்ல வாய்ப்பு இருக்கு: சனி தசை - சனி புத்தி, 2026-12-08 - 2029-12-02") == (
        "நல்ல வாய்ப்பு இருக்கு: சனி தசை - சனி புத்தி, டிசம்பர் 2026 - டிசம்பர் 2029")
    assert astrology.month_year_dates("அடுத்த நல்ல காலம்: சனி தசை - புதன் புத்தி, 2029-12-02") == (
        "அடுத்த நல்ல காலம்: சனி தசை - புதன் புத்தி, டிசம்பர் 2029")
    assert astrology.month_year_dates("கேது புத்தி 06-12-2026 முதல், 03/05/2027 வரை") == "கேது புத்தி டிசம்பர் 2026 முதல், மே 2027 வரை"
    assert astrology.month_year_dates("Call 1800-123-4567 or 14416.") == "Call 1800-123-4567 or 14416."   # not a date
    assert astrology.month_year_dates("Your Ketu bhukti starts 2026-12-06.") == "Your Ketu bhukti starts 2026-12-06."   # no Tamil: left


def test_finished_reply_has_no_raw_date():
    from app.companion.engine import _finish_wording
    out = _finish_wording("இப்போ தெளிவான அறிகுறி இல்ல; next: சனி தசை - புதன் புத்தி, 2029-12-02\nஉங்க ஜாதகப்படி…", None)
    assert "2029-12-02" not in out and "டிசம்பர் 2029" in out
