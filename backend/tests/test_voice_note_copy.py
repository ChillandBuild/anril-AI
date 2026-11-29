"""Voice notes are kept: WhatsApp keeps a customer's media about a week, so the copy saved on arrival is what plays."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_and_role
from app.routes import media as media_routes
from app.routes import webhook
from app.services import voice_note_store as store
from tests.fake_supabase import FakeStorage, FakeSupabase

T = "t1"
LEAD = "11111111-1111-4111-8111-111111111111"
MSG = "22222222-2222-4222-8222-222222222222"
URL = f"/api/v1/leads/{LEAD}/messages/{MSG}/audio"


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.storage = FakeStorage()

    def test_save_then_load_by_business_and_media_id(self):
        self.assertTrue(store.save(self.db, T, "M123", b"OggS", "audio/ogg"))
        self.assertIn((store.BUCKET, f"voice/{T}/M123"), self.db.storage.files)
        self.assertEqual(store.load(self.db, T, "M123"), b"OggS")

    def test_another_business_cannot_load_it(self):
        store.save(self.db, T, "M123", b"OggS", "audio/ogg")
        self.assertIsNone(store.load(self.db, "t2", "M123"))

    def test_odd_ids_are_refused(self):
        for bad in ["../x", "a/b", "", "M 1"]:
            self.assertFalse(store.save(self.db, T, bad, b"x", "audio/ogg"))
            self.assertIsNone(store.load(self.db, T, bad))

    def test_a_failed_upload_never_raises(self):
        self.db.storage = None
        self.assertFalse(store.save(self.db, T, "M123", b"OggS", "audio/ogg"))
        self.assertIsNone(store.load(self.db, T, "M123"))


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


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeSupabase()
        self.db.storage = FakeStorage()
        self.db.add("leads", id=LEAD, tenant_id=T, assigned_to="c1", deleted_at=None)
        self.db.add("messages", id=MSG, lead_id=LEAD, tenant_id=T, media_type="audio", media_url="meta:M123",
                    media_mime_type="audio/ogg")
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
        app.dependency_overrides[get_tenant_and_role] = lambda: {
            "tenant_id": T, "role": "owner", "user_id": "u1", "caller_id": None, "permissions": []}
        p = patch.object(media_routes, "get_supabase", return_value=self.db)
        p.start()
        self.addCleanup(p.stop)
        self.download = AsyncMock(side_effect=HTTPException(status_code=400, detail="gone"))
        d = patch.object(media_routes, "download_media_from_meta", self.download)
        d.start()
        self.addCleanup(d.stop)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_plays_the_saved_copy_without_asking_whatsapp(self):
        store.save(self.db, T, "M123", b"OggS-kept", "audio/ogg")
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, b"OggS-kept")
        self.assertTrue(res.headers["content-type"].startswith("audio/ogg"))
        self.download.assert_not_awaited()

    def test_no_copy_falls_back_to_whatsapp(self):
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 410)
        self.download.assert_awaited_once_with("M123", tenant_id=T)
