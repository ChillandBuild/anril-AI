-- 365_bulk_calls_interested_pool.sql
-- Bulk Calls › Interested (Prem, 3 Dec 2026; plan docs/superpowers/plans/2026-12-03-bulk-calls-interested-pool.md).
-- 1. Each campaign picks what happens to a person who presses 1 and lands on the call-back list:
--      'shared' = they wait on the Interested page, any telecaller taps Take (first tap wins)
--      'auto'   = given straight to a free telecaller; nobody free -> they wait like 'shared'
--                                                                   -> voice_campaigns.interested_assign
-- 2. The call-back row of a pressed-1 person says which campaign and when they pressed 1, so the
--    Interested page can list them apart from ordinary call-backs, and keep counting the wait from the
--    press even after a Take moves scheduled_for          -> follow_up_jobs.voice_campaign_id, pressed_one_at
--
-- Example: AstroTamil's "Diwali offer" has interested_assign 'auto'. Ravi presses 1 at 10:02, so his
-- call-back row gets voice_campaign_id = Diwali offer's id and pressed_one_at = 10:02.
--
-- Add-only. Existing campaigns become 'shared' (the old behaviour: a call-back nobody owns).
-- The backend running before this migration never reads these columns, so it keeps working.
-- Undo: undo/365_bulk_calls_interested_pool_undo.sql

SET LOCAL lock_timeout = '5s';

ALTER TABLE voice_campaigns
  ADD COLUMN IF NOT EXISTS interested_assign text NOT NULL DEFAULT 'shared';
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_interested_assign_check;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_interested_assign_check
  CHECK (interested_assign IN ('shared', 'auto'));

ALTER TABLE follow_up_jobs
  ADD COLUMN IF NOT EXISTS voice_campaign_id uuid REFERENCES voice_campaigns(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS pressed_one_at timestamptz;

CREATE INDEX IF NOT EXISTS follow_up_jobs_interested_idx
  ON follow_up_jobs (tenant_id, status, pressed_one_at)
  WHERE voice_campaign_id IS NOT NULL;
