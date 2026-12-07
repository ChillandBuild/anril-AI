"""The AI's wrap-up suggestion: validated, never raises, only pre-fills, writes nothing."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import call_ai_pipeline as pipe
from app.services import call_suggestion as cs
from app.services import call_wrapup as cw
from app.services.call_lines import Line
from app.services.call_marking import CHECKS, MarkResult
from app.services.call_sorting import SortResult
from app.services.call_transcribe import TrackTranscript

NOW = datetime(2026, 11, 29, 6, 0, tzinfo=timezone.utc)
LINES = [Line(1, "telecaller", "Hello"), Line(3, "customer", "I can come Friday 11 AM")]


def _good(**over):
    raw = {
        "outcome": "interested_booked", "temperature": "hot",
        "visit": {"wanted": True, "start_at": (NOW + timedelta(days=2)).isoformat(), "said": "I can come Friday 11 AM"},
        "story": "Customer wants to visit on Friday.", "topic": "Facial",
    }
    raw.update(over)
    return raw


class SuggestWrapupTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, raw):
        with patch.object(cs, "gemini_analysis_json", AsyncMock(return_value=raw)):
            return await cs.suggest_wrapup(LINES, tenant_id="t", now=NOW)

    async def test_good_answer_is_kept(self):
        out = await self._run(_good())
        self.assertEqual(out["version"], 1)
        self.assertEqual(out["manual_status"], "connected")
        self.assertEqual(out["outcome"], "interested_booked")
        self.assertEqual(out["temperature"], "hot")
        self.assertTrue(out["visit"]["wanted"])
        self.assertEqual(out["topic"], "Facial")

    async def test_bad_outcome_and_temperature_dropped(self):
        out = await self._run(_good(outcome="sold_it", temperature="boiling"))
        self.assertNotIn("outcome", out)
        self.assertNotIn("temperature", out)
        self.assertIn("story", out)

    async def test_past_start_at_dropped(self):
        out = await self._run(_good(visit={"wanted": True, "start_at": (NOW - timedelta(days=1)).isoformat(), "said": "yesterday"}))
        self.assertTrue(out["visit"]["wanted"])
        self.assertIsNone(out["visit"]["start_at"])

    async def test_unparseable_start_at_dropped(self):
        out = await self._run(_good(visit={"wanted": True, "start_at": "next friday", "said": "x"}))
        self.assertIsNone(out["visit"]["start_at"])

    async def test_visit_not_wanted_is_dropped(self):
        out = await self._run(_good(visit={"wanted": False, "start_at": None, "said": None}))
        self.assertNotIn("visit", out)

    async def test_nothing_usable_is_none(self):
        self.assertIsNone(await self._run({"outcome": "nope"}))
        self.assertIsNone(await self._run(["not a dict"]))

    async def test_gemini_failure_is_none_not_an_error(self):
        with patch.object(cs, "gemini_analysis_json", AsyncMock(side_effect=RuntimeError("503"))):
            self.assertIsNone(await cs.suggest_wrapup(LINES, tenant_id="t", now=NOW))

    async def test_prompt_time_is_india_time(self):
        # 23:30 UTC on the 29th is 05:00 IST on the 30th, so the customer's "tomorrow" is 1 Dec.
        late = datetime(2026, 11, 29, 23, 30, tzinfo=timezone.utc)
        tomorrow_ist = datetime(2026, 12, 1, 11, 0, tzinfo=cw.IST)
        fake = AsyncMock(return_value=_good(visit={"wanted": True, "start_at": tomorrow_ist.isoformat(), "said": "tomorrow 11"}))
        with patch.object(cs, "gemini_analysis_json", fake):
            out = await cs.suggest_wrapup(LINES, tenant_id="t", now=late)
        prompt = fake.call_args.kwargs["user_prompt"]
        self.assertIn("Right now (India time): 2026-11-30T05:00:00+05:30", prompt)
        self.assertEqual(out["visit"]["start_at"], tomorrow_ist.isoformat())


def _tracks():
    return TrackTranscript(LINES, [(1.0, 2.0)], [(3.0, 5.0)], True)


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def _process(self, group, suggestion):
        db = MagicMock()
        marking = MarkResult(checks=[{"key": c["key"], "full": c["full"], "level": "good" if c["key"] != "crm_update" else None} for c in CHECKS])
        early = None if group == "real_conversation" else {"polite": True, "rude_quote": None, "enquiry_confirmed_early": False, "expected_crm": "other", "crm_matches": None}
        sort = SortResult(group, [], {"next_action": "Call back"}, early, False, None, None)
        with patch.object(pipe, "_load_audio", AsyncMock(return_value=(b"wav", "audio/wav"))), \
             patch.object(pipe, "transcribe_tracks", AsyncMock(return_value=_tracks())), \
             patch.object(pipe, "sort_call", AsyncMock(return_value=sort)), \
             patch.object(pipe, "mark_call", AsyncMock(return_value=marking)), \
             patch.object(pipe, "suggest_wrapup", AsyncMock(return_value=suggestion)) as suggest, \
             patch.object(pipe, "raise_alert"), \
             patch("app.services.knowledge_service.get_knowledge_context", AsyncMock(return_value="")):
            await pipe._process(db, {"id": "c", "tenant_id": "t", "duration_seconds": 90, "lead_id": None}, None)
        saved = [c.args[0] for c in db.table.return_value.update.call_args_list if "evaluation" in c.args[0]]
        return saved[-1]["evaluation"], suggest

    async def test_real_conversation_stores_suggestion(self):
        evaluation, _ = await self._process("real_conversation", {"version": 1, "outcome": "converted"})
        self.assertEqual(evaluation["suggestion"]["outcome"], "converted")

    async def test_failure_still_saves_evaluation(self):
        evaluation, _ = await self._process("real_conversation", None)
        self.assertNotIn("suggestion", evaluation)
        self.assertIn("checks", evaluation)

    async def test_other_groups_get_no_suggestion(self):
        evaluation, suggest = await self._process("early_exit", {"version": 1})
        suggest.assert_not_called()
        self.assertNotIn("suggestion", evaluation)


class ContextTests(unittest.TestCase):
    SUG = {"version": 1, "manual_status": "connected", "outcome": "converted"}

    def test_unwrapped_call_gets_suggestion(self):
        row = {"provider": "telecmi", "status": "completed", "duration_seconds": 80, "manual_status": None,
               "evaluation": {"suggestion": self.SUG}}
        self.assertEqual(cw.wrapup_context(row, 0, NOW)["ai_suggestion"], self.SUG)

    def test_wrapped_call_gets_none(self):
        row = {"manual_status": "connected", "evaluation": {"suggestion": self.SUG}}
        self.assertIsNone(cw.wrapup_context(row, 0, NOW)["ai_suggestion"])

    def test_no_row_or_no_suggestion_is_none(self):
        self.assertIsNone(cw.wrapup_context(None, 0, NOW)["ai_suggestion"])
        self.assertIsNone(cw.wrapup_context({"evaluation": None}, 0, NOW)["ai_suggestion"])


class RouteWritesNothingTests(unittest.IsolatedAsyncioTestCase):
    async def test_route_only_reads(self):
        from app.routes import calls
        db = MagicMock()
        row = {"id": "c1", "provider": "telecmi", "status": "completed", "duration_seconds": 80, "lead_id": None,
               "manual_status": None, "evaluation": {"suggestion": ContextTests.SUG}}
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [row]
        with patch.object(calls, "get_supabase", return_value=db):
            out = await calls.get_wrapup_context(lead_id=None, call_log_id="00000000-0000-0000-0000-000000000001", ctx={"tenant_id": "t"})
        self.assertEqual(out["ai_suggestion"], ContextTests.SUG)
        db.table.return_value.update.assert_not_called()
        db.table.return_value.insert.assert_not_called()
        db.table.return_value.upsert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
