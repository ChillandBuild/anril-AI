"""The one-off release script for the three-drawers rework. A fake db records every write;
the script is never pointed at the live database."""
import asyncio
import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from scripts import release_three_drawers as rel  # noqa: E402

T1, T2 = "tenant-1", "tenant-2"
RULEBOOK = "\n".join(["Never say any price"] * 6 + ["We are open daily"] * 2)
FACTS = "Delivery takes 3 days.\nReturns accepted within 7 days.\nWe are in Madurai."


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table_name = db, table
        self.filters, self.payload, self.mode = [], None, "select"

    def select(self, *_a, **_k):
        return self

    def update(self, payload):
        self.mode, self.payload = "update", payload
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def in_(self, col, vals):
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def is_(self, col, val):
        assert val == "null"
        self.filters.append(lambda r: r.get(col) is None)
        return self

    def order(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def execute(self):
        rows = [r for r in self.db.tables.get(self.table_name, []) if all(f(r) for f in self.filters)]
        if self.mode == "update":
            fail = self.db.fail_once
            if fail and fail[0] == self.table_name and fail[1] in self.payload:
                self.db.fail_once = None
                raise RuntimeError("write failed")
            for r in rows:
                r.update(self.payload)
            self.db.updates.append((self.table_name, self.payload, len(rows)))
            return _Result([dict(r) for r in rows])
        return _Result([dict(r) for r in rows])


class FakeDb:
    def __init__(self, tables):
        self.tables, self.updates = tables, []
        self.fail_once = None  # (table, payload key): raise on the first matching update

    def table(self, name):
        return _Query(self, name)

    def rows_updated(self):
        return sum(n for _t, _p, n in self.updates)


def make_db():
    return FakeDb({
        "knowledge_documents": [
            # A: stuck in the old sorter. Status must stay review_pending (ruling 7).
            {"id": "a", "tenant_id": T1, "status": "review_pending", "sort_state": "review", "notice": None,
             "full_text": FACTS, "looks_like_instructions": False, "instruction_lines": None},
            # B: failed sort, no status change either.
            {"id": "b", "tenant_id": T1, "status": "failed", "sort_state": "failed", "notice": None,
             "full_text": "", "looks_like_instructions": False, "instruction_lines": None},
            # C: indexed AND sorted_at set (every live doc looks like this); still gets scored (ruling 8).
            {"id": "c", "tenant_id": T2, "status": "indexed", "sort_state": None, "sorted_at": "2026-11-01",
             "notice": None, "full_text": RULEBOOK, "looks_like_instructions": False, "instruction_lines": None},
            # D: indexed facts, already correct: nothing to write.
            {"id": "d", "tenant_id": T2, "status": "indexed", "sort_state": None, "sorted_at": None,
             "notice": None, "full_text": FACTS, "looks_like_instructions": False, "instruction_lines": 0},
        ],
        "knowledge_reviews": [
            {"id": "r1", "document_id": "a", "status": "pending"},
            {"id": "r2", "document_id": "b", "status": "pending"},
            {"id": "r3", "document_id": "c", "status": "applied"},
        ],
        "ai_teach_items": [
            {"id": "s1", "tenant_id": T1, "kind": "answer", "prompt": "Customer asks for a discount",
             "reply": "Prices are fixed.", "when_embedding": None},
            {"id": "s2", "tenant_id": T2, "kind": "answer", "prompt": "Customer is angry",
             "reply": "Apologise once.", "when_embedding": [0.1]},
            {"id": "q1", "tenant_id": T2, "kind": "qa", "prompt": "x", "reply": "y", "when_embedding": None},
        ],
        "app_settings": [
            {"tenant_id": "tenant-3", "key": "business_description", "value": "ABOUT US\nA shop."},
            {"tenant_id": "tenant-4", "key": "business_description", "value": "  "},
        ],
    })


def run(db, dry_run=False, skip_consistency=False):
    embedded, checked = [], []

    async def fake_embed(tenant_id, item_id, when):
        embedded.append(item_id)
        for r in db.tables["ai_teach_items"]:
            if r["id"] == item_id and not dry_run:
                r["when_embedding"] = [0.5]

    async def fake_check(_db, tenant_id):
        checked.append(tenant_id)
        return {}

    counts = asyncio.run(rel.run(db, dry_run=dry_run, embed=fake_embed, check=fake_check,
                                  skip_consistency=skip_consistency))
    return counts, embedded, checked


def test_dry_run_writes_nothing():
    db = make_db()
    counts, embedded, checked = run(db, dry_run=True)
    assert db.updates == []
    assert embedded == [] and checked == []
    # It still reports what it would do.
    assert counts["notices"] == 2
    assert counts["reviews_discarded"] == 2
    assert counts["scored"] == 1
    assert counts["embedded"] == 1
    assert counts["tenants_checked"] == 3  # tenant-1, tenant-2, tenant-3 (blank description ignored)


def test_rerun_is_idempotent():
    db = make_db()
    first, _e, _c = run(db)
    assert first["notices"] == 2 and first["reviews_discarded"] == 2
    assert first["scored"] == 1 and first["embedded"] == 1
    before = len(db.updates)
    second, embedded, _c2 = run(db)
    assert len(db.updates) == before  # the second run wrote nothing
    assert second["notices"] == 0 and second["reviews_discarded"] == 0
    assert second["scored"] == 0 and second["embedded"] == 0
    assert embedded == []


def test_status_is_never_changed_only_notice():
    db = make_db()
    run(db)
    by_id = {r["id"]: r for r in db.tables["knowledge_documents"]}
    assert by_id["a"]["status"] == "review_pending" and by_id["b"]["status"] == "failed"
    assert by_id["a"]["notice"] == rel.NOTICE and by_id["b"]["notice"] == rel.NOTICE
    assert by_id["c"]["notice"] is None
    for table, payload, _n in db.updates:
        if table == "knowledge_documents":
            assert "status" not in payload


def test_pending_reviews_discarded_but_applied_kept():
    db = make_db()
    run(db)
    status = {r["id"]: r["status"] for r in db.tables["knowledge_reviews"]}
    assert status == {"r1": "discarded", "r2": "discarded", "r3": "applied"}


def test_indexed_doc_with_sorted_at_set_still_gets_scored():
    db = make_db()
    run(db)
    by_id = {r["id"]: r for r in db.tables["knowledge_documents"]}
    assert by_id["c"]["looks_like_instructions"] is True
    assert by_id["c"]["instruction_lines"] == 6
    # Unchanged doc and the stuck docs are not touched by step b.
    assert by_id["d"]["looks_like_instructions"] is False
    assert by_id["a"]["instruction_lines"] is None


def test_only_answer_rows_without_embedding_are_embedded():
    db = make_db()
    _counts, embedded, _c = run(db)
    assert embedded == ["s1"]


def test_consistency_runs_once_per_tenant_and_failures_are_counted():
    db = make_db()
    seen = []

    async def flaky_check(_db, tenant_id):
        seen.append(tenant_id)
        if tenant_id == T2:
            raise RuntimeError("model down")

    async def ok_embed(*_a):
        return None

    counts = asyncio.run(rel.run(db, dry_run=False, embed=ok_embed, check=flaky_check))
    assert sorted(seen) == [T1, T2, "tenant-3"]
    assert counts["tenants_checked"] == 2 and counts["tenants_failed"] == 1


def test_embedding_failures_are_counted_from_what_is_still_null():
    db = make_db()

    async def silent_fail(*_a):  # embed_item swallows its own errors and returns None
        return None

    async def ok_check(_db, _t):
        return {}

    counts = asyncio.run(rel.run(db, dry_run=False, embed=silent_fail, check=ok_check))
    assert counts["embedded"] == 0 and counts["embed_failed"] == 1


def test_failed_notice_write_is_repaired_by_a_rerun():
    db = make_db()
    db.fail_once = ("knowledge_documents", "notice")
    try:
        run(db)
        raise AssertionError("the failed write should have stopped the run")
    except RuntimeError:
        pass
    # Reviews were discarded first; the notice never landed, so the file is still picked up.
    by_id = {r["id"]: r for r in db.tables["knowledge_documents"]}
    assert by_id["a"]["notice"] is None
    assert {r["id"]: r["status"] for r in db.tables["knowledge_reviews"]}["r1"] == "discarded"
    run(db)
    by_id = {r["id"]: r for r in db.tables["knowledge_documents"]}
    assert by_id["a"]["notice"] == rel.NOTICE and by_id["b"]["notice"] == rel.NOTICE
    assert {r["id"]: r["status"] for r in db.tables["knowledge_reviews"]} == {
        "r1": "discarded", "r2": "discarded", "r3": "applied"}


def test_skip_consistency_does_not_run_the_paid_step(capsys):
    db = make_db()
    counts, _embedded, checked = run(db, skip_consistency=True)
    assert checked == []
    assert counts["consistency_skipped"] is True and counts["tenants_checked"] == 0
    assert "skipped" in capsys.readouterr().out
    # The free steps still ran.
    assert counts["notices"] == 2 and counts["embedded"] == 1


def test_dry_run_says_would_and_never_claims_it_did_something(capsys):
    db = make_db()
    run(db, dry_run=True)
    out = capsys.readouterr().out
    assert "Step 1: 2 file(s) would get the notice, 2 pending review(s) would be discarded." in out
    assert "Step 2: 1 of " in out and "would get a new instruction check." in out
    assert "Step 3: 1 Situation(s) would be embedded." in out
    assert "Step 4 (dry run): would check 3 business(es)" in out
    assert "about 2 AI calls each" in out
    assert "Step 4 done" not in out and "embedded, 0 failed" not in out


def test_live_run_still_reports_what_it_did(capsys):
    db = make_db()
    run(db)
    out = capsys.readouterr().out
    assert "Step 3: 1 Situation(s) embedded, 0 failed." in out
    assert "Step 4 done: 3 checked, 0 failed." in out
    assert "about 2 AI calls each" in out


def test_the_cost_estimate_is_two_calls_per_business():
    assert rel.RUPEES_PER_TENANT == 2 and rel.CALLS_PER_TENANT == 2
