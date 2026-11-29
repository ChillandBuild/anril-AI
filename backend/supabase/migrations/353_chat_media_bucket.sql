-- Chats: keep customers' WhatsApp voice notes. WhatsApp keeps received media only about a week
-- (seen live 2026-11-29: 6-day-old files load, 9-day-old ones are gone), so the copy downloaded on
-- arrival for transcription is saved here at voice/<tenant_id>/<meta media id>.
-- Private bucket, written and read by the server only (service key); no member policies on purpose.
-- 16 MB is WhatsApp's audio limit. Undo: undo/353_chat_media_bucket_undo.sql
INSERT INTO storage.buckets (id, name, public) VALUES ('chat-media', 'chat-media', false) ON CONFLICT (id) DO NOTHING;
UPDATE storage.buckets SET file_size_limit = 16777216,
  allowed_mime_types = ARRAY['audio/ogg', 'audio/mpeg', 'audio/amr', 'audio/mp4', 'audio/aac', 'audio/opus']
 WHERE id = 'chat-media';
