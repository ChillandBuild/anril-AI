"""Instagram / Facebook chats keep the customer's files and show what the business sends from the
Instagram app or the Page inbox (services/social_media_messages.py)."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import media_store
from app.services import social_media_messages as social
from tests.fake_supabase import FakeStorage, FakeSupabase

T = "t1"
LEAD = "lead-1"


def photo(url="https://cdn.example/a.jpg", **payload):
    return {"type": "image", "payload": {"url": url, **payload}}


class ParseTests(unittest.TestCase):
    def test_parse_maps_types_and_drops_shares(self):
        msg = {"attachments": [
            photo(), {"type": "video", "payload": {"url": "https://v"}},
            {"type": "audio", "payload": {"url": "https://a"}},
            {"type": "file", "payload": {"url": "https://f", "name": "Quote.pdf"}},
            {"type": "share", "payload": {"url": "https://s"}}, {"type": "ig_reel", "payload": {"url": "https://r"}},
            {"type": "story_mention", "payload": {"url": "https://m"}}, {"type": "image", "payload": {}},
        ]}
        got = social.parse_attachments(msg)
        self.assertEqual([a["media_type"] for a in got], ["image", "video", "audio", "document"])
        self.assertEqual(got[3]["filename"], "Quote.pdf")

    def test_sticker_detected(self):
        self.assertEqual(social.parse_attachments({"attachments": [photo(sticker_id=369239263222822)]})[0]["media_type"],
                         "sticker")

    def test_two_photos_make_two_rows(self):
        rows = social.message_rows(tenant_id=T, lead_id=LEAD, channel="instagram", mid="MID", text="",
                                   attachments=social.parse_attachments({"attachments": [photo(), photo()]}),
                                   direction="inbound")
        self.assertEqual([r["meta_message_id"] for r in rows], ["MID", "MID#1"])
        self.assertEqual([r["content"] for r in rows], ["[image]", "[image]"])
        self.assertEqual(rows[0]["media_url"], f"store:{media_store.store_key('MID', 0)}")
        self.assertNotEqual(rows[0]["media_url"], rows[1]["media_url"])

    def test_facebook_rows_use_fb_message_id(self):
        rows = social.message_rows(tenant_id=T, lead_id=LEAD, channel="facebook", mid="FB1", text="hi",
                                   attachments=[], direction="inbound", via_ad_referral=True)
        self.assertEqual(rows, [{"lead_id": LEAD, "tenant_id": T, "channel": "facebook", "direction": "inbound",
                                 "is_ai_generated": False, "content": "hi", "fb_message_id": "FB1",
                                 "via_ad_referral": True}])


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.storage = FakeStorage()
        self.db.add("leads", id=LEAD, tenant_id=T, ig_user_id="IGU", fb_user_id="FBU")
        self.downloads = []
        self.handle = AsyncMock(return_value=None)  # services/inbound_media.py has its own tests
        p = patch("app.services.inbound_media.handle", self.handle)
        p.start()
        self.addCleanup(p.stop)

    async def fake_keep(self, db, tenant_id, url, key, media_type):
        self.downloads.append(url)
        if "expired" in url:
            return None
        data = {"audio": b"AUDIO", "document": b"%PDF"}.get(media_type, b"\xff\xd8")
        media_store.save(db, tenant_id, key, data, "x/y", media_type)
        return data, {"audio": "audio/mp4", "document": "application/pdf"}.get(media_type, "image/jpeg")

    def go(self, coro):
        with patch.object(social, "ECHO_SETTLE_SECONDS", 0), \
             patch.object(media_store, "keep_from_url", self.fake_keep):
            return asyncio.run(coro)

    def inbound(self, channel, attachments, mid="MID"):
        rows = social.message_rows(tenant_id=T, lead_id=LEAD, channel=channel, mid=mid, text="",
                                   attachments=attachments, direction="inbound")
        self.db.tables.setdefault("messages", []).extend(dict(r) for r in rows)
        return rows

    def test_ig_photo_without_text_is_stored_and_kept(self):
        atts = social.parse_attachments({"attachments": [photo()]})
        rows = self.inbound("instagram", atts)
        with patch("app.services.ai_reply.generate_reply", new=AsyncMock()) as reply:
            self.go(social.handle_inbound_attachments(self.db, T, "instagram", LEAD, "IGU", rows, atts))
        key = rows[0]["media_url"].split(":", 1)[1]
        self.assertEqual(self.db.storage.files[(media_store.BUCKET, f"media/{T}/{key}")], b"\xff\xd8")
        msg = self.db.tables["messages"][0]
        self.assertEqual((msg["media_mime_type"], msg["media_size_bytes"]), ("image/jpeg", 2))
        reply.assert_not_awaited()

    def test_fb_file_keeps_its_name(self):
        atts = social.parse_attachments({"attachments": [{"type": "file", "payload": {"url": "https://f", "name": "Fees.pdf"}}]})
        rows = self.inbound("facebook", atts)
        self.assertEqual(rows[0]["media_filename"], "Fees.pdf")
        self.go(social.handle_inbound_attachments(self.db, T, "facebook", LEAD, "FBU", rows, atts))
        self.assertEqual(self.db.tables["messages"][0]["media_mime_type"], "application/pdf")

    def test_ig_voice_note_is_transcribed_and_answered(self):
        atts = social.parse_attachments({"attachments": [{"type": "audio", "payload": {"url": "https://a"}}]})
        rows = self.inbound("instagram", atts)
        with patch("app.services.gemini_client.gemini_speech_to_text", new=AsyncMock(return_value="Is it in stock?")), \
             patch("app.services.entitlements.meter") as meter, \
             patch("app.services.context_builder.build_scorer_context", return_value="ctx"), \
             patch("app.services.ai_reply.generate_reply", new=AsyncMock()) as reply:
            self.go(social.handle_inbound_attachments(self.db, T, "instagram", LEAD, "IGU", rows, atts))
        self.assertEqual(self.db.tables["messages"][0]["content"], "Is it in stock?")
        meter.assert_called_once_with(self.db, T, "ai_speech_to_text")
        reply.assert_awaited_once_with(lead_id=LEAD, message="Is it in stock?", channel="instagram",
                                       context_block="ctx", meta_message_id="MID", ig_user_id="IGU")

    def run_files(self, channel, atts, text=""):
        rows = self.inbound(channel, atts)
        user = {"instagram": "IGU", "facebook": "FBU"}[channel]
        with patch("app.services.context_builder.build_scorer_context", return_value="ctx"), \
             patch("app.services.ai_reply.generate_reply", new=AsyncMock()) as reply:
            self.go(social.handle_inbound_attachments(self.db, T, channel, LEAD, user, rows, atts, text=text))
        return rows, reply

    def test_ig_photo_question_answered(self):
        self.handle.return_value = "[Photo: A blue kurti]"
        rows, reply = self.run_files("instagram", social.parse_attachments({"attachments": [photo()]}),
                                     text="do you have it in red?")
        reply.assert_awaited_once_with(lead_id=LEAD, message="do you have it in red?\n[Photo: A blue kurti]",
                                       channel="instagram", context_block="ctx", meta_message_id="MID",
                                       ig_user_id="IGU")
        kw = self.handle.await_args.kwargs
        self.assertEqual((kw["channel"], kw["message_id"], kw["media_type"], kw["mime"], kw["data"], kw["caption"]),
                         ("instagram", "MID", "image", "image/jpeg", b"\xff\xd8", "do you have it in red?"))

    def test_fb_long_pdf_handed_over(self):
        atts = social.parse_attachments({"attachments": [{"type": "file", "payload": {"url": "https://f", "name": "a.pdf"}}]})
        _, reply = self.run_files("facebook", atts)
        reply.assert_not_awaited()
        kw = self.handle.await_args.kwargs
        self.assertEqual((kw["channel"], kw["media_type"], kw["mime"]), ("facebook", "document", "application/pdf"))

    def test_fixed_lines_go_out_on_the_same_channel(self):
        with patch("app.services.ai_reply.send_facebook", new=AsyncMock(return_value="mid.1")) as send:
            self.run_files("facebook", social.parse_attachments({"attachments": [photo()]}))
            asyncio.run(self.handle.await_args.kwargs["send_text"]("hello"))
        send.assert_awaited_once_with("FBU", "hello", tenant_id=T)

    def test_two_photos_in_one_message_get_one_reply(self):
        self.handle.side_effect = ["[Photo: front]", "[Photo: back]"]
        _, reply = self.run_files("instagram", social.parse_attachments({"attachments": [photo(), photo()]}))
        self.assertEqual(self.handle.await_count, 2)
        reply.assert_awaited_once()
        self.assertEqual(reply.await_args.kwargs["message"], "[Photo: front]\n[Photo: back]")
        self.assertEqual(self.handle.await_args_list[1].kwargs["message_id"], "MID#1")

    def test_sticker_with_text_still_answers_the_text(self):
        _, reply = self.run_files("instagram", social.parse_attachments({"attachments": [photo(sticker_id=1)]}),
                                  text="thanks!")
        self.assertEqual(reply.await_args.kwargs["message"], "thanks!")

    def test_expired_cdn_url_still_leaves_the_message(self):
        atts = social.parse_attachments({"attachments": [photo(url="https://cdn.example/expired.jpg")]})
        rows = self.inbound("instagram", atts)
        self.go(social.handle_inbound_attachments(self.db, T, "instagram", LEAD, "IGU", rows, atts))
        self.assertEqual(len(self.db.tables["messages"]), 1)
        self.assertIsNone(self.db.tables["messages"][0].get("media_size_bytes"))

    def test_ig_app_echo_is_saved_as_outbound(self):
        with patch("app.services.ai_reply.generate_reply", new=AsyncMock()) as reply:
            self.go(social.record_echo(self.db, T, "instagram", "IGU",
                                        {"mid": "E1", "is_echo": True, "text": "Sent from the app"}))
        rows = self.db.tables["messages"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["direction"], rows[0]["content"], rows[0]["meta_message_id"], rows[0]["is_ai_generated"]),
                         ("outbound", "Sent from the app", "E1", False))
        reply.assert_not_awaited()

    def test_fb_app_echo_photo_is_kept(self):
        self.go(social.record_echo(self.db, T, "facebook", "FBU",
                                    {"mid": "FE1", "is_echo": True, "attachments": [photo()]}))
        row = self.db.tables["messages"][0]
        self.assertEqual((row["fb_message_id"], row["media_type"], row["direction"]), ("FE1", "image", "outbound"))
        self.assertEqual(self.downloads, ["https://cdn.example/a.jpg"])

    def test_echo_of_anril_send_is_not_duplicated_even_if_row_lands_late(self):
        async def anril_saves_during_wait(_seconds):
            self.db.add("messages", id="m-anril", tenant_id=T, lead_id=LEAD, direction="outbound",
                        meta_message_id="E2", content="AI reply")

        with patch.object(social.asyncio, "sleep", anril_saves_during_wait), \
             patch.object(media_store, "keep_from_url", self.fake_keep):
            asyncio.run(social.record_echo(self.db, T, "instagram", "IGU", {"mid": "E2", "text": "AI reply"}))
        self.assertEqual([r["id"] for r in self.db.tables["messages"]], ["m-anril"])

    def test_echo_for_unknown_recipient_is_dropped(self):
        self.go(social.record_echo(self.db, T, "instagram", "SOMEONE", {"mid": "E3", "text": "hi"}))
        self.assertEqual(self.db.tables.get("messages", []), [])

    def test_echo_for_other_business_lead_is_dropped(self):
        self.go(social.record_echo(self.db, "t2", "instagram", "IGU", {"mid": "E4", "text": "hi"}))
        self.assertEqual(self.db.tables.get("messages", []), [])


if __name__ == "__main__":
    unittest.main()
