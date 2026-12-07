-- Undo 383_bulk_calls_delete_campaigns.sql. Deploy the older backend first.
-- Campaigns someone deleted are kept hidden, so they do not come back onto the list.
SET LOCAL lock_timeout = '5s';

UPDATE voice_campaigns SET hidden_at = COALESCE(hidden_at, deleted_at) WHERE deleted_at IS NOT NULL;
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_deleted_is_stopped;
ALTER TABLE voice_campaigns DROP COLUMN IF EXISTS deleted_at;
