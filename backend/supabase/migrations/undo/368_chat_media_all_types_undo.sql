-- Undo 368. Files already saved under media/ stay in the bucket (delete them by hand if wanted:
-- they cannot be fetched again from WhatsApp after about a week).
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS whatsapp_sent_cards;

DELETE FROM tenant_usage_counters WHERE metric = 'ai_read_media';
ALTER TABLE tenant_usage_counters DROP CONSTRAINT IF EXISTS tenant_usage_counters_metric_check;
ALTER TABLE tenant_usage_counters ADD CONSTRAINT tenant_usage_counters_metric_check
  CHECK (metric IN (
    'message_sent', 'ai_reply', 'call_minute', 'team_seat_active', 'storage_gb',
    'ai_call_summary', 'ai_call_scoring', 'phone_number',
    'ai_speech_to_text', 'ai_text_to_speech',
    'private_send_message', 'agent_reply'
  ));

ALTER TABLE messages DROP COLUMN IF EXISTS media_note, DROP COLUMN IF EXISTS media_size_bytes;

UPDATE storage.buckets SET file_size_limit = 16777216,
  allowed_mime_types = ARRAY['audio/ogg', 'audio/mpeg', 'audio/amr', 'audio/mp4', 'audio/aac', 'audio/opus']
 WHERE id = 'chat-media';
