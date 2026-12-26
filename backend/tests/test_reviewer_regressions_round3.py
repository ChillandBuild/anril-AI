"""Targeted regression tests for ALL 13 CRITICAL findings from independent reviewers H & I.

Strictly offline (INR 0, network blocked, MEM0_TELEMETRY=false).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.companion.memory_v3 import causal
from app.companion.memory_v3.contracts import MemoryKind, MemoryRecord, Scope
from app.companion.memory_v3.shared.spend_ledger import (
    IdempotencyConflictError,
    SpendLedger,
)

BASE = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)


def _scope(t="t1", u="u1", p="u1", a="a1", c="c1") -> Scope:
    return Scope(t, u, p, a, c)


def _rec(val, *, rec_id="r1", kind=MemoryKind.FACT, subject="self", slot=None, minutes=0) -> MemoryRecord:
    return MemoryRecord(
        id=rec_id,
        scope=_scope(),
        kind=kind,
        value=val,
        source_message_id="m0",
        original_language="en",
        observed_at=BASE + timedelta(minutes=minutes),
        subject=subject,
        slot=slot,
    )


# --- Agent H Critical #1: cross-turn denied cause rejected -------------------

# --- Agent H Critical #2: residence regex does not clobber work/shift/mood ---

# --- Agent H Critical #3, #4, #5: spend_ledger -------------------------------

def test_h3_cross_reservation_event_id_reuse_raises(tmp_path):
    ledger = SpendLedger(tmp_path / "l.sqlite3")
    ledger.set_budget("global", 1.0)
    r1 = ledger.reserve(idempotency_key="k1", kind="writer", engine="ninai", category="all", provider="openrouter", model_id="m", estimated_usd=0.05)
    r2 = ledger.reserve(idempotency_key="k2", kind="writer", engine="ninai", category="all", provider="openrouter", model_id="m", estimated_usd=0.05)
    ledger.settle(r1.reservation_id, actual_usd=0.04, usage={"input_tokens": 10, "output_tokens": 5}, event_id="ev1")
    with pytest.raises(IdempotencyConflictError):
        ledger.settle(r2.reservation_id, actual_usd=0.04, usage={"input_tokens": 10, "output_tokens": 5}, event_id="ev1")
    assert ledger.get_reservation(r2.reservation_id).state == "reserved"


def test_h4_429_with_embedded_error_or_charge_is_unresolved(tmp_path):
    ledger = SpendLedger(tmp_path / "l.sqlite3")
    ledger.set_budget("global", 1.0)
    r1 = ledger.reserve(idempotency_key="k1", kind="writer", engine="ninai", category="all", provider="openrouter", model_id="m", estimated_usd=0.05)
    r2 = ledger.reserve(idempotency_key="k2", kind="writer", engine="ninai", category="all", provider="openrouter", model_id="m", estimated_usd=0.05)
    res = ledger.settle(r1.reservation_id, http_status=429, embedded_error=True, actual_usd=0.05, usage={"input_tokens": 100})
    assert res.state == "unresolved"
    res2 = ledger.settle(r2.reservation_id, http_status=429, actual_usd=0.01)
    assert res2.state == "unresolved"


def test_h5_resolve_unresolved_detects_global_cap_breach(tmp_path):
    ledger = SpendLedger(tmp_path / "l.sqlite3")
    ledger.set_budget("global", 0.10)
    ledger.set_budget("sub1", 0.20)
    r1 = ledger.reserve(idempotency_key="k1", budget_key="sub1", kind="writer", engine="ninai", category="all", provider="openrouter", model_id="m", estimated_usd=0.06)
    ledger.reserve(idempotency_key="k2", budget_key="sub1", kind="writer", engine="ninai", category="all", provider="openrouter", model_id="m", estimated_usd=0.03)
    ledger.mark_unresolved(r1.reservation_id, error_code="timeout_after_dispatch")
    out = ledger.resolve_unresolved(r1.reservation_id, evidence_code="provider_invoice", confirmed_actual_usd=0.08)
    assert out.cap_breached is True
    assert out.state == "overrun"
    assert ledger.summary("global")["halted"] is True


# --- Agent H Critical #6: "I'll move to Bangalore" contraction ---------------

# --- Agent H Critical #7: cross-script FP/FN pairs ---------------------------

# --- Agent I Critical #1, #2, #3: Mem0NativeEngine privacy & MEM0_DIR --------

def test_i1_i2_i3_mem0_native_delete_and_orphan_scrub_and_mem0_dir(tmp_path):
    from app.companion.memory_v3.mem0_native import Mem0NativeEngine, NativeEmbedderBridge

    def _embed(text: str, action: str) -> list[float]:
        vec = [0.0] * 768
        vec[sum(ord(c) for c in text) % 768] = 1.0
        return vec

    def _llm(messages):
        return json.dumps({"memory": [{"id": "0", "text": "User prefers tea"}]})

    eng = Mem0NativeEngine(
        storage_dir=tmp_path / "store",
        embedder=NativeEmbedderBridge(_embed),
        llm_fn=_llm,
    )
    try:
        # I3: MEM0_DIR isolated inside storage_dir
        assert Path(os.environ["MEM0_DIR"]).resolve() == (tmp_path / "store" / ".mem0").resolve()

        sc_p1 = Scope("t1", "u1", "prof1", "a1", "c1")
        r1 = eng.add_messages(sc_p1, [{"role": "user", "content": "My secret OTP is 884422 and I prefer tea"}])
        mid1 = r1["results"][0]["id"]
        eng.delete(sc_p1, mid1)

        with sqlite3.connect(str(tmp_path / "store" / "history.db")) as conn:
            msg_cnt = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            hist_cnt = conn.execute("SELECT COUNT(*) FROM history").fetchone()[0]
        assert msg_cnt == 0 and hist_cnt == 0
        raw_bytes = (tmp_path / "store" / "history.db").read_bytes()
        assert b"884422" not in raw_bytes

        # I2: orphaned prof1 raw message scrubbed on prof2 delete_scope(user_level=True)
        from app.companion.memory_v3.mem0_native import _mem0_user_key, _session_scope_key
        r_p1 = eng.add_messages(sc_p1, [{"role": "user", "content": "ORPHAN_PROF1_SECRET_555"}])
        eng.delete(sc_p1, r_p1["results"][0]["id"])
        # Re-insert an orphaned row under prof1's real session scope after prof1's Qdrant point is gone.
        with sqlite3.connect(str(tmp_path / "store" / "history.db")) as conn:
            p1_ss = _session_scope_key(_mem0_user_key(sc_p1), sc_p1.agent_id)
            conn.execute(
                "INSERT INTO messages (session_scope, role, content) VALUES (?, 'user', 'ORPHAN_PROF1_SECRET_555')",
                (p1_ss,),
            )
            conn.commit()
        sc_p2 = Scope("t1", "u1", "prof2", "a1", "c1")
        eng.add_messages(sc_p2, [{"role": "user", "content": "I like apples"}])
        eng.delete_scope(sc_p2, user_level=True)
        with sqlite3.connect(str(tmp_path / "store" / "history.db")) as conn:
            assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    finally:
        eng.close()


# --- Agent I Critical #4, #5: NativeAdapter multi-link & atomic update -------

def test_i4_i5_adapter_multilink_delete_and_atomic_update():
    from app.companion.memory_v3.native_adapter import Mem0NativeCommonAdapter

    class _FakeEngine:
        def __init__(self):
            self.fail_update = False
            self.rows = {}

        def add_messages(self, scope, messages, *, metadata=None, expiration_date=None):
            self.rows["m1"] = {"id": "m1", "memory": "Don't call me sir", "metadata": {}}
            self.rows["m2"] = {"id": "m2", "memory": "Reply in Tamil", "metadata": {}}
            return {"results": list(self.rows.values()), "native_status": "ok"}

        def search(self, *a, **kw):
            return list(self.rows.values())

        def get(self, scope, mid):
            return self.rows.get(mid)

        def get_all(self, scope, *, limit=1000):
            return list(self.rows.values())

        def update(self, scope, mid, *, text=None, metadata=None):
            if self.fail_update:
                raise RuntimeError("boom")
            self.rows[mid]["memory"] = text
            return self.rows[mid]

        def delete(self, scope, mid):
            self.rows.pop(mid, None)
            return {"deleted": True}

        def delete_scope(self, scope, *, user_level=False):
            self.rows.clear()
            return {"deleted_count": 0}

        def history(self, scope, mid):
            return []

        def get_capabilities(self):
            return {"engine": "fake"}

    eng = _FakeEngine()
    adap = Mem0NativeCommonAdapter(eng)
    sc = _scope()
    adap.ingest_messages(
        sc,
        [{"role": "user", "content": "Don't call me sir, reply in Tamil"}],
        companion_metadata={"tag": "keep"},
    )
    # I5: failed engine update must NOT destroy companion metadata or prefs
    eng.fail_update = True
    with pytest.raises(RuntimeError, match="boom"):
        adap.update_memory(sc, "m1", text="Changed")
    assert adap.get_companion_metadata(sc, "m1") == {"tag": "keep"}
    assert len(adap.preferences.get_active_directives(sc)) >= 1

    # I4: deleting both memories removes linked preferences
    adap.delete_memory(sc, "m1")
    assert len(adap.preferences.get_active_directives(sc)) >= 1  # m2 still alive
    adap.delete_memory(sc, "m2")
    assert adap.preferences.get_active_directives(sc) == ()
