"""A memory-save writer answer cut off at the output limit (finish_reason "length") is never used: even when the
cut-off JSON still parses (the writer stopped after one memory), nothing is stored and the job is parked as
writer_truncated for a person to look at, not retried blind (24 Dec)."""
from __future__ import annotations

import json

import httpx
import pytest

pytest.importorskip("mem0")

from app.companion.release_b_engines.contract import Owner
from app.companion.release_b_engines.contract import Exchange
from tests.test_release_b_startup import NOW, Network, _configure, _start, env  # noqa: F401

U1 = Owner("tenant-a", "agent-1", "user-1", "conv-1")


class CutOffNetwork(Network):
    def handler(self, req: httpx.Request) -> httpx.Response:
        resp = super().handler(req)
        if req.url.host != "openrouter.ai":
            return resp
        body = json.loads(resp.content)
        body["choices"][0]["finish_reason"] = "length"   # valid JSON, but the writer ran out of room
        return httpx.Response(200, json=body)


def test_a_cut_off_memory_save_is_parked_and_stores_nothing(env):
    svc = _start(CutOffNetwork())
    _configure(svc)
    eff = svc.config_store.resolve_effective("tenant-a", "agent-1")
    ex = Exchange("e1", "FACT[Lives in Chennai] FACT[Has a dog]", "Noted.", NOW, "Asia/Kolkata", "2026-12-23")
    assert svc.service.record(eff, U1, ex, flush_now=True) == "queued"
    result = svc.service.run_once("w")
    assert result.status == "failed"
    assert [r.text for r in svc.engines["mem0_oss"].list_records(U1)] == []
    parked = svc.service.jobs.parked("tenant-a")
    assert parked and all(p["code"] == "writer_truncated" for p in parked)
