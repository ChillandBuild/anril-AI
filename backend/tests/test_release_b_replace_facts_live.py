"""Replacing an old fact, through the real save path (queue, stores, Mem0) and through the chat re-read tool."""
from __future__ import annotations

import json
import re
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest

pytest.importorskip("mem0")

from app.companion.jothidar_replay import JothidarReplay, RehearsalTransport, SimulatedReceipt
from app.companion.release_b_engines import service as service_module
from app.companion.release_b_engines.contract import Owner, WriterReply
from tests.test_jothidar_replay import CUTOFF, FLASH_LITE, journal, revision, saved, snapshot  # noqa: F401
from tests.test_jothidar_replay import OWNER as REPLAY_OWNER
from tests.test_release_b_startup import NOW, Network, _configure, _save, _start, env  # noqa: F401

ENGINE = "mem0_oss"
U1 = Owner("tenant-a", "agent-1", "user-1", "conv-1")
DAY = timedelta(days=1)


class LabelNetwork(Network):
    """The scripted writer calls every "Lives in ..." a home city."""

    def handler(self, req: httpx.Request) -> httpx.Response:
        answer = super().handler(req)
        body = answer.json()
        if "choices" not in body:
            return answer
        message = body["choices"][0]["message"]
        items = json.loads(message["content"])["memory"]
        for item in items:
            item.update({"attributed_to": "user", **({"slot": "home_city"} if "Lives in" in item["text"] else {})})
        message["content"] = json.dumps({"memory": items})
        return httpx.Response(200, json=body)


def _texts(svc, owner=U1):
    return sorted(r.text for r in svc.engines[ENGINE].list_records(owner))


def _kept(svc, owner=U1):
    return [r["text"] for r in svc.service.upkeep.archived(owner)]


@pytest.fixture
def svc(env):  # noqa: F811
    started = _start(LabelNetwork())
    _configure(started, ENGINE)
    _save(started, ENGINE, "m1", "Lives in Chennai")
    _save(started, ENGINE, "m2", "Has a dog")
    return started


def test_a_new_home_city_replaces_the_old_one_in_the_live_save(svc):
    _save(svc, ENGINE, "m3", "Lives in Pune", said=NOW + DAY)
    assert _texts(svc) == ["Has a dog", "Lives in Pune"] and _kept(svc) == ["Lives in Chennai"]


def test_an_older_message_saved_later_does_not_win(svc):
    _save(svc, ENGINE, "m3", "Lives in Pune", said=NOW - DAY)
    assert _texts(svc) == ["Has a dog", "Lives in Chennai"]


def test_forget_everything_also_clears_the_replaced_copy(svc):
    _save(svc, ENGINE, "m3", "Lives in Pune", said=NOW + DAY)
    svc.service.forget_all(ENGINE, U1)
    assert _texts(svc) == [] and _kept(svc) == []


def test_a_failed_replacement_keeps_the_save_and_is_made_next_time(svc, monkeypatch):
    real = service_module.upkeep_mod.retire_replaced
    monkeypatch.setattr(service_module.upkeep_mod, "retire_replaced",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("store away")))
    _save(svc, ENGINE, "m3", "Lives in Pune", said=NOW + DAY)   # still counts as stored, never paid for twice
    assert "Lives in Pune" in _texts(svc) and "Lives in Chennai" in _texts(svc)
    monkeypatch.setattr(service_module.upkeep_mod, "retire_replaced", real)
    _save(svc, ENGINE, "m4", "Likes tea", said=NOW + 2 * DAY)
    assert _texts(svc) == ["Has a dog", "Likes tea", "Lives in Pune"]


def test_without_a_place_for_the_copy_nothing_is_removed_and_it_is_logged(svc, caplog):
    svc.service.upkeep = None
    _save(svc, ENGINE, "m3", "Lives in Pune", said=NOW + DAY)
    assert "Lives in Chennai" in _texts(svc) and "not replaced" in caplog.text


def _replay_transport():
    def respond(role, model, payload):
        if role != "writer":
            text = payload[0]
            seed = sum(text.encode()) % 97 + 1
            return SimulatedReceipt(uuid4(), model, 10, [((i * seed) % 13) / 13.0 + 0.01 for i in range(768)])
        new = payload[0][-1]["content"].split("## New Messages")[-1]
        city = re.search(r"CITY\[([^\]]+)\]", new).group(1)
        item = {"text": f"Lives in {city}", "attributed_to": "user", "slot": "home_city"}
        return SimulatedReceipt(uuid4(), model, 10, WriterReply(json.dumps({"memory": [item]}), model, 40, 12))

    return RehearsalTransport(lambda role, model, payload: 100, respond)


def _cities(replay):
    return [r.text for r in replay.engine.list_records(REPLAY_OWNER)]


@pytest.fixture
def replay(journal):  # noqa: F811
    tool = JothidarReplay(journal, _replay_transport(), writer_model_id=FLASH_LITE)
    yield tool
    tool.close()


TWO_CITIES = [("1", CUTOFF, "CITY[Chennai]"), ("2", CUTOFF + DAY, "CITY[Pune]")]


def _source(rows=TWO_CITIES):
    return snapshot([saved(number=n, at=at, text=text) for n, at, text in rows])


def test_the_re_read_keeps_only_the_newest_city(replay):
    assert replay.run(_source(), active_revision=revision)["checkpoints"] == {"done": 2}
    assert _cities(replay) == ["Lives in Pune"]
    assert [r["text"] for r in replay.upkeep.archived(REPLAY_OWNER)] == ["Lives in Chennai"]


def test_a_replacement_the_re_read_missed_in_a_crash_is_made_on_the_next_run(replay, monkeypatch):
    monkeypatch.setattr(replay, "_retire", lambda owner: None)
    replay.run(_source(), active_revision=revision)
    assert len(_cities(replay)) == 2
    monkeypatch.undo()
    assert replay.run(_source(), active_revision=revision)["processed_exchanges"] == 0
    assert _cities(replay) == ["Lives in Pune"]
