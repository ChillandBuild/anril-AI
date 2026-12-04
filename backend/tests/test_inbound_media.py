"""A file a customer sends: read and answered, handed to the team, or the fixed video line
(services/inbound_media.py). One reply per burst; the fixed lines at most once per 6 hours."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import inbound_media
from app.services import media_reader as reader
from app.services.handover_triggers import REASONS
from tests.fake_supabase import FakeSupabase

T, LEAD = "t1", "lead-1"
JPEG = b"\xff\xd8\xff" + b"0" * 50
PDF_LONG = b"%PDF-1.4\n" + b"<< /Type /Page >>\n" * 5
INBOX_ON = {"enabled": True, "triggers": [], "channels": ["whatsapp", "instagram", "facebook"]}


class HandleTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.add("leads", id=LEAD, tenant_id=T, assigned_to=None)
        self.db.add("tenants", id=T, name="Kelirsm")
        self.cfg = dict(INBOX_ON)
        self.ai_on = True
        self.read_result = reader.MediaRead(note="A blue kurti with a size M tag", kind="question")
        self.reader = AsyncMock(side_effect=lambda *a, **k: self.read_result)
        self.escalate = MagicMock()
        self.sent: list[str] = []
        patches = [
            patch.object(inbound_media, "get_inbox_config", side_effect=lambda t: self.cfg),
            patch.object(inbound_media, "ai_replies_allowed_for_lead", side_effect=lambda *a: self.ai_on),
            patch.object(inbound_media, "note_lead_message"),
            patch.object(inbound_media.media_reader, "read", self.reader),
            patch("app.services.ai_reply._trigger_chat_escalation", self.escalate),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    async def send_text(self, text):
        self.sent.append(text)
        return f"wamid.out{len(self.sent)}"

    def inbound(self, mid, media_type="image"):
        return self.db.add("messages", id=f"row-{mid}", lead_id=LEAD, tenant_id=T, direction="inbound",
                           channel="whatsapp", meta_message_id=mid, media_type=media_type, content="[image]")

    def go(self, mid="m1", media_type="image", mime="image/jpeg", data=JPEG, caption="", channel="whatsapp"):
        if not any(r.get("meta_message_id") == mid for r in self.db.rows("messages")):
            self.inbound(mid, media_type)
        return asyncio.run(inbound_media.handle(
            self.db, tenant_id=T, lead_id=LEAD, channel=channel, message_id=mid, media_type=media_type,
            mime=mime, data=data, caption=caption, send_text=self.send_text))

    def reasons(self):
        return [c.kwargs["reason"] for c in self.escalate.call_args_list]

    def test_sticker_gets_nothing(self):
        self.assertIsNone(self.go(media_type="sticker", mime="image/webp"))
        self.assertEqual(self.sent, [])
        self.escalate.assert_not_called()
        self.reader.assert_not_awaited()

    def test_video_gets_video_line_and_handover(self):
        self.assertIsNone(self.go(media_type="video", mime="video/mp4", data=b"v"))
        self.assertEqual(self.sent, [reader.VIDEO_TEXT])
        self.assertEqual(self.reasons(), [REASONS["J"]])
        out = [r for r in self.db.rows("messages") if r.get("direction") == "outbound"]
        self.assertEqual(out[0]["content"], reader.VIDEO_TEXT)
        self.assertEqual(out[0]["reply_source"], "automation")
        self.assertFalse(out[0]["is_ai_generated"])

    def test_long_pdf_gets_handover_line_not_read(self):
        self.assertIsNone(self.go(media_type="document", mime="application/pdf", data=PDF_LONG))
        self.reader.assert_not_awaited()
        self.assertEqual(self.sent, [reader.HANDOVER_TEXT])
        self.assertEqual(self.reasons(), [REASONS["J"]])

    def test_word_file_not_read(self):
        self.go(media_type="document", mime="application/msword", data=b"doc")
        self.reader.assert_not_awaited()
        self.assertEqual(self.sent, [reader.HANDOVER_TEXT])

    def test_photo_setting_on_hands_over_without_reading(self):
        self.cfg = {**INBOX_ON, "triggers": ["I"]}
        self.go()
        self.reader.assert_not_awaited()
        self.assertEqual(self.reasons(), [REASONS["I"]])
        self.assertEqual(self.sent, [reader.HANDOVER_TEXT])

    def test_question_photo_is_answered_with_note(self):
        got = self.go(caption="do you have this in red?")
        self.assertEqual(got, "[Photo: A blue kurti with a size M tag]")
        self.assertEqual(self.sent, [])
        self.escalate.assert_not_called()
        self.assertEqual(self.reader.await_args.args[4], "do you have this in red?")
        self.assertEqual(self.reader.await_args.args[5], "Kelirsm")

    def test_question_pdf_note_is_labelled_pdf(self):
        self.read_result = reader.MediaRead(note="A fee receipt", kind="question")
        got = self.go(media_type="document", mime="application/pdf", data=b"%PDF-1.4\n<< /Type /Page >>\n")
        self.assertEqual(got, "[PDF: A fee receipt]")

    def test_for_team_photo_hands_over(self):
        self.read_result = reader.MediaRead(note="An Aadhaar card", kind="for_team")
        self.assertIsNone(self.go())
        self.assertEqual(self.reasons(), [REASONS["J"]])
        self.assertEqual(self.sent, [reader.HANDOVER_TEXT])

    def test_note_saved_on_row(self):
        self.go()
        row = next(r for r in self.db.rows("messages") if r.get("meta_message_id") == "m1")
        self.assertEqual(row["media_note"], "A blue kurti with a size M tag")

    def test_ai_off_sends_nothing(self):
        self.ai_on = False
        self.assertIsNone(self.go(media_type="video", mime="video/mp4", data=b"v"))
        self.assertIsNone(self.go(mid="m2"))
        self.assertEqual(self.sent, [])
        self.reader.assert_not_awaited()
        self.escalate.assert_not_called()

    def test_ai_off_still_honours_photo_setting(self):
        self.ai_on = False
        self.cfg = {**INBOX_ON, "triggers": ["I"]}
        self.go()
        self.assertEqual(self.reasons(), [REASONS["I"]])
        self.assertEqual(self.sent, [])

    def test_inbox_off_still_sends_the_line_but_no_handover(self):
        self.cfg = {"enabled": False}
        self.go(media_type="video", mime="video/mp4", data=b"v")
        self.assertEqual(self.sent, [reader.VIDEO_TEXT])
        self.escalate.assert_not_called()

    def test_handover_line_once_per_6h(self):
        # The fake database stamps rows in Jan 2026: stretch the window so they count as recent.
        with patch.object(inbound_media, "LINE_DEDUPE_HOURS", 24 * 365 * 5):
            for mid in ("m1", "m2", "m3"):
                self.go(mid=mid, media_type="document", mime="application/msword", data=b"doc")
        self.assertEqual(self.sent, [reader.HANDOVER_TEXT])

    def test_an_old_line_does_not_block_a_new_one(self):
        self.go(mid="m1", media_type="document", mime="application/msword", data=b"doc")
        self.go(mid="m2", media_type="document", mime="application/msword", data=b"doc")
        self.assertEqual(len(self.sent), 2)  # Jan 2026 rows are far outside 6 hours

    def test_burst_of_photos_gets_one_reply(self):
        for mid in ("m1", "m2", "m3"):
            self.inbound(mid)
        answers = [self.go(mid=mid) for mid in ("m1", "m2", "m3")]
        self.assertEqual([a is not None for a in answers], [False, False, True])
        self.assertEqual(self.reader.await_count, 3)  # every photo still gets its note

    def test_a_text_after_a_photo_does_not_silence_the_photo(self):
        # The text is answered on its own; the photo still gets its answer (tagged to it by generate_reply).
        self.inbound("m1")
        self.db.add("messages", lead_id=LEAD, tenant_id=T, direction="inbound", channel="whatsapp",
                    meta_message_id="t1", content="price?")
        self.assertEqual(self.go(mid="m1"), "[Photo: A blue kurti with a size M tag]")

    def test_the_set_answer_waits_until_every_photo_is_read(self):
        self.inbound("m1")
        self.inbound("m2")
        first_read_done = asyncio.Event()
        notes_seen_when_answering = []

        async def slow_first(db, tenant_id, data, mime, caption, business):
            if self.reader.await_count == 1:
                await asyncio.sleep(0.3)
                first_read_done.set()
            return self.read_result

        self.reader.side_effect = slow_first

        async def both():
            async def answer_last():
                line = await inbound_media.handle(
                    self.db, tenant_id=T, lead_id=LEAD, channel="whatsapp", message_id="m2", media_type="image",
                    mime="image/jpeg", data=JPEG, caption="", send_text=self.send_text)
                notes_seen_when_answering.append(first_read_done.is_set())
                return line
            first = inbound_media.handle(
                self.db, tenant_id=T, lead_id=LEAD, channel="whatsapp", message_id="m1", media_type="image",
                mime="image/jpeg", data=JPEG, caption="", send_text=self.send_text)
            return await asyncio.gather(first, answer_last())

        with patch.object(inbound_media, "_WAIT_STEP_SECONDS", 0.02):
            answers = asyncio.run(both())
        self.assertEqual([a is not None for a in answers], [False, True])  # one answer for the set
        self.assertEqual(notes_seen_when_answering, [True])  # it waited for the first photo's note
        self.assertEqual(inbound_media._reading, {})

    def test_a_sticker_after_a_question_photo_does_not_swallow_the_answer(self):
        self.inbound("m1")
        self.inbound("s1", media_type="sticker")  # stickers get no reply, so the photo must answer
        self.assertEqual(self.go(mid="m1"), "[Photo: A blue kurti with a size M tag]")


class FileHandoverAllowedTests(unittest.TestCase):
    def test_needs_inbox_on_and_the_channel(self):
        self.assertTrue(inbound_media.file_handover_allowed(INBOX_ON, "instagram"))
        self.assertFalse(inbound_media.file_handover_allowed({**INBOX_ON, "enabled": False}, "whatsapp"))
        self.assertFalse(inbound_media.file_handover_allowed({**INBOX_ON, "channels": ["whatsapp"]}, "facebook"))


if __name__ == "__main__":
    unittest.main()
