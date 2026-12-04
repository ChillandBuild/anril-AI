"""The reply model sees what the AI saw in an earlier photo or PDF (ai_reply._recent_thread)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.ai_reply import _recent_thread
from tests.fake_supabase import FakeSupabase


class RecentThreadNoteTests(unittest.TestCase):
    def test_recent_thread_appends_note(self):
        db = FakeSupabase()
        db.add("messages", lead_id="L", tenant_id="t1", direction="inbound", content="[image]",
               media_type="image", media_note="A blue kurti, size M")
        db.add("messages", lead_id="L", tenant_id="t1", direction="inbound", content="is this in stock?",
               media_type="document", media_note="A price list, 2 pages")
        db.add("messages", lead_id="L", tenant_id="t1", direction="outbound", content="Yes it is")
        rows = _recent_thread(db, "L", tenant_id="t1")
        self.assertEqual([r["content"] for r in rows], [
            "Yes it is",
            "is this in stock?\n[PDF: A price list, 2 pages]",
            "[Photo: A blue kurti, size M]",
        ])

    def test_uncaptioned_photo_matches_the_message_sent_to_the_reply_engine(self):
        # inbound_media.handle returns "[Photo: note]" for a photo with no words; the history row must
        # read the same, or generate_reply appends the message again and the model sees the photo twice.
        db = FakeSupabase()
        db.add("messages", lead_id="L", tenant_id="t1", direction="inbound", content="[image]",
               media_type="image", media_note="A red saree")
        self.assertEqual(_recent_thread(db, "L", tenant_id="t1")[0]["content"], "[Photo: A red saree]")


if __name__ == "__main__":
    unittest.main()
