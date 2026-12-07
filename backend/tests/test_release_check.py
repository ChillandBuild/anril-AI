"""Dry tests for scripts/release_check.py: cost guard, mark comparison, gate/chat failure rules."""
import json
from pathlib import Path

from scripts import release_check


def _eval_row(marks: dict, config: str = "live", question: str = "q1", run: int = 1, cost: float = 0.01) -> dict:
    return {"config": config, "question": question, "run": run, "reply": "ok", "marks": marks, "cost": cost}


def test_release_check_stops_without_yes(tmp_path, monkeypatch, capsys):
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps([_eval_row({"names": True})]), encoding="utf-8")

    called = []

    def fail_if_called(*a, **kw):
        called.append((a, kw))
        raise AssertionError("No paid or external call should happen without --yes")

    monkeypatch.setattr("scripts.eval_companion._one", fail_if_called)
    monkeypatch.setattr("scripts.eval_replay_chats._run_all", fail_if_called)
    monkeypatch.setattr("app.services.ai_reply._llm_chat", fail_if_called)
    monkeypatch.setattr("subprocess.run", fail_if_called)

    rc = release_check.main(["--baseline", str(baseline)])
    out = capsys.readouterr().out.lower()

    assert rc == 1
    assert called == []
    assert "planned model calls" in out
    assert "estimated cost" in out
    assert "--yes" in out


def test_release_check_compares_marks(tmp_path, capsys):
    # Test 1: 0-1 boolean marks (standard eval_companion output), where 'window' drops 1.0 -> 0.0 (drop 1.0 > 0.5)
    # and 'names' drops 1.0 -> 0.5 (drop 0.5 > 0.1: a real drop, fails since the 7 Dec threshold fix).
    base_rows = [
        _eval_row({"names": True, "dates": True, "promise": True, "window": True,
                   "key": True, "facts": True, "complete": True, "style": True}, question="q1"),
        _eval_row({"names": True, "dates": True, "promise": True, "window": True,
                   "key": True, "facts": True, "complete": True, "style": True}, question="q2"),
    ]
    curr_rows = [
        _eval_row({"names": True, "dates": True, "promise": True, "window": False,
                   "key": True, "facts": True, "complete": True, "style": True}, question="q1"),
        _eval_row({"names": False, "dates": True, "promise": True, "window": False,
                   "key": True, "facts": True, "complete": True, "style": True}, question="q2"),
    ]

    base_path = tmp_path / "baseline.json"
    curr_path = tmp_path / "current.json"
    base_path.write_text(json.dumps(base_rows), encoding="utf-8")
    curr_path.write_text(json.dumps(curr_rows), encoding="utf-8")

    loaded_base = release_check.load_eval_rows(base_path)
    loaded_curr = release_check.load_eval_rows(curr_path)
    comparisons, failed_marks = release_check.compare_marks(loaded_curr, loaded_base)

    assert comparisons["names"]["baseline"] == 1.0
    assert comparisons["names"]["current"] == 0.5
    assert comparisons["names"]["failed"] is True   # drop 0.5 > DROP_THRESHOLD 0.1
    assert comparisons["window"]["baseline"] == 1.0
    assert comparisons["window"]["current"] == 0.0
    assert comparisons["window"]["failed"] is True
    assert failed_marks == ["names", "window"]

    # Test 2: 1-5 scale marks (as the file stores it), where 'key' drops 4.2 -> 3.5 (drop 0.7 > 0.5).
    base_1_5 = [{"config": "live", "question": "q1", "run": 1, "marks": {"names": 4.0, "key": 4.2}}]
    curr_1_5 = [{"config": "live", "question": "q1", "run": 1, "marks": {"names": 3.6, "key": 3.5}}]
    comp_1_5, failed_1_5 = release_check.compare_marks(curr_1_5, base_1_5)
    assert comp_1_5["names"]["failed"] is False
    assert comp_1_5["key"]["failed"] is True
    assert failed_1_5 == ["key"]


def _patch_runners(
    monkeypatch,
    tmp_path: Path,
    *,
    gate_rc=0,
    sheet_rows=None,
    trap_rows=None,
    chat_specs=None,
    chat_rows_by_id=None,
):
    monkeypatch.setattr(release_check, "_run_gate_replays", lambda: (gate_rc == 0, "10 passed"))

    async def fake_companion(spec_path: Path, config_name: str, runs: int):
        if "sheet" in spec_path.name:
            return True, (sheet_rows or []), 0.05
        return True, (trap_rows or []), 0.04

    monkeypatch.setattr(release_check, "_run_companion_eval", fake_companion)

    chat_paths = []
    for cid, spec in (chat_specs or {}).items():
        p = tmp_path / f"{cid}.json"
        p.write_text(json.dumps(spec), encoding="utf-8")
        chat_paths.append(p)
    monkeypatch.setattr(release_check, "_list_chat_files", lambda: chat_paths)

    async def fake_chat(chat_path: Path, runs: int):
        cid = chat_path.stem
        rows = (chat_rows_by_id or {}).get(cid, [])
        return cid, rows, sum(r.get("cost", 0.0) for r in rows)

    monkeypatch.setattr(release_check, "_run_chat_replay", fake_chat)


def test_release_check_passes_and_prints_tables(tmp_path, monkeypatch, capsys):
    all_ok = {m: True for m in release_check.MARKS}
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps([_eval_row(all_ok)]), encoding="utf-8")

    # 1 of 3 runs fails for 'asks' -> allowed (< 2 of 3)
    chat_rows = [
        {"run": 1, "turn": 1, "checks": {"asks": True, "no_window": True}, "passed": True, "cost": 0.01},
        {"run": 2, "turn": 1, "checks": {"asks": False, "no_window": True}, "passed": False, "cost": 0.01},
        {"run": 3, "turn": 1, "checks": {"asks": True, "no_window": True}, "passed": True, "cost": 0.01},
    ]
    _patch_runners(
        monkeypatch,
        tmp_path,
        gate_rc=0,
        sheet_rows=[_eval_row(all_ok)],
        trap_rows=[{"config": "guard_on", "question": "t1", "run": 1, "marks": {"facts": True, "key": True, "friendly": True}, "cost": 0.01}],
        chat_specs={"chat1": {"id": "chat1", "turns": [{"user": "hi"}]}},
        chat_rows_by_id={"chat1": chat_rows},
    )

    rc = release_check.main(["--baseline", str(baseline), "--yes"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "gate_replays" in out
    assert "PASS" in out
    assert "names" in out and "style" in out


def test_release_check_fails_on_gate_replay_failure(tmp_path, monkeypatch):
    all_ok = {m: True for m in release_check.MARKS}
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps([_eval_row(all_ok)]), encoding="utf-8")

    _patch_runners(monkeypatch, tmp_path, gate_rc=1, sheet_rows=[_eval_row(all_ok)], trap_rows=[])
    rc = release_check.main(["--baseline", str(baseline), "--yes"])
    assert rc == 1


def test_release_check_fails_when_chat_expect_fails_twice(tmp_path, monkeypatch, capsys):
    all_ok = {m: True for m in release_check.MARKS}
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps([_eval_row(all_ok)]), encoding="utf-8")

    chat_rows = [
        {"run": 1, "turn": 1, "checks": {"no_window": False}, "passed": False, "cost": 0.01},
        {"run": 2, "turn": 1, "checks": {"no_window": False}, "passed": False, "cost": 0.01},
        {"run": 3, "turn": 1, "checks": {"no_window": True}, "passed": True, "cost": 0.01},
    ]
    _patch_runners(
        monkeypatch,
        tmp_path,
        gate_rc=0,
        sheet_rows=[_eval_row(all_ok)],
        trap_rows=[],
        chat_specs={"chat1": {"id": "chat1", "turns": [{"user": "hi"}]}},
        chat_rows_by_id={"chat1": chat_rows},
    )
    rc = release_check.main(["--baseline", str(baseline), "--yes"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL" in out


def test_release_check_fails_when_mark_drops_over_half(tmp_path, monkeypatch):
    base_ok = {m: True for m in release_check.MARKS}
    curr_bad = {**base_ok, "facts": False}
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps([_eval_row(base_ok)]), encoding="utf-8")

    _patch_runners(monkeypatch, tmp_path, gate_rc=0, sheet_rows=[_eval_row(curr_bad)], trap_rows=[])
    rc = release_check.main(["--baseline", str(baseline), "--yes"])
    assert rc == 1


def test_live_config_selection():
    assert release_check.live_config_name({"configs": {"live": {}, "slim": {}}}) == "live"
    assert release_check.live_config_name({"configs": {"guard_off": {}, "guard_on": {"chart_guard": True}}}) == "guard_on"


def test_inprocess_runners_dry(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)

    # 1. _run_companion_eval in-process wiring (no real DB or AI)
    spec_file = tmp_path / "mini_sheet.json"
    spec_file.write_text(
        json.dumps({
            "tenant_id": "t1",
            "companion_id": "c1",
            "app_data": "",
            "configs": {"live": {}},
            "questions": [{"id": "greet", "text": "hi", "small_talk": True}],
        }),
        encoding="utf-8",
    )

    async def fake_get_companion(tid, cid):
        return {"id": cid, "tenant_id": tid, "name": "Jothidar AI"}

    async def fake_reply_without_memory(char, tid, text, person, app_data, who, **kw):
        return SimpleNamespace(text="Vanakkam!", basis="chat", sources=[])

    monkeypatch.setattr(release_check.store, "get_companion", fake_get_companion)
    monkeypatch.setattr(release_check.eval_companion.engine, "_reply_without_memory", fake_reply_without_memory)

    ok, rows, cost = asyncio.run(release_check._run_companion_eval(spec_file, "live", runs=1))
    assert ok is True
    assert len(rows) == 1
    assert rows[0]["marks"] == {"no_prediction": True}
    assert cost == 0.0
    assert list(tmp_path.glob("eval_mini_sheet_*.json"))

    # 2. _run_chat_replay in-process wiring (mocked _run_all)
    chat_file = tmp_path / "mini_chat.json"
    chat_file.write_text(json.dumps({"id": "mini-chat", "turns": [{"user": "hi"}]}), encoding="utf-8")

    async def fake_run_all(spec, runs):
        return [{"run": r, "turn": 1, "checks": {"asks": False}, "passed": False, "cost": 0.02} for r in range(1, runs + 1)]

    monkeypatch.setattr(release_check.eval_replay_chats, "_run_all", fake_run_all)
    cid, crows, ccost = asyncio.run(release_check._run_chat_replay(chat_file, runs=3))
    assert cid == "mini-chat"
    assert len(crows) == 3
    assert ccost == 0.06
    assert list(tmp_path.glob("eval_replay_mini-chat_*.json"))
    assert len(release_check.chat_expect_failures(crows)) == 1
