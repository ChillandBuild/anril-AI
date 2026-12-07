-- Chats keep every file a customer sends (and the business sends from the WhatsApp / Instagram /
-- Facebook apps), not just voice notes: WhatsApp deletes received media after about a week and
-- Instagram / Facebook attachment links expire, so services/media_store.py saves a copy on arrival
-- (voice/<tenant>/<key> for audio as since 353, media/<tenant>/<key> for the rest).
-- 50 MB per file; bigger files stay a WhatsApp reference only.
-- Also: messages.media_note (what the AI read in a photo / short PDF), messages.media_size_bytes
-- (the document card's "PDF · 340 KB"), the usage counter 'ai_read_media' (track only), and
-- whatsapp_sent_cards (the buttons / banner picture of what Anril sent, shown in the chat).
-- Undo: undo/368_chat_media_all_types_undo.sql
SET LOCAL lock_timeout = '5s';

UPDATE storage.buckets SET file_size_limit = 52428800,
  allowed_mime_types = ARRAY[
    'audio/ogg', 'audio/mpeg', 'audio/amr', 'audio/mp4', 'audio/aac', 'audio/opus',
    'audio/mp3', 'audio/wav', 'audio/webm', 'audio/x-m4a',
    'image/jpeg', 'image/png', 'image/webp', 'image/gif',
    'video/mp4', 'video/3gpp', 'video/quicktime',
    'application/pdf', 'application/msword',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.ms-excel',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'application/vnd.ms-powerpoint',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    'text/plain', 'text/csv', 'application/zip', 'application/octet-stream'
  ]
 WHERE id = 'chat-media';

ALTER TABLE messages ADD COLUMN IF NOT EXISTS media_note text,
                     ADD COLUMN IF NOT EXISTS media_size_bytes bigint;

-- Same list as 342_agent_reply_usage.sql plus 'ai_read_media'.
ALTER TABLE tenant_usage_counters DROP CONSTRAINT IF EXISTS tenant_usage_counters_metric_check;
ALTER TABLE tenant_usage_counters ADD CONSTRAINT tenant_usage_counters_metric_check
  CHECK (metric IN (
    'message_sent', 'ai_reply', 'call_minute', 'team_seat_active', 'storage_gb',
    'ai_call_summary', 'ai_call_scoring', 'phone_number',
    'ai_speech_to_text', 'ai_text_to_speech',
    'private_send_message', 'agent_reply', 'ai_read_media'
  ));

-- Written by services/meta_cloud.py after a button / list / link message is sent; read with the chat.
-- Server only (service key): RLS on, no member policies on purpose.
CREATE TABLE IF NOT EXISTS whatsapp_sent_cards (
  meta_message_id text PRIMARY KEY,
  tenant_id uuid NOT NULL,
  card jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS whatsapp_sent_cards_tenant_idx ON whatsapp_sent_cards (tenant_id, created_at);
ALTER TABLE whatsapp_sent_cards ENABLE ROW LEVEL SECURITY;
