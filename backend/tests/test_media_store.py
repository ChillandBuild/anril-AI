"""Chat files are kept: WhatsApp keeps a customer's media about a week and Instagram / Facebook links
expire, so the copy saved on arrival is what the chat shows (services/media_store.py)."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routes import webhook
from app.services import media_store as store
from tests.fake_supabase import FakeStorage, FakeSupabase

T = "t1"


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.storage = FakeStorage()

    def test_audio_keeps_the_voice_path(self):
        self.assertTrue(store.save(self.db, T, "M123", b"OggS", "audio/ogg", "audio"))
        self.assertIn((store.BUCKET, f"voice/{T}/M123"), self.db.storage.files)
        self.assertEqual(store.load(self.db, T, "M123", "audio"), b"OggS")

    def test_other_media_go_under_media(self):
        self.assertTrue(store.save(self.db, T, "K1", b"\xff\xd8", "image/jpeg", "image"))
        self.assertIn((store.BUCKET, f"media/{T}/K1"), self.db.storage.files)
        self.assertEqual(store.load(self.db, T, "K1", "image"), b"\xff\xd8")
        self.assertIsNone(store.load(self.db, T, "K1", "audio"))

    def test_another_business_cannot_load_it(self):
        store.save(self.db, T, "M123", b"OggS", "audio/ogg", "audio")
        self.assertIsNone(store.load(self.db, "t2", "M123", "audio"))

    def test_odd_ids_are_refused(self):
        for bad in ["../x", "a/b", "", "M 1"]:
            self.assertFalse(store.save(self.db, T, bad, b"x", "audio/ogg", "audio"))
            self.assertIsNone(store.load(self.db, T, bad, "audio"))

    def test_too_big_is_not_saved(self):
        self.assertFalse(store.save(self.db, T, "BIG", b"x" * (store.MAX_BYTES + 1), "video/mp4", "video"))
        self.assertEqual(self.db.storage.files, {})

    def test_a_failed_upload_never_raises(self):
        self.db.storage = None
        self.assertFalse(store.save(self.db, T, "M123", b"OggS", "audio/ogg", "audio"))
        self.assertIsNone(store.load(self.db, T, "M123", "audio"))

    def test_store_key_is_stable_and_safe(self):
        mid = "aWdfZAG1faXRlbToxOklHTWVzc2FnZAUlE+/=="
        key = store.store_key(mid)
        self.assertEqual(key, store.store_key(mid, 0))
        self.assertNotEqual(key, store.store_key(mid, 1))
        self.assertRegex(key, r"^[0-9a-f]{40}$")


class KeepFromUrlTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.storage = FakeStorage()
        self.requests = []

    def run_keep(self, url, body=b"JPEGDATA", mime="image/jpeg", status=200):
        def answer(request):
            self.requests.append(request)
            return httpx.Response(status, content=body, headers={"content-type": mime})

        client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer))  # noqa: E731
        with patch.object(store, "_client", client):
            return asyncio.run(store.keep_from_url(self.db, T, url, "K9", "image"))

    def test_keeps_the_file(self):
        self.assertEqual(self.run_keep("https://cdn.example/x.jpg"), (b"JPEGDATA", "image/jpeg"))
        self.assertEqual(self.db.storage.files[(store.BUCKET, f"media/{T}/K9")], b"JPEGDATA")

    def test_keep_from_url_refuses_http(self):
        self.assertIsNone(self.run_keep("http://cdn.example/x.jpg"))
        self.assertEqual(self.requests, [])

    def test_keep_from_url_aborts_past_cap(self):
        with patch.object(store, "MAX_BYTES", 4):
            self.assertIsNone(self.run_keep("https://cdn.example/x.jpg", body=b"123456789"))
        self.assertEqual(self.db.storage.files, {})

    def test_redirect_off_https_is_not_kept(self):
        def answer(request):
            if request.url.scheme == "https":
                return httpx.Response(302, headers={"location": "http://10.0.0.5/x.jpg"})
            return httpx.Response(200, content=b"INTERNAL", headers={"content-type": "image/jpeg"})

        client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=True)  # noqa: E731
        with patch.object(store, "_client", client):
            self.assertIsNone(asyncio.run(store.keep_from_url(self.db, T, "https://cdn.example/x", "K9", "image")))
        self.assertEqual(self.db.storage.files, {})

    def test_expired_link_gives_none(self):
        self.assertIsNone(self.run_keep("https://cdn.example/x.jpg", status=403))


class MetaSizeGateTests(unittest.TestCase):
    def test_a_file_over_the_cap_is_never_downloaded(self):
        from app.services import meta_cloud
        seen = []

        def answer(request):
            seen.append(str(request.url))
            return httpx.Response(200, json={"url": "https://lookaside.example/f", "mime_type": "video/mp4",
                                             "file_size": store.MAX_BYTES + 1})

        real_client = httpx.AsyncClient
        with patch.object(meta_cloud, "_creds", return_value=("pid", "tok")),              patch.object(meta_cloud.httpx, "AsyncClient",
                          lambda **kw: real_client(transport=httpx.MockTransport(answer))):
            db = FakeSupabase()
            db.storage = FakeStorage()
            self.assertIsNone(asyncio.run(store.keep_from_meta(db, T, "BIGVIDEO", "video")))
        self.assertEqual(len(seen), 1)  # only the info call, never the file
        self.assertEqual(db.storage.files, {})


class ArrivalTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.storage = FakeStorage()

    def run_transcribe(self):
        with patch("app.services.meta_cloud.download_media_from_meta", new=AsyncMock(return_value=(b"OggS-voice", "audio/ogg", "u"))), \
             patch("app.services.gemini_client.gemini_speech_to_text", new=AsyncMock(return_value="hello")), \
             patch("app.db.supabase.get_supabase", return_value=self.db):
            return asyncio.run(webhook._transcribe_whatsapp_audio("M777", T))

    def test_the_downloaded_voice_note_is_saved_once(self):
        self.assertEqual(self.run_transcribe(), ("hello", "audio/ogg"))
        self.assertEqual(self.db.storage.files[(store.BUCKET, f"voice/{T}/M777")], b"OggS-voice")

    def test_a_failed_save_still_transcribes(self):
        self.db.storage = None
        self.assertEqual(self.run_transcribe(), ("hello", "audio/ogg"))


if __name__ == "__main__":
    unittest.main()
