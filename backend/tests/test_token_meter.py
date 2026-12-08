"""
Tests for the track-only, non-blocking token metering wrapper `record_tokens()`.

Contract under test (same as entitlements.meter(), see test_metering.py):
metering must NEVER block, cap, delay, or break the AI call it instruments.
record_tokens() must swallow any exception raised while calling the
increment_token_usage RPC and must no-op when tenant_id is empty.
"""
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import token_meter


class RecordTokensNeverRaisesTests(unittest.TestCase):
    def test_swallows_exception_from_supabase_rpc(self):
        with patch("app.db.supabase.get_supabase", side_effect=RuntimeError("db is down")):
            try:
                result = token_meter.record_tokens(
                    "tenant-1", "ai_reply", "groq", "llama-3.3-70b-versatile", 100, 50
                )
            except Exception as e:  # pragma: no cover - failure path
                self.fail(f"record_tokens() must never raise, but raised: {e}")
            self.assertIsNone(result)

    def test_skips_when_tenant_id_empty(self):
        with patch("app.db.supabase.get_supabase") as mock_get_db:
            token_meter.record_tokens("", "ai_reply", "groq", "m", 1, 1)
            token_meter.record_tokens(None, "ai_reply", "groq", "m", 1, 1)
            mock_get_db.assert_not_called()

    def test_calls_rpc_with_expected_params_on_happy_path(self):
        mock_db = MagicMock()
        with patch("app.db.supabase.get_supabase", return_value=mock_db):
            token_meter.record_tokens("tenant-1", "call_analysis", "gemini", "gemini-3.1-flash-lite", 120, 45)
        mock_db.rpc.assert_called_once_with(
            "increment_token_usage",
            {
                "p_tenant_id": "tenant-1",
                "p_purpose": "call_analysis",
                "p_provider": "gemini",
                "p_model": "gemini-3.1-flash-lite",
                "p_input_tokens": 120,
                "p_output_tokens": 45,
            },
        )
        mock_db.rpc.return_value.execute.assert_called_once()

    def test_none_token_counts_recorded_as_zero(self):
        """A provider that omits its usage block still records the call
        (calls count stays trustworthy) rather than being silently dropped."""
        mock_db = MagicMock()
        with patch("app.db.supabase.get_supabase", return_value=mock_db):
            token_meter.record_tokens("tenant-1", "voice_reply_tts", "gemini", "gemini-3.1-flash-tts-preview", None, None)
        call_kwargs = mock_db.rpc.call_args[0][1]
        self.assertEqual(call_kwargs["p_input_tokens"], 0)
        self.assertEqual(call_kwargs["p_output_tokens"], 0)


class EmbeddingMeterTests(unittest.TestCase):
    """Embeddings share tenant_token_usage but carry an "embed_" purpose so the AI Spend page
    keeps them out of the LLM totals. They are added up in memory and written in batches."""

    def setUp(self):
        token_meter._pending.clear()
        self.no_thread = patch.object(token_meter, "_ensure_flusher")
        self.no_thread.start()

    def tearDown(self):
        self.no_thread.stop()
        token_meter._pending.clear()

    def _flush_with(self, db):
        with patch("app.db.supabase.get_supabase", return_value=db):
            return token_meter.flush_embedding_usage()

    def test_is_embedding_only_for_embed_prefix(self):
        self.assertTrue(token_meter.is_embedding("embed_knowledge"))
        self.assertTrue(token_meter.is_embedding("embed_companion"))
        self.assertFalse(token_meter.is_embedding("ai_reply"))
        self.assertFalse(token_meter.is_embedding("companion_memory"))
        self.assertFalse(token_meter.is_embedding(""))
        self.assertFalse(token_meter.is_embedding(None))

    def test_recording_never_touches_the_database(self):
        with patch("app.db.supabase.get_supabase") as get_db:
            token_meter.record_embedding_tokens("tenant-1", "embed_knowledge", "jina", "jina-embeddings-v3", 17)
        get_db.assert_not_called()

    def test_calls_to_one_key_are_summed_into_one_write(self):
        with patch.object(token_meter, "_ist_today", return_value="2026-12-08"):
            for tokens in (17, 5, None):
                token_meter.record_embedding_tokens("tenant-1", "embed_knowledge", "jina", "jina-embeddings-v3", tokens)
        db = MagicMock()
        self.assertEqual(self._flush_with(db), 1)
        db.rpc.assert_called_once_with("add_token_usage_batch", {"p_rows": [{
            "tenant_id": "tenant-1", "usage_date": "2026-12-08", "purpose": "embed_knowledge",
            "provider": "jina", "model": "jina-embeddings-v3",
            "calls": 3, "input_tokens": 22, "output_tokens": 0,
        }]})
        self.assertEqual(self._flush_with(MagicMock()), 0)   # nothing left

    def test_ist_day_taken_at_call_time(self):
        with patch.object(token_meter, "_ist_today", return_value="2026-12-08"):
            token_meter.record_embedding_tokens("tenant-1", "embed_companion", "gemini", "gemini-embedding-2", 4)
        with patch.object(token_meter, "_ist_today", return_value="2026-12-09"):
            token_meter.record_embedding_tokens("tenant-1", "embed_companion", "gemini", "gemini-embedding-2", 6)
        db = MagicMock()
        self._flush_with(db)
        days = sorted(r["usage_date"] for c in db.rpc.call_args_list for r in c.args[1]["p_rows"])
        self.assertEqual(days, ["2026-12-08", "2026-12-09"])

    def test_ist_today_rolls_over_at_ist_midnight(self):
        from datetime import datetime, timezone
        from app.services import reports_common
        with patch.object(reports_common, "datetime") as dt:
            dt.now.side_effect = lambda tz=None: datetime(2026, 12, 8, 18, 31, tzinfo=timezone.utc).astimezone(tz)  # 00:01 IST on the 9th
            self.assertEqual(token_meter._ist_today(), "2026-12-09")

    def test_many_keys_are_written_in_chunks(self):
        with patch.object(token_meter, "_WRITE_BATCH", 2):
            for i in range(5):
                token_meter.record_embedding_tokens(f"t{i}", "embed_knowledge", "jina", "m", 1)
            db = MagicMock()
            self.assertEqual(self._flush_with(db), 5)
        self.assertEqual([len(c.args[1]["p_rows"]) for c in db.rpc.call_args_list], [2, 2, 1])

    def test_missing_prefix_is_added(self):
        token_meter.record_embedding_tokens("tenant-1", "knowledge", "jina", "jina-embeddings-v3", 5)
        self.assertEqual(list(token_meter._pending)[0][2], "embed_knowledge")

    def test_skips_without_tenant(self):
        token_meter.record_embedding_tokens(None, "embed_knowledge", "jina", "m", 5)
        token_meter.record_embedding_tokens("", "embed_knowledge", "jina", "m", 5)
        self.assertEqual(token_meter._pending, {})

    def test_failed_write_is_kept_for_the_next_flush(self):
        token_meter.record_embedding_tokens("tenant-1", "embed_knowledge", "jina", "m", 7)
        broken = MagicMock()
        broken.rpc.side_effect = RuntimeError("db is down")
        self._flush_with(broken)                       # never raises
        token_meter.record_embedding_tokens("tenant-1", "embed_knowledge", "jina", "m", 3)
        db = MagicMock()
        self._flush_with(db)
        [row] = db.rpc.call_args[0][1]["p_rows"]
        self.assertEqual((row["calls"], row["input_tokens"]), (2, 10))

    def test_pending_sums_are_capped_when_the_database_stays_down(self):
        with patch.object(token_meter, "_MAX_PENDING_KEYS", 2):
            for i in range(4):
                token_meter.record_embedding_tokens(f"t{i}", "embed_knowledge", "jina", "m", 1)
            broken = MagicMock()
            broken.rpc.side_effect = RuntimeError("db is down")
            self._flush_with(broken)
        self.assertEqual(len(token_meter._pending), 2)

    def test_record_never_raises(self):
        with patch.object(token_meter, "_ist_today", side_effect=RuntimeError("boom")):
            token_meter.record_embedding_tokens("tenant-1", "embed_knowledge", "jina", "m", 5)


class EmbedPrefixIsReservedTests(unittest.TestCase):
    def test_no_llm_purpose_starts_with_embed(self):
        """An LLM purpose named "embed_..." would vanish from the AI Spend LLM totals.
        Only the three embedding modules may use the prefix."""
        import re
        app_dir = Path(__file__).resolve().parents[1] / "app"
        allowed = {"token_meter.py", "embeddings.py", "memory_embed.py"}
        offenders = []
        for f in app_dir.rglob("*.py"):
            if f.name in allowed:
                continue
            # purpose="embed_x", LLM_PURPOSE = "embed_x", or record_tokens(..., "embed_x", ...)
            src = f.read_text(encoding="utf-8", errors="ignore")
            if re.search(r"""(purpose|PURPOSE)\s*[=:]\s*["']embed_|record_tokens\([^)]*["']embed_""", src):
                offenders.append(str(f.relative_to(app_dir)))
        self.assertEqual(offenders, [])


class ProductOfTests(unittest.TestCase):
    """The AI Spend page splits LLM usage into Anril Sales, Anril Agents and the team's own Testing."""

    def test_companion_purposes_are_agents(self):
        for p in ("companion_reply", "companion_kb_judge", "companion_chip_seed"):
            self.assertEqual(token_meter.product_of(p), "agents", p)

    def test_eval_and_sim_purposes_are_testing(self):
        for p in ("eval_grader", "eval_judge", "eval_owner_brain", "sim_judge", "sim_persona"):
            self.assertEqual(token_meter.product_of(p), "testing", p)

    def test_everything_else_is_sales(self):
        for p in ("ai_reply", "scoring", "sandbox", "knowledge_sort", "unknown", "", None):
            self.assertEqual(token_meter.product_of(p), "sales", p)


# A purpose literal: purpose="x", LLM_PURPOSE = "x", purpose: "x", {"purpose": "x"},
# or record_tokens(tenant_id, "x", ...).
_PURPOSE_LITERAL = re.compile(
    r"""(?:(?:purpose|PURPOSE)["']?\s*[=:]\s*|record_tokens\(\s*[^,()]+,\s*)["']([A-Za-z0-9_]+)["']""")


def _non_agents_purposes(src: str) -> list[str]:
    return [p for p in _PURPOSE_LITERAL.findall(src) if not p.startswith(("companion_", "embed_"))]


class CompanionPurposePrefixTests(unittest.TestCase):
    def test_companion_code_uses_companion_prefix(self):
        """Anril Agents usage is told apart by the "companion_" prefix. A companion feature metered
        under any other name would be counted as Anril Sales on the AI Spend page."""
        companion_dir = Path(__file__).resolve().parents[1] / "app" / "companion"
        offenders = {}
        for f in companion_dir.rglob("*.py"):
            bad = _non_agents_purposes(f.read_text(encoding="utf-8", errors="ignore"))
            if bad:
                offenders[str(f.relative_to(companion_dir))] = bad
        self.assertEqual(offenders, {})

    def test_guard_catches_an_unprefixed_purpose(self):
        src = ('LLM_PURPOSE = "chip_writer"\npurpose="companion_x"\n'
               '{"purpose": "dict_one"}\nrecord_tokens(tenant_id, "positional_one", "gemini", "m", 1, 1)')
        self.assertEqual(_non_agents_purposes(src), ["chip_writer", "dict_one", "positional_one"])


class TestingRunTests(unittest.TestCase):
    """Eval and simulation scripts drive the real reply code against a real client. Their spend must
    land in Testing on the AI Spend page, not in that client's Sales or Agents spend."""

    def tearDown(self):
        token_meter._testing_run = False

    def _recorded_purpose(self, purpose):
        mock_db = MagicMock()
        with patch("app.db.supabase.get_supabase", return_value=mock_db):
            token_meter.record_tokens("tenant-1", purpose, "gemini", "m", 10, 5)
        return mock_db.rpc.call_args[0][1]["p_purpose"]

    def test_a_testing_run_files_every_call_under_eval(self):
        token_meter.mark_process_as_testing()
        self.assertEqual(self._recorded_purpose("companion_reply"), "eval_companion_reply")
        self.assertEqual(self._recorded_purpose("ai_reply"), "eval_ai_reply")
        self.assertEqual(self._recorded_purpose("eval_grader"), "eval_grader")   # already testing
        self.assertEqual(self._recorded_purpose("sim_judge"), "sim_judge")
        self.assertEqual(token_meter.product_of(self._recorded_purpose("companion_reply")), "testing")

    def test_a_normal_process_records_the_purpose_unchanged(self):
        self.assertEqual(self._recorded_purpose("companion_reply"), "companion_reply")

    def test_every_eval_script_marks_itself_as_testing(self):
        """Each eval/simulation entry point must call mark_process_as_testing() under __main__,
        never at import (tests import some of these modules)."""
        backend = Path(__file__).resolve().parents[1]
        scripts = (sorted(backend.glob("evals/**/run*.py")) + sorted(backend.glob("scripts/eval_*.py"))
                   + [backend / "scripts" / "release_check.py", backend / "scripts" / "sim" / "run.py"])
        missing = []
        for f in scripts:
            src = f.read_text(encoding="utf-8", errors="ignore")
            main = src.split('if __name__ == "__main__":', 1)
            if len(main) < 2:
                continue   # not an entry point (e.g. scripts/eval_chart.py only re-exports code)
            if "mark_process_as_testing()" not in main[1]:
                missing.append(str(f.relative_to(backend)))
        self.assertGreaterEqual(len(scripts), 10)
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
