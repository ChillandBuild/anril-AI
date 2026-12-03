"""Call recordings are private (security finding 2026-12-03).

The `call-recordings` bucket used to be public and call_logs.recording_url held a
permanent public link: anyone with it could play a customer's call. Now the column
holds the object's path, and every API response swaps it for a short-lived signed
link. Older rows still hold the old public link; those must keep playing.
"""
import ast
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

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


if __name__ == "__main__":
    unittest.main()
