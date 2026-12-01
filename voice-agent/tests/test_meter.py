from conftest import Clock
from meter import MAX_TURN_CHARS, MAX_TURNS, Meter


def make(**kw):
    c = Clock()
    return Meter(clock=c, **kw), c


def test_reply_times_avg_and_max():
    m, c = make()
    for gap in (0.9, 2.1):
        m.user_stopped(); c.t += gap; m.ai_started(); m.ai_stopped()
    r = m.report("full", "gem")
    assert (r["reply_ms_avg"], r["reply_ms_max"], r["replies"]) == (1500, 2100, 2)


def test_greeting_counts_as_reply_but_has_no_time():
    m, _ = make()
    m.ai_started()
    r = m.report("full", "gem")
    assert r["replies"] == 1 and r["reply_ms_avg"] is None and r["reply_ms_max"] is None


def test_interruption_counted_once_per_ai_utterance():
    m, _ = make()
    m.ai_started(); m.interrupted(); m.user_started(); m.user_started()
    assert m.interruptions == 1
    m.ai_stopped(); m.ai_started(); m.user_started()
    assert m.interruptions == 2


def test_talking_when_ai_is_silent_is_not_an_interruption():
    m, _ = make()
    m.user_started(); m.interrupted()
    assert m.interruptions == 0


def test_cut_off_only_when_ai_was_speaking():
    m, _ = make(); m.ai_started(); m.person_left()
    assert m.cut_off is True
    m2, _ = make(); m2.ai_started(); m2.ai_stopped(); m2.person_left()
    assert m2.cut_off is False


def test_transcript_joins_pieces_and_caps():
    m, _ = make()
    m.add_text("ai", "Vanakkam"); m.add_text("ai", "Ravi"); m.add_text("person", "yes")
    assert m.transcript == [{"role": "ai", "text": "Vanakkam Ravi"}, {"role": "person", "text": "yes"}]
    m2, _ = make()
    for i in range(MAX_TURNS + 50):
        m2.add_text("ai" if i % 2 else "person", f"t{i}")
    assert len(m2.transcript) == MAX_TURNS
    m2.add_text("x", "y" * 2000)
    m3, _ = make(); m3.add_text("ai", "y" * 2000)
    assert len(m3.transcript[0]["text"]) == MAX_TURN_CHARS


def test_report_modes():
    m, _ = make(); m.add_text("person", "send details"); m.add_text("ai", "ok")
    assert m.report("full", "g")["transcript"] and m.report("full", "g")["summary"]
    s = m.report("summary", "g")
    assert s["transcript"] is None and s["summary"] == "Person said: send details"
    n = m.report("none", "g")
    assert n["transcript"] is None and n["summary"] is None


def test_none_mode_keeps_no_text():
    m, _ = make(keep_text=False); m.add_text("person", "secret talk")
    assert m.transcript == []


def test_tokens_failure_and_seconds():
    m, c = make()
    m.add_usage(5400, 2100); m.add_usage(100, 50); m.fail("x" * 500); c.t += 212.4
    r = m.report("full", "models/gemini-3.8-live")
    assert (r["input_tokens"], r["output_tokens"], r["seconds"]) == (5500, 2150, 212)
    assert r["failed"] and len(r["failure_reason"]) == 200 and r["model"] == "models/gemini-3.8-live"
