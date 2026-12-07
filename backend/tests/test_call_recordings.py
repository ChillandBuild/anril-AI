"""Call recordings are private (security finding 2026-12-03).

The `call-recordings` bucket used to be public and call_logs.recording_url held a
permanent public link: anyone with it could play a customer's call. Now the column
holds the object's path, and every API response swaps it for a short-lived signed
link. Older rows still hold the old public link; those must keep playing.
"""
import ast
import asyncio
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import call_recordings as rec

LEGACY = "https://abc.supabase.co/storage/v1/object/public/call-recordings/c1.wav"


def _db(signed=None, error=None):
    db = MagicMock()
    bucket = db.storage.from_.return_value
    if error:
        bucket.create_signed_urls.side_effect = error
    else:
        bucket.create_signed_urls.side_effect = lambda paths, seconds: [
            {"path": p, "signedURL": f"https://signed.test/{p}?token=t", "signedUrl": f"https://signed.test/{p}?token=t", "error": None}
            for p in paths
        ] if signed is None else signed
    return db, bucket


class RecordingPathTests(unittest.TestCase):
    def test_a_bare_path_is_the_path(self):
        self.assertEqual(rec.recording_path("c1.wav"), "c1.wav")

    def test_an_old_public_link_becomes_its_path(self):
        self.assertEqual(rec.recording_path(LEGACY), "c1.wav")
        self.assertEqual(rec.recording_path(LEGACY + "?download=1"), "c1.wav")

    def test_a_link_to_anywhere_else_is_never_passed_through(self):
        self.assertIsNone(rec.recording_path("https://evil.test/c1.wav"))
        self.assertIsNone(rec.recording_path("https://abc.supabase.co/storage/v1/object/public/other-bucket/c1.wav"))

    def test_empty_values(self):
        self.assertIsNone(rec.recording_path(None))
        self.assertIsNone(rec.recording_path(""))


class SignRecordingsTests(unittest.TestCase):
    def setUp(self):
        rec._signed_cache.clear()

    def test_a_poll_gets_the_same_link_so_a_playing_recording_is_not_restarted(self):
        """RecentCallsTab reloads every 10 s while a call is processing; a new src would restart the player."""
        db, bucket = _db()
        first = rec.sign_recordings(db, [{"recording_url": "c1.wav"}])[0]["recording_url"]
        bucket.create_signed_urls.side_effect = lambda paths, s: [{"path": p, "signedURL": "https://signed.test/NEW", "error": None} for p in paths]
        again = rec.sign_recordings(db, [{"recording_url": "c1.wav"}])[0]["recording_url"]
        self.assertEqual(first, again)
        bucket.create_signed_urls.assert_called_once()

    def test_a_link_with_under_an_hour_left_is_replaced(self):
        db, bucket = _db()
        with patch.object(rec.time, "monotonic", return_value=1000.0):
            rec.sign_recordings(db, [{"recording_url": "c1.wav"}])
        later = 1000.0 + rec.SIGNED_LINK_SECONDS - 59 * 60
        with patch.object(rec.time, "monotonic", return_value=later):
            rec.sign_recordings(db, [{"recording_url": "c1.wav"}])
        self.assertEqual(bucket.create_signed_urls.call_count, 2)

    def test_swaps_stored_values_for_four_hour_signed_links_in_one_batch(self):
        db, bucket = _db()
        rows = [{"id": "c1", "recording_url": LEGACY}, {"id": "c2", "recording_url": "c2.wav"},
                {"id": "c3", "recording_url": "c2.wav"}]

        out = rec.sign_recordings(db, rows)

        db.storage.from_.assert_called_with("call-recordings")
        bucket.create_signed_urls.assert_called_once()
        paths, seconds = bucket.create_signed_urls.call_args.args
        self.assertEqual(sorted(paths), ["c1.wav", "c2.wav"])
        self.assertEqual(seconds, 4 * 60 * 60)
        self.assertEqual(out[0]["recording_url"], "https://signed.test/c1.wav?token=t")
        self.assertEqual(out[1]["recording_url"], "https://signed.test/c2.wav?token=t")
        self.assertEqual(out[2]["recording_url"], "https://signed.test/c2.wav?token=t")

    def test_rows_without_a_recording_make_no_storage_call(self):
        db, bucket = _db()
        out = rec.sign_recordings(db, [{"id": "c1", "recording_url": None}, {"id": "c2"}])
        bucket.create_signed_urls.assert_not_called()
        self.assertIsNone(out[0]["recording_url"])
        self.assertNotIn("recording_url", out[1])

    def test_a_foreign_link_is_dropped_not_returned(self):
        db, _ = _db()
        out = rec.sign_recordings(db, [{"id": "c1", "recording_url": "https://evil.test/x.wav"}])
        self.assertIsNone(out[0]["recording_url"])

    def test_storage_down_hides_the_player_instead_of_failing_the_list(self):
        db, _ = _db(error=RuntimeError("storage unavailable"))
        out = rec.sign_recordings(db, [{"id": "c1", "recording_url": "c1.wav", "score": 7}])
        self.assertIsNone(out[0]["recording_url"])
        self.assertEqual(out[0]["score"], 7)

    def test_a_file_storage_cannot_find_gets_no_link(self):
        db, _ = _db(signed=[{"path": "c1.wav", "signedURL": None, "signedUrl": None, "error": "Either the object does not exist"}])
        out = rec.sign_recordings(db, [{"id": "c1", "recording_url": "c1.wav"}])
        self.assertIsNone(out[0]["recording_url"])

    def test_nested_call_lists_are_left_alone(self):
        """Only the top-level rows carry recording_url; a nested lead dict is untouched."""
        db, _ = _db()
        out = rec.sign_recordings(db, [{"id": "c1", "recording_url": "c1.wav", "leads": {"name": "Keerthi"}}])
        self.assertEqual(out[0]["leads"], {"name": "Keerthi"})


class DownloadRecordingTests(unittest.TestCase):
    def test_reads_old_and_new_rows_from_the_private_bucket(self):
        db, bucket = _db()
        bucket.download.return_value = b"RIFF"
        self.assertEqual(rec.download_recording(db, LEGACY), b"RIFF")
        bucket.download.assert_called_with("c1.wav")
        rec.download_recording(db, "c2.wav")
        bucket.download.assert_called_with("c2.wav")

    def test_a_foreign_link_is_never_fetched(self):
        db, bucket = _db()
        with self.assertRaises(RuntimeError):
            rec.download_recording(db, "https://evil.test/x.wav")
        bucket.download.assert_not_called()


ROUTES_DIR = Path(__file__).resolve().parents[1] / "app" / "routes"
# A call_logs select whose columns contain one of these can send recording_url to a browser.
_READS_RECORDING = ("recording_url", "CALL_CARD_FIELDS", "*")


# Helpers that hand unsigned rows to a route that signs them (and to read-only callers that drop the path).
_SIGNED_BY_ITS_ROUTE = {
    "call_review.py:lead_call_cards": "review_lead_calls signs it; the client MCP tool reports has_recording only",
}


def _reads_call_log_recordings(source: str, func: ast.AST) -> bool:
    """True when the function runs db.table("call_logs")...select(<columns with recording_url>)."""
    for call in ast.walk(func):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "select"):
            continue
        node, on_call_logs = call.func.value, False
        while isinstance(node, (ast.Call, ast.Attribute)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "table"
                    and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "call_logs"):
                on_call_logs = True
                break
            node = node.func if isinstance(node, ast.Call) else node.value
        columns = ast.get_source_segment(source, call.args[0]) if call.args else ""
        if on_call_logs and any(m in (columns or "") for m in _READS_RECORDING):
            return True
    return False


class EveryRouteSignsTests(unittest.TestCase):
    """Guard: any route function that reads call_logs.recording_url (by name, via
    CALL_CARD_FIELDS, or with select("*")) must pass it through sign_recordings, or,
    for a file export, write has_recording instead. A new route that forgets would
    hand out a dead path (or, before the bucket flip, a public one)."""

    def test_every_call_log_reader_signs_or_drops_the_link(self):
        missing = []
        for path in sorted(ROUTES_DIR.glob("*.py")):
            source = path.read_text()
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                body = ast.get_source_segment(source, node) or ""
                if not _reads_call_log_recordings(source, node):
                    continue
                if "sign_recordings" in body or "has_recording" in body:
                    continue
                if f"{path.name}:{node.name}" in _SIGNED_BY_ITS_ROUTE:
                    continue
                missing.append(f"{path.name}:{node.lineno} {node.name}")
        self.assertEqual(missing, [], "these routes return recording_url without signing it")


class RemoveRecordingsTests(unittest.TestCase):
    """A deleted call must not leave its audio behind (26 of 29 files were orphans on 2026-12-03)."""

    def test_removes_old_and_new_rows_files_in_one_call(self):
        db, bucket = _db()
        self.assertEqual(rec.remove_recordings(db, ["c2.wav", LEGACY, None, "c2.wav"]), 2)
        bucket.remove.assert_called_once_with(["c1.wav", "c2.wav"])

    def test_a_foreign_link_or_no_recording_touches_nothing(self):
        db, bucket = _db()
        self.assertEqual(rec.remove_recordings(db, ["https://evil.test/x.wav", None, ""]), 0)
        bucket.remove.assert_not_called()

    def test_storage_down_never_fails_the_delete(self):
        """The row is already gone; the nightly sweep removes the file later."""
        db, bucket = _db()
        bucket.remove.side_effect = RuntimeError("storage down")
        self.assertEqual(rec.remove_recordings(db, ["c1.wav"]), 0)


ID_A = "4bf791b2-b724-4c5e-9696-9361f6ecea85"
ID_B = "9c1c3907-0fe9-490a-993f-d57696b3612a"
ID_C = "ed296fa2-b80b-465b-9a43-1ed023b64eaf"
NOW = datetime(2026, 12, 4, 22, 20, tzinfo=timezone.utc)
OLD = "2026-12-01T05:43:10.739Z"
NEW = "2026-12-04T20:00:00.000Z"  # 2 h before the sweep: may still be mid-upload


def _sweep_db(files: list[dict], existing_ids: set[str], page_size: int = 100):
    """files: what storage list() returns; existing_ids: call_logs ids still in the table."""
    db = MagicMock()
    bucket = db.storage.from_.return_value
    bucket.list.side_effect = lambda path=None, options=None: files[options["offset"]:options["offset"] + options["limit"]]

    def table(name):
        assert name == "call_logs", name
        q = MagicMock()

        def in_(col, ids):
            assert col == "id"
            q.execute.return_value.data = [{"id": i} for i in ids if i in existing_ids]
            return q
        q.select.return_value.in_.side_effect = in_
        return q
    db.table.side_effect = table
    return db, bucket


def _removed(bucket) -> list[str]:
    return sorted(p for call in bucket.remove.call_args_list for p in call.args[0])


class SweepOrphanRecordingsTests(unittest.TestCase):
    """The nightly sweep catches every path: cascades, operator clears, dashboard deletes, a late upload."""

    def test_removes_only_old_files_whose_call_row_is_gone(self):
        files = [
            {"name": f"{ID_A}.wav", "created_at": OLD},   # row exists -> keep
            {"name": f"{ID_B}.wav", "created_at": OLD},   # row gone -> remove
            {"name": f"{ID_C}.mp3", "created_at": NEW},   # row gone but under 24 h -> keep for now
            {"name": "notes.txt", "created_at": OLD},     # not a recording name -> never touched
            {"name": f"{ID_C}.wav"},                      # no age -> keep
        ]
        db, bucket = _sweep_db(files, {ID_A})
        # brake needs 20+ orphans, so 1 of 5 goes ahead
        self.assertEqual(rec.sweep_orphan_recordings(db, now=NOW), 1)
        self.assertEqual(_removed(bucket), [f"{ID_B}.wav"])

    def test_reads_every_page_of_the_bucket(self):
        ids = [f"00000000-0000-4000-8000-{i:012d}" for i in range(250)]
        files = [{"name": f"{i}.wav", "created_at": OLD} for i in ids]
        keep = set(ids[:200])  # 50 gone of 250: under half, so no brake
        db, bucket = _sweep_db(files, keep)
        self.assertEqual(rec.sweep_orphan_recordings(db, now=NOW), 50)
        self.assertEqual(_removed(bucket), sorted(f"{i}.wav" for i in ids[200:]))
        self.assertGreaterEqual(bucket.list.call_count, 3)

    def test_safety_brake_when_most_of_the_bucket_looks_orphaned(self):
        """A broken id lookup would make every file look orphaned: skip the night, delete nothing."""
        ids = [f"00000000-0000-4000-8000-{i:012d}" for i in range(30)]
        db, bucket = _sweep_db([{"name": f"{i}.wav", "created_at": OLD} for i in ids], existing_ids=set())
        with self.assertLogs(rec.logger, "ERROR"):
            self.assertEqual(rec.sweep_orphan_recordings(db, now=NOW), 0)
        bucket.remove.assert_not_called()

    def test_a_few_orphans_in_a_small_bucket_still_go(self):
        """3 files, 2 deleted calls: over half, but too few for the brake to mean anything."""
        files = [{"name": f"{i}.wav", "created_at": OLD} for i in (ID_A, ID_B, ID_C)]
        db, bucket = _sweep_db(files, {ID_A})
        self.assertEqual(rec.sweep_orphan_recordings(db, now=NOW), 2)

    def test_a_timestamp_without_a_zone_is_read_as_utc(self):
        db, bucket = _sweep_db([{"name": f"{ID_B}.wav", "created_at": "2026-12-01T05:43:10.739"}], set())
        self.assertEqual(rec.sweep_orphan_recordings(db, now=NOW), 1)

    def test_a_failed_row_lookup_deletes_nothing(self):
        db, bucket = _sweep_db([{"name": f"{ID_B}.wav", "created_at": OLD}], set())
        db.table.side_effect = RuntimeError("db down")
        with self.assertRaises(RuntimeError):
            rec.sweep_orphan_recordings(db, now=NOW)
        bucket.remove.assert_not_called()


class DeletePathsRemoveTheFileTests(unittest.TestCase):
    """The two buttons people press remove the file at once, so it and any open 4-hour link die immediately."""

    def test_delete_call_removes_its_recording(self):
        from app.routes import calls
        db = MagicMock()
        db.table.return_value.delete.return_value.eq.return_value.eq.return_value.execute.return_value.data = [
            {"id": ID_A, "recording_url": f"{ID_A}.wav"}]
        with patch.object(calls, "get_supabase", return_value=db):
            out = asyncio.run(calls.delete_call_log(ID_A, {"tenant_id": "t1"}))
        self.assertEqual(out, {"deleted": True})
        db.storage.from_.return_value.remove.assert_called_once_with([f"{ID_A}.wav"])

    def test_clear_data_removes_every_call_recording_of_the_lead(self):
        from app.services import lead_wipe
        db = MagicMock()
        calls_q = MagicMock()
        calls_q.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [
            {"recording_url": f"{ID_A}.wav"}, {"recording_url": None}, {"recording_url": LEGACY}]
        db.table.side_effect = lambda name: calls_q if name == "call_logs" else MagicMock()
        with patch.object(lead_wipe, "_cancel_open_links", AsyncMock(return_value=0)):
            asyncio.run(lead_wipe.wipe_lead(db, "lead-1", "t1"))
        db.storage.from_.return_value.remove.assert_called_once_with([f"{ID_A}.wav", "c1.wav"])


if __name__ == "__main__":
    unittest.main()
