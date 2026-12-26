import json
from unittest.mock import MagicMock

import pytest

from app.companion import memory_lab as lab


def event(**changes):
    return dict(dict(contractVersion=lab.VERSION, tenantId="a", traceId="c"*32, stage="final_reply",
                     engine="ninai", configurationVersion="unified", chatSource="playground",
                     outcome="passed", at="2026-12-22T12:00:00+00:00"), **changes)


def test_reader_returns_only_explicit_verified_grades(monkeypatch,tmp_path):
    path = tmp_path/"reviews.json"
    monkeypatch.setenv("MEMORY_LAB_REVIEWS_FILE",str(path))
    rows = [event(),event(traceId="a"*32),event(stage="storage"),event(outcome="failed"),
            event(configurationVersion="card_v2"),event(chatSource="connected_api")]
    db = MagicMock()
    db.__enter__.return_value.execute.return_value.fetchall.return_value = list(enumerate(rows,1))
    monkeypatch.setattr(lab,"_db",lambda tenant:db)

    def read():
        return [r.get("verdict") for r in lab.read_page("a",0,100)["events"]]

    assert read()==[None]*6
    path.write_text("{")
    assert read()==[None]*6
    key = lab.review_key(rows[0])
    other = lab.review_key(event(tenantId="b"))
    assert key != other
    for value in ("correct","incorrect","inconclusive","raw note",None,[],True):
        path.write_text(json.dumps({key:value,other:"incorrect"}))
        assert read()==[value if value in ("correct","incorrect","inconclusive") else None]+[None]*5
    assert all("verdict" not in r for r in rows)


def test_producer_cannot_self_grade():
    with pytest.raises(ValueError):
        lab._check_row(event(verdict="correct"),"a")


def test_publish_matches_answer_trace_only(tmp_path):
    from evals.companion_memory.staging_review import assemble

    root = tmp_path/"test"/"ninai"
    root.mkdir(parents=True)
    (root/"result.json").write_text(json.dumps({"trace":"c"*32}))
    rows = [event(traceId="d"*32,eventId="1"),event(eventId="2")]
    page = {"events":rows,"tenantId":"a","hasMore":False}
    (root/"events.json").write_text(json.dumps(page))
    events, grades = assemble(tmp_path, {"c"*32:"incorrect"})
    assert len(events)==2 and grades=={lab.review_key(rows[1]):"incorrect"}
    with pytest.raises(ValueError, match="Unmatched"):
        assemble(tmp_path, {"d"*32:"correct"})
    with pytest.raises(ValueError, match="Invalid grade"):
        assemble(tmp_path, {"c"*32:"passed"})
    rows.append(event(eventId="3",at="2026-12-22T12:00:01+00:00"))
    (root/"events.json").write_text(json.dumps(page))
    with pytest.raises(ValueError, match="Duplicate"):
        assemble(tmp_path, {"c"*32:"correct", "d"*32:"correct"})
    rows.pop()
    rows[1]["tenantId"] = "b"
    (root/"events.json").write_text(json.dumps(page))
    with pytest.raises(ValueError):
        assemble(tmp_path, {"c"*32:"correct"})
