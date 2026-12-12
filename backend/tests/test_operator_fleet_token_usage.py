"""Tests for the cross-tenant "AI Spend" fleet endpoint -- aggregates
tenant_token_usage across every tenant into fleet totals, a per-provider and
per-feature breakdown, and a per-client leaderboard with period-over-period
trend, since Aira funds every provider account rather than the tenant."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.system_admin import get_system_admin


class FleetTokenUsageTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_system_admin] = lambda: {"user_id": "admin-1"}

    def tearDown(self):
        app.dependency_overrides.clear()

    def _mock_db(self, mock_get_db, current_rows, prior_rows=None, tenant_names=None, total_clients=2, rate_rows=None):
        db = MagicMock()

        # token_usage_rollup (migration 385): the open-ended window (p_to None) is the current one,
        # a closed window is the prior one -- a custom range passes the same rows as prior_rows.
        # Raw rows stand in for both "groups" and "daily": the code only sums them.
        def rpc(name, params):
            assert name == "token_usage_rollup", name
            rows = current_rows if params["p_to"] is None else (prior_rows or [])
            res = MagicMock()
            res.execute.return_value.data = {"groups": rows, "daily": rows}
            return res
        db.rpc.side_effect = rpc

        tenants_tbl = MagicMock()
        tenants_tbl.select.return_value.in_.return_value.execute.return_value.data = [
            {"id": tid, "name": name} for tid, name in (tenant_names or {}).items()
        ]
        tenants_tbl.select.return_value.execute.return_value.count = total_clients

        rates_tbl = MagicMock()
        rates_tbl.select.return_value.execute.return_value.data = rate_rows or []

        no_changes = MagicMock()   # dated price changes (migration 396): tests/test_token_pricing_dated.py
        no_changes.select.return_value.execute.return_value.data = []

        def table(name):
            return {"tenants": tenants_tbl, "provider_model_rates": rates_tbl,
                    "provider_model_rate_changes": no_changes}[name]

        db.table.side_effect = table
        mock_get_db.return_value = db
        return db

    @patch("app.routes.operator.get_supabase")
    def test_leaderboard_ranks_clients_by_tokens_with_names_joined(self, mock_get_db):
        rows = [
            {"tenant_id": "t1", "usage_date": "2026-07-19", "purpose": "ai_reply", "provider": "groq", "model": "llama-3.3-70b-versatile", "calls": 5, "input_tokens": 5000, "output_tokens": 1000},
            {"tenant_id": "t2", "usage_date": "2026-07-19", "purpose": "ai_reply", "provider": "gemini", "model": "gemini-3.1-flash-lite", "calls": 2, "input_tokens": 900, "output_tokens": 100},
        ]
        self._mock_db(mock_get_db, rows, tenant_names={"t1": "Meridian Realty", "t2": "Coastline Wellness"}, total_clients=5)

        res = self.client.get("/api/v1/operator/token-usage/fleet?all_time=true")
        self.assertEqual(res.status_code, 200)
        body = res.json()["data"]

        self.assertEqual(body["active_clients"], 2)
        self.assertEqual(body["total_clients"], 5)
        leaderboard = body["leaderboard"]
        self.assertEqual(leaderboard[0]["tenant_id"], "t1")
        self.assertEqual(leaderboard[0]["tenant_name"], "Meridian Realty")
        self.assertGreater(leaderboard[0]["share_of_fleet"], leaderboard[1]["share_of_fleet"])
        self.assertAlmostEqual(sum(r["share_of_fleet"] for r in leaderboard), 1.0, places=6)

    @patch("app.routes.operator.get_supabase")
    def test_by_provider_and_by_feature_aggregate_across_clients(self, mock_get_db):
        rows = [
            {"tenant_id": "t1", "usage_date": "2026-07-19", "purpose": "ai_reply", "provider": "groq", "model": "m1", "calls": 3, "input_tokens": 300, "output_tokens": 60},
            {"tenant_id": "t2", "usage_date": "2026-07-19", "purpose": "ai_reply", "provider": "groq", "model": "m1", "calls": 2, "input_tokens": 200, "output_tokens": 40},
            {"tenant_id": "t2", "usage_date": "2026-07-19", "purpose": "scoring", "provider": "groq", "model": "m1", "calls": 1, "input_tokens": 100, "output_tokens": 10},
        ]
        self._mock_db(mock_get_db, rows, tenant_names={"t1": "A", "t2": "B"})

        res = self.client.get("/api/v1/operator/token-usage/fleet?all_time=true")
        body = res.json()["data"]

        by_provider = {p["provider"]: p for p in body["by_provider"]}
        self.assertEqual(by_provider["groq"]["calls"], 6)

        by_feature = {f["purpose"]: f for f in body["by_feature"]}
        self.assertEqual(by_feature["ai_reply"]["calls"], 5)
        self.assertEqual(by_feature["scoring"]["calls"], 1)

    @patch("app.routes.operator.get_supabase")
    def test_trend_pct_none_when_all_time_or_no_prior_baseline(self, mock_get_db):
        rows = [{"tenant_id": "t1", "usage_date": "2026-07-19", "purpose": "ai_reply", "provider": "groq", "model": "m1", "calls": 1, "input_tokens": 100, "output_tokens": 10}]
        self._mock_db(mock_get_db, rows, prior_rows=[], tenant_names={"t1": "A"})

        # all_time=true: no trend at all
        res_all_time = self.client.get("/api/v1/operator/token-usage/fleet?all_time=true")
        body = res_all_time.json()["data"]
        self.assertIsNone(body["totals"]["trend_pct"])
        self.assertIsNone(body["leaderboard"][0]["trend_pct"])

        # ranged, but prior window was empty -> no baseline to compare against
        res_ranged = self.client.get("/api/v1/operator/token-usage/fleet?range_days=30")
        body2 = res_ranged.json()["data"]
        self.assertIsNone(body2["totals"]["trend_pct"])
        self.assertIsNone(body2["leaderboard"][0]["trend_pct"])

    @patch("app.routes.operator.get_supabase")
    def test_trend_pct_computed_against_prior_window(self, mock_get_db):
        rows = [{"tenant_id": "t1", "usage_date": "2026-07-19", "purpose": "ai_reply", "provider": "groq", "model": "m1", "calls": 1, "input_tokens": 150, "output_tokens": 0}]
        prior_rows = [{"tenant_id": "t1", "usage_date": "2026-06-19", "purpose": "ai_reply", "provider": "groq", "model": "m1", "calls": 1, "input_tokens": 100, "output_tokens": 0}]
        self._mock_db(mock_get_db, rows, prior_rows=prior_rows, tenant_names={"t1": "A"})

        res = self.client.get("/api/v1/operator/token-usage/fleet?range_days=30")
        body = res.json()["data"]
        # 150 vs 100 tokens -> +50%. No rate for m1, so there is no rupee baseline.
        self.assertEqual(body["totals"]["token_trend_pct"], 50)
        self.assertIsNone(body["totals"]["trend_pct"])
        self.assertEqual(body["leaderboard"][0]["trend_pct"], 50)

    @patch("app.routes.operator.get_supabase")
    def test_custom_date_range_takes_priority_and_reports_null_range_days(self, mock_get_db):
        rows = [{"tenant_id": "t1", "usage_date": "2026-07-10", "purpose": "ai_reply", "provider": "groq", "model": "m1", "calls": 1, "input_tokens": 100, "output_tokens": 10}]
        # A custom range's own window is closed (p_to set) like the prior window,
        # so the mock serves prior_rows for it -- pass the same rows.
        self._mock_db(mock_get_db, rows, prior_rows=rows, tenant_names={"t1": "A"})

        # range_days=90 is also passed but must be ignored once from/to are given
        res = self.client.get("/api/v1/operator/token-usage/fleet?range_days=90&from_date=2026-07-01&to_date=2026-07-15")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsNone(body["range_days"])
        self.assertEqual(body["data"]["totals"]["calls"], 1)

    @patch("app.routes.operator.get_supabase")
    def test_custom_date_range_rejects_to_before_from(self, mock_get_db):
        self._mock_db(mock_get_db, [])

        res = self.client.get("/api/v1/operator/token-usage/fleet?from_date=2026-07-15&to_date=2026-07-01")
        self.assertEqual(res.status_code, 400)

    @patch("app.routes.operator.get_supabase")
    def test_custom_date_range_rejects_bad_format(self, mock_get_db):
        self._mock_db(mock_get_db, [])

        res = self.client.get("/api/v1/operator/token-usage/fleet?from_date=07-01-2026&to_date=2026-07-15")
        self.assertEqual(res.status_code, 400)

    # ---- embeddings kept apart, rupee trend (2026-12-08) ----

    def _row(self, tid, purpose, provider, model, calls, tin, tout=0, date="2026-07-19"):
        return {"tenant_id": tid, "usage_date": date, "purpose": purpose, "provider": provider, "model": model,
                "calls": calls, "input_tokens": tin, "output_tokens": tout}

    @patch("app.routes.operator.get_supabase")
    def test_embedding_rows_kept_out_of_llm_totals(self, mock_get_db):
        rows = [
            self._row("t1", "ai_reply", "gemini", "g", 4, 1000, 200),
            self._row("t1", "embed_knowledge", "jina", "jina-embeddings-v3", 10, 5000),
        ]
        self._mock_db(mock_get_db, rows, tenant_names={"t1": "A"})
        body = self.client.get("/api/v1/operator/token-usage/fleet?all_time=true").json()["data"]

        self.assertEqual(body["totals"]["calls"], 4)
        self.assertEqual(body["totals"]["input_tokens"], 1000)
        self.assertNotIn("jina", {p["provider"] for p in body["by_provider"]})
        self.assertNotIn("embed_knowledge", {f["purpose"] for f in body["by_feature"]})
        self.assertNotIn("jina", body["daily"][0])
        self.assertEqual(body["leaderboard"][0]["input_tokens"], 1000)
        self.assertAlmostEqual(body["leaderboard"][0]["share_of_fleet"], 1.0)

    @patch("app.routes.operator.get_supabase")
    def test_embeddings_block_totals_by_purpose_and_provider(self, mock_get_db):
        rows = [
            self._row("t1", "embed_knowledge", "jina", "jina-embeddings-v3", 10, 5000),
            self._row("t2", "embed_companion", "gemini", "gemini-embedding-2", 3, 2000),
            self._row("t2", "embed_companion", "gemini", "gemini-embedding-2", 1, 500, date="2026-07-20"),
        ]
        rates = [{"provider": "gemini", "model": "gemini-embedding-2", "input_rate_per_1k_inr": 0.02, "output_rate_per_1k_inr": 0}]
        self._mock_db(mock_get_db, rows, tenant_names={"t1": "A", "t2": "B"}, rate_rows=rates)
        body = self.client.get("/api/v1/operator/token-usage/fleet?all_time=true").json()["data"]
        emb = body["embeddings"]

        self.assertEqual(emb["totals"]["calls"], 14)
        self.assertEqual(emb["totals"]["input_tokens"], 7500)
        self.assertAlmostEqual(emb["totals"]["estimated_cost"], 0.05)   # 2500 gemini tokens x 0.02/1k
        self.assertTrue(emb["totals"]["has_unrated"])                     # jina has no rate
        self.assertIsNone(emb["totals"]["trend_pct"])                      # all time
        by_purpose = {r["purpose"]: r for r in emb["by_purpose"]}
        self.assertEqual(by_purpose["embed_companion"]["input_tokens"], 2500)
        self.assertEqual(by_purpose["embed_knowledge"]["calls"], 10)
        by_provider = {r["provider"]: r for r in emb["by_provider"]}
        self.assertEqual(by_provider["jina"]["input_tokens"], 5000)
        self.assertFalse(body["totals"]["has_unrated"])                   # the LLM banner is not raised by embeddings

    @patch("app.routes.operator.get_supabase")
    def test_cost_trend_compares_rupees_not_tokens(self, mock_get_db):
        rates = [
            {"provider": "gemini", "model": "cheap", "input_rate_per_1k_inr": 0.01, "output_rate_per_1k_inr": 0.01},
            {"provider": "gemini", "model": "dear", "input_rate_per_1k_inr": 0.10, "output_rate_per_1k_inr": 0.10},
        ]
        prior = [self._row("t1", "ai_reply", "gemini", "cheap", 10, 1_000_000, date="2026-06-19")]   # ₹10
        current = [self._row("t1", "ai_reply", "gemini", "dear", 10, 500_000)]                       # ₹50
        self._mock_db(mock_get_db, current, prior_rows=prior, tenant_names={"t1": "A"}, rate_rows=rates)
        body = self.client.get("/api/v1/operator/token-usage/fleet?range_days=30").json()["data"]

        self.assertEqual(body["totals"]["token_trend_pct"], -50)
        self.assertEqual(body["totals"]["trend_pct"], 400)

    @patch("app.routes.operator.get_supabase")
    def test_embedding_only_client_listed_and_counted_active(self, mock_get_db):
        rows = [
            self._row("t1", "ai_reply", "gemini", "g", 4, 1000, 200),
            self._row("t2", "embed_knowledge", "jina", "jina-embeddings-v3", 2, 300),
        ]
        self._mock_db(mock_get_db, rows, tenant_names={"t1": "A", "t2": "B"}, total_clients=3)
        body = self.client.get("/api/v1/operator/token-usage/fleet?all_time=true").json()["data"]

        self.assertEqual(body["active_clients"], 2)
        board = {r["tenant_id"]: r for r in body["leaderboard"]}
        self.assertEqual(board["t2"]["input_tokens"], 0)
        self.assertEqual(board["t2"]["embed_tokens"], 300)
        self.assertEqual(board["t2"]["share_of_fleet"], 0.0)
        self.assertEqual(board["t1"]["embed_tokens"], 0)
        self.assertEqual([r["tenant_id"] for r in body["leaderboard"]], ["t1", "t2"])

    @patch("app.routes.operator.get_supabase")
    def test_windows_use_ist_days_and_the_rollup(self, mock_get_db):
        db = self._mock_db(mock_get_db, [])
        with patch("app.routes.operator.today_ist", return_value=__import__("datetime").date(2026, 12, 9)):
            self.client.get("/api/v1/operator/token-usage/fleet?range_days=30")
        calls = [c.args[1] for c in db.rpc.call_args_list]
        self.assertIn({"p_from": "2026-11-09", "p_to": None, "p_tenant_id": None, "p_daily": True}, calls)
        # the prior window only feeds the trends, so it skips the daily list
        self.assertIn({"p_from": "2026-10-10", "p_to": "2026-11-09", "p_tenant_id": None, "p_daily": False}, calls)

    @patch("app.routes.operator.get_supabase")
    def test_tenant_names_looked_up_in_chunks(self, mock_get_db):
        rows = [self._row(f"t{i}", "ai_reply", "gemini", "g", 1, 10) for i in range(450)]
        db = self._mock_db(mock_get_db, rows)
        self.client.get("/api/v1/operator/token-usage/fleet?all_time=true")
        sizes = [len(c.args[1]) for c in db.table("tenants").select.return_value.in_.call_args_list]
        self.assertEqual(sorted(sizes), [50, 200, 200])

    # ---- split by product: Anril Sales, Anril Agents, Testing (2026-12-09) ----

    _RATED = [{"provider": "gemini", "model": "g", "input_rate_per_1k_inr": 0.01, "output_rate_per_1k_inr": 0.01}]

    def _product_rows(self):
        return [
            self._row("t1", "ai_reply", "gemini", "g", 4, 100_000),          # sales   ₹1.00
            self._row("t1", "companion_reply", "gemini", "g", 2, 200_000),   # agents  ₹2.00
            self._row("t1", "eval_grader", "gemini", "g", 1, 50_000),        # testing ₹0.50
            self._row("t2", "ai_reply", "gemini", "g", 3, 300_000),          # sales   ₹3.00
            self._row("t2", "embed_knowledge", "jina", "jina-embeddings-v3", 9, 70_000),   # never in the split
        ]

    def _fleet(self, mock_get_db, current, prior=None, query="all_time=true", rates=None):
        self._mock_db(mock_get_db, current, prior_rows=prior, tenant_names={"t1": "A", "t2": "B"},
                      rate_rows=self._RATED if rates is None else rates)
        res = self.client.get(f"/api/v1/operator/token-usage/fleet?{query}")
        self.assertEqual(res.status_code, 200)
        return res.json()["data"]

    @patch("app.routes.operator.get_supabase")
    def test_fleet_totals_split_by_product(self, mock_get_db):
        bp = self._fleet(mock_get_db, self._product_rows())["by_product"]

        self.assertEqual((bp["sales"]["calls"], bp["sales"]["tokens"], bp["sales"]["clients"]), (7, 400_000, 2))
        self.assertEqual((bp["agents"]["calls"], bp["agents"]["tokens"], bp["agents"]["clients"]), (2, 200_000, 1))
        self.assertEqual((bp["testing"]["calls"], bp["testing"]["tokens"], bp["testing"]["clients"]), (1, 50_000, 1))
        self.assertAlmostEqual(bp["sales"]["estimated_cost"], 4.0)
        self.assertAlmostEqual(bp["agents"]["estimated_cost"], 2.0)
        self.assertAlmostEqual(bp["testing"]["estimated_cost"], 0.5)
        self.assertAlmostEqual(bp["sales"]["share_of_cost"], 4.0 / 6.5)
        self.assertFalse(any(p["has_unrated"] for p in bp.values()))

    @patch("app.routes.operator.get_supabase")
    def test_fleet_product_split_adds_up_to_totals(self, mock_get_db):
        body = self._fleet(mock_get_db, self._product_rows())
        bp, totals = body["by_product"].values(), body["totals"]

        self.assertEqual(sum(p["calls"] for p in bp), totals["calls"])
        self.assertEqual(sum(p["tokens"] for p in bp), totals["input_tokens"] + totals["output_tokens"])
        self.assertAlmostEqual(sum(p["estimated_cost"] for p in bp), totals["estimated_cost"])
        self.assertAlmostEqual(sum(p["share_of_cost"] for p in bp), 1.0)

    @patch("app.routes.operator.get_supabase")
    def test_fleet_product_trend_compares_rupees_with_prior(self, mock_get_db):
        prior = [self._row("t1", "companion_reply", "gemini", "g", 1, 1_000_000, date="2026-06-19")]   # ₹10
        current = [self._row("t1", "companion_reply", "gemini", "g", 1, 2_000_000),                    # ₹20
                   self._row("t1", "ai_reply", "gemini", "g", 1, 100_000)]
        bp = self._fleet(mock_get_db, current, prior=prior, query="range_days=30")["by_product"]

        self.assertEqual(bp["agents"]["trend_pct"], 100)
        self.assertIsNone(bp["sales"]["trend_pct"])     # no Sales usage in the prior window
        self.assertIsNone(bp["testing"]["trend_pct"])

    @patch("app.routes.operator.get_supabase")
    def test_all_time_product_trend_is_none(self, mock_get_db):
        bp = self._fleet(mock_get_db, self._product_rows())["by_product"]
        self.assertTrue(all(p["trend_pct"] is None for p in bp.values()))

    @patch("app.routes.operator.get_supabase")
    def test_leaderboard_splits_each_client_by_product(self, mock_get_db):
        rows = {r["tenant_id"]: r for r in self._fleet(mock_get_db, self._product_rows())["leaderboard"]}
        t1, t2 = rows["t1"]["by_product"], rows["t2"]["by_product"]

        self.assertEqual((t1["sales"]["tokens"], t1["agents"]["tokens"], t1["testing"]["tokens"]), (100_000, 200_000, 50_000))
        self.assertAlmostEqual(t1["agents"]["estimated_cost"], 2.0)
        self.assertAlmostEqual(t2["sales"]["estimated_cost"], 3.0)
        self.assertEqual(t2["agents"], {"tokens": 0, "estimated_cost": 0.0, "has_unrated": False})
        self.assertEqual(t2["testing"]["tokens"], 0)

    @patch("app.routes.operator.get_supabase")
    def test_product_split_adds_up_to_the_row(self, mock_get_db):
        for row in self._fleet(mock_get_db, self._product_rows())["leaderboard"]:
            bp = row["by_product"].values()
            self.assertEqual(sum(p["tokens"] for p in bp), row["input_tokens"] + row["output_tokens"])
            self.assertAlmostEqual(sum(p["estimated_cost"] for p in bp), row["estimated_cost"])

    @patch("app.routes.operator.get_supabase")
    def test_unrated_model_flags_only_its_product(self, mock_get_db):
        current = [self._row("t1", "companion_reply", "gemini", "no-rate", 1, 1000),
                   self._row("t1", "ai_reply", "gemini", "g", 1, 1000)]
        body = self._fleet(mock_get_db, current)

        self.assertTrue(body["by_product"]["agents"]["has_unrated"])
        self.assertFalse(body["by_product"]["sales"]["has_unrated"])
        row = body["leaderboard"][0]["by_product"]
        self.assertTrue(row["agents"]["has_unrated"])
        self.assertFalse(row["sales"]["has_unrated"])

    @patch("app.routes.operator.get_supabase")
    def test_embeddings_stay_out_of_the_product_split(self, mock_get_db):
        body = self._fleet(mock_get_db, self._product_rows())
        t2 = next(r for r in body["leaderboard"] if r["tenant_id"] == "t2")

        self.assertEqual(t2["embed_tokens"], 70_000)
        self.assertEqual(t2["by_product"]["sales"]["tokens"], 300_000)
        self.assertEqual(sum(p["calls"] for p in body["by_product"].values()), 10)   # embedding calls (9) left out


if __name__ == "__main__":
    unittest.main()
