"""The AI reads a customer's photo or short PDF and says whether it is a question it can answer or
something for the team (services/media_reader.py). Videos, long or unreadable files never reach it."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import media_reader as reader
from tests.fake_supabase import FakeSupabase

T = "t1"


def pdf(pages: int) -> bytes:
    """Just enough of a PDF for the page count: one page object per page, plus the page tree."""
    body = b"".join(b"%d 0 obj << /Type /Page /Parent 1 0 R >> endobj\n" % (n + 2) for n in range(pages))
    return b"%PDF-1.4\n1 0 obj << /Type /Pages /Count " + str(pages).encode() + b" >> endobj\n" + body + b"%%EOF"


JPEG = b"\xff\xd8\xff" + b"0" * 100


class DecideTests(unittest.TestCase):
    def test_decide_table(self):
        d = reader.decide
        self.assertEqual(d("sticker", "image/webp", JPEG, False), "ignore")
        self.assertEqual(d("video", "video/mp4", b"x", False), "video")
        self.assertEqual(d("image", "image/jpeg", JPEG, True), "handover")  # photo setting on
        self.assertEqual(d("image", "image/jpeg", None, False), "handover")  # file not kept
        self.assertEqual(d("image", "image/jpeg", b"x" * (reader.MAX_READ_BYTES + 1), False), "handover")
        self.assertEqual(d("image", "image/jpeg", JPEG, False), "read")
        self.assertEqual(d("image", "image/png; charset=x", JPEG, False), "read")
        self.assertEqual(d("image", "image/gif", JPEG, False), "handover")
        self.assertEqual(d("document", "application/pdf", pdf(3), False), "read")
        self.assertEqual(d("document", "application/pdf", pdf(4), False), "handover")
        self.assertEqual(d("document", "application/pdf", b"%PDF garbage", False), "handover")
        docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        self.assertEqual(d("document", docx, b"PK\x03\x04", False), "handover")
        # The photo setting is about photos: a PDF is still read.
        self.assertEqual(d("document", "application/pdf", pdf(1), True), "read")


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()

    def run_read(self, answer=None, error=None):
        mock = AsyncMock(return_value=answer, side_effect=error)
        with patch("app.services.gemini_client.gemini_read_file", mock), \
             patch.object(reader, "_model", return_value="gemini-3.1-flash-lite"), \
             patch.object(reader, "meter") as meter:
            got = asyncio.run(reader.read(self.db, T, JPEG, "image/jpeg", "is this ok?", "Kelirsm"))
        return got, mock, meter

    def test_read_parses_json(self):
        got, mock, _ = self.run_read('```json\n{"note": "A blue kurti, size M tag", "kind": "question"}\n```')
        self.assertEqual(got, reader.MediaRead(note="A blue kurti, size M tag", kind="question"))
        kwargs = mock.await_args.kwargs
        self.assertEqual(kwargs["purpose"], "read_chat_media")
        self.assertEqual(kwargs["max_tokens"], 400)
        self.assertEqual(kwargs["model"], "gemini-3.1-flash-lite")
        self.assertIn("Kelirsm", mock.await_args.args[2])
        self.assertIn("is this ok?", mock.await_args.args[2])

    def test_note_is_cut_to_200(self):
        got, _, _ = self.run_read('{"note": "%s", "kind": "for_team"}' % ("x" * 500))
        self.assertEqual(len(got.note), 200)

    def test_unreadable_answer_means_for_team(self):
        for answer, error in (("It looks like an ID card.", None), ('{"note": "x", "kind": "maybe"}', None),
                              ("{not json", None), (None, TimeoutError())):
            got, _, _ = self.run_read(answer, error)
            self.assertEqual(got.kind, "for_team", answer)

    def test_read_meters_once(self):
        _, _, meter = self.run_read('{"note": "n", "kind": "question"}')
        meter.assert_called_once_with(self.db, T, "ai_read_media")


if __name__ == "__main__":
    unittest.main()
