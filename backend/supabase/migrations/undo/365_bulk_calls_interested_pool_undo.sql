-- Undo 365_bulk_calls_interested_pool.sql. Loses: each campaign's shared/auto choice and which call-backs
-- came from a press of 1 (they stay as ordinary pending call-backs). Deploy the older backend first.
SET LOCAL lock_timeout = '5s';

DROP INDEX IF EXISTS follow_up_jobs_interested_idx;
ALTER TABLE follow_up_jobs
  DROP COLUMN IF EXISTS pressed_one_at,
  DROP COLUMN IF EXISTS voice_campaign_id;
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_interested_assign_check;
ALTER TABLE voice_campaigns DROP COLUMN IF EXISTS interested_assign;
