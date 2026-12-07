"""Chats: view or download any file in a chat (photo, video, document, voice note) — routes/media.py."""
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
from app.services import media_store as store
from tests.fake_supabase import FakeStorage, FakeSupabase

T = "t1"
LEAD = "11111111-1111-4111-8111-111111111111"
VOICE = "22222222-2222-4222-8222-222222222222"
TEXT = "33333333-3333-4333-8333-333333333333"
PHOTO = "44444444-4444-4444-8444-444444444444"
DOC = "55555555-5555-4555-8555-555555555555"
IG = "66666666-6666-4666-8666-666666666666"
PUBLIC = "77777777-7777-4777-8777-777777777777"


def url(msg, download=False):
    return f"/api/v1/leads/{LEAD}/messages/{msg}/media" + ("?download=1" if download else "")


class MessageMediaTests(unittest.TestCase):
    def setUp(self):
        self.db = db = FakeSupabase()
        db.storage = FakeStorage()
        db.add("leads", id=LEAD, tenant_id=T, assigned_to="c1", deleted_at=None)
        db.add("messages", id=VOICE, lead_id=LEAD, tenant_id=T, media_type="audio", media_url="meta:M123",
               media_mime_type="audio/ogg", media_filename=None)
        db.add("messages", id=TEXT, lead_id=LEAD, tenant_id=T, media_type=None, media_url=None)
        db.add("messages", id=PHOTO, lead_id=LEAD, tenant_id=T, media_type="image", media_url="meta:P1",
               media_mime_type="image/jpeg", media_filename=None)
        db.add("messages", id=DOC, lead_id=LEAD, tenant_id=T, media_type="document", media_url="meta:D1",
               media_mime_type="application/pdf", media_filename="Fee receipt.pdf")
        db.add("messages", id=IG, lead_id=LEAD, tenant_id=T, media_type="image", media_url="store:abc123",
               media_mime_type="image/png", media_filename=None)
        db.add("messages", id=PUBLIC, lead_id=LEAD, tenant_id=T, media_type="image",
               media_url="https://cdn.example/p.jpg", media_mime_type="image/jpeg")
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1"}
        self.as_role("owner")
        p = patch.object(media_routes, "get_supabase", return_value=db)
        p.start()
        self.addCleanup(p.stop)
        self.download = AsyncMock(return_value=(b"OggS-bytes", "audio/ogg", "https://x"))
        d = patch.object(media_routes, "download_media_from_meta", self.download)
        d.start()
        self.addCleanup(d.stop)

    def tearDown(self):
        app.dependency_overrides.clear()

    def as_role(self, role, permissions=(), caller_id=None, tenant=T):
        app.dependency_overrides[get_tenant_and_role] = lambda: {
            "tenant_id": tenant, "role": role, "user_id": "u1", "caller_id": caller_id, "permissions": list(permissions)}

    def set_doc(self, mime, name):
        self.db.tables["messages"] = [r for r in self.db.tables["messages"] if r["id"] != DOC]
        self.db.add("messages", id=DOC, lead_id=LEAD, tenant_id=T, media_type="document", media_url="meta:D1",
                    media_mime_type=mime, media_filename=name)
        store.save(self.db, T, "D1", b"<html>x</html>", mime, "document")

    def test_plays_kept_voice_note_without_asking_whatsapp(self):
        store.save(self.db, T, "M123", b"OggS-kept", "audio/ogg", "audio")
        res = self.client.get(url(VOICE))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, b"OggS-kept")
        self.assertTrue(res.headers["content-type"].startswith("audio/ogg"))
        self.assertTrue(res.headers["content-disposition"].startswith("inline"))
        self.download.assert_not_awaited()

    def test_no_copy_falls_back_to_whatsapp(self):
        res = self.client.get(url(VOICE))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, b"OggS-bytes")
        self.download.assert_awaited_once_with("M123", tenant_id=T)

    def test_serves_kept_image_inline(self):
        store.save(self.db, T, "P1", b"\xff\xd8jpeg", "image/jpeg", "image")
        res = self.client.get(url(PHOTO))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, b"\xff\xd8jpeg")
        self.assertTrue(res.headers["content-disposition"].startswith("inline"))

    def test_download_sets_attachment_with_real_name(self):
        store.save(self.db, T, "D1", b"%PDF-1.4", "application/pdf", "document")
        res = self.client.get(url(DOC, download=True))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["content-disposition"], 'attachment; filename="Fee receipt.pdf"')

    def test_download_filename_is_sanitised(self):
        self.set_doc("application/pdf", '../"a\r\nb.pdf')
        header = self.client.get(url(DOC, download=True)).headers["content-disposition"]
        quoted = header.split('filename="', 1)[1].split('"', 1)[0]
        for bad in ('"', "\r", "\n", "/", "\\"):
            self.assertNotIn(bad, quoted)
        self.assertNotIn("\r", header)
        self.assertNotIn("\n", header)
        self.assertTrue(quoted.endswith(".pdf"))

    def test_non_media_types_are_always_attachments(self):
        for mime in ("text/html", "image/svg+xml", "application/pdf"):
            self.set_doc(mime, "x")
            res = self.client.get(url(DOC))
            self.assertEqual(res.status_code, 200, mime)
            self.assertTrue(res.headers["content-disposition"].startswith("attachment"), mime)

    def test_nosniff_on_every_response(self):
        store.save(self.db, T, "P1", b"\xff\xd8", "image/jpeg", "image")
        for target in (url(PHOTO), url(PHOTO, download=True), url(VOICE)):
            self.assertEqual(self.client.get(target).headers["x-content-type-options"], "nosniff")

    def test_instagram_copy_is_served(self):
        store.save(self.db, T, "abc123", b"PNG", "image/png", "image")
        res = self.client.get(url(IG))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, b"PNG")
        self.download.assert_not_awaited()

    def test_store_url_without_copy_is_410(self):
        self.assertEqual(self.client.get(url(IG)).status_code, 410)
        self.download.assert_not_awaited()

    def test_meta_gone_is_410(self):
        self.download.side_effect = HTTPException(status_code=404, detail="gone")
        res = self.client.get(url(PHOTO))
        self.assertEqual(res.status_code, 410)
        self.assertIn("about a week", res.json()["detail"])

    def test_a_file_fetched_from_whatsapp_is_kept_for_next_time(self):
        self.download.return_value = (b"\xff\xd8from-meta", "image/jpeg", "u")
        self.assertEqual(self.client.get(url(PHOTO)).content, b"\xff\xd8from-meta")
        self.assertEqual(store.load(self.db, T, "P1", "image"), b"\xff\xd8from-meta")

    def test_whatsapp_sending_slowly_answers_instead_of_hanging(self):
        # Seen live 4 Dec: lookaside sent a 6.6 MB PDF at ~2 KB/s, and httpx's per-read timeout
        # never fired, so the chat's Open spinner ran forever.
        async def trickle(*a, **kw):
            await asyncio.sleep(5)
            return b"late", "application/pdf", "u"

        self.download.side_effect = trickle
        with patch.object(media_routes, "_META_WAIT_SECONDS", 0.05):
            res = self.client.get(url(DOC))
        self.assertEqual(res.status_code, 504)
        self.assertIn("Try again in a minute", res.json()["detail"])

    def test_text_and_public_url_rows_are_404(self):
        self.assertEqual(self.client.get(url(TEXT)).status_code, 404)
        self.assertEqual(self.client.get(url(PUBLIC)).status_code, 404)

    def test_other_business_and_other_telecaller_get_404(self):
        self.as_role("owner", tenant="t2")
        self.assertEqual(self.client.get(url(VOICE)).status_code, 404)
        self.as_role("caller", permissions=["conversations.view"], caller_id="c9")
        self.assertEqual(self.client.get(url(VOICE)).status_code, 404)
        self.as_role("caller", permissions=["conversations.view"], caller_id="c1")
        self.assertEqual(self.client.get(url(VOICE)).status_code, 200)

    def test_a_file_sent_from_anril_is_kept(self):
        self.db.add("leads", id="88888888-8888-4888-8888-888888888888", tenant_id=T, phone="+91999",
                    source="whatsapp", last_inbound_phone_number_id=None, deleted_at=None)
        with patch.object(media_routes, "reply_number_for", return_value="pid"),              patch.object(media_routes, "upload_media_to_meta", new=AsyncMock(return_value="UP1")),              patch.object(media_routes, "send_media_message", new=AsyncMock(return_value={"messages": [{"id": "wamid.s"}]})),              patch.object(media_routes, "sender_fields", return_value={}):
            res = self.client.post("/api/v1/leads/88888888-8888-4888-8888-888888888888/send-media",
                                   files={"file": ("Quote.pdf", b"%PDF-1.4 quote", "application/pdf")})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(store.load(self.db, T, "UP1", "document"), b"%PDF-1.4 quote")

    def test_needs_conversations_view(self):
        self.as_role("manager", permissions=["leads.view"])
        self.assertEqual(self.client.get(url(VOICE)).status_code, 403)
        self.download.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
