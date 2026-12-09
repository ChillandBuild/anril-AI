"""Broadcast CSV downloads: names and phones need Outbound leads access, and the
broadcast's template name is read only from the caller's own client.
Regression for the 2026-11-23 audit's smaller notes."""
import asyncio
import inspect
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import upload

MINE = "tenant-mine"


class _Res:
    def __init__(self, data):
        self.data = data


class _Q:
    def __init__(self, db, table):
        self.db, self.table, self.filters = db, table, {}

    def select(self, *a, **k):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def in_(self, col, vals):
        self.filters[col] = list(vals)
        return self

    def __getattr__(self, name):  # order, limit, maybe_single, neq...
        return lambda *a, **k: self

    def execute(self):
        self.db.queries.append((self.table, dict(self.filters)))
        if self.table == "scheduled_broadcasts":
            # Another client's broadcast: only an unscoped lookup finds it.
            return _Res(None if "tenant_id" in self.filters else {"template_name": "their_secret_promo", "created_at": None})
        return _Res([])


class _DB:
    def __init__(self):
        self.queries = []

    def table(self, name):
        return _Q(self, name)


def _deps(fn):
    return {p.default.dependency for p in inspect.signature(fn).parameters.values()
            if hasattr(p.default, "dependency")}


class BroadcastCsvScope(unittest.TestCase):
    def test_both_downloads_need_outbound_leads_access(self):
        for fn in (upload.download_broadcast_scores_csv, upload.download_broadcast_tag_csv):
            self.assertIn(upload.require_outbound_read, _deps(fn), fn.__name__)

    def _broadcast_lookups(self, call):
        db = _DB()
        with patch.object(upload, "get_supabase", return_value=db):
            resp = asyncio.run(call())
        lookups = [f for t, f in db.queries if t == "scheduled_broadcasts"]
        return lookups, resp

    def test_scores_csv_reads_only_own_broadcast(self):
        lookups, resp = self._broadcast_lookups(lambda: upload.download_broadcast_scores_csv(
            broadcast_id="b-1", ctx={"tenant_id": MINE}))
        self.assertTrue(lookups)
        self.assertTrue(all(f.get("tenant_id") == MINE for f in lookups))
        self.assertNotIn("their_secret_promo", str(resp.headers))

    def test_tag_csv_reads_only_own_broadcast(self):
        lookups, resp = self._broadcast_lookups(lambda: upload.download_broadcast_tag_csv(
            broadcast_id="b-1", tag_id=None, segment="", ctx={"tenant_id": MINE}))
        self.assertTrue(lookups)
        self.assertTrue(all(f.get("tenant_id") == MINE for f in lookups))
        self.assertNotIn("their_secret_promo", str(resp.headers))


if __name__ == "__main__":
    unittest.main()
