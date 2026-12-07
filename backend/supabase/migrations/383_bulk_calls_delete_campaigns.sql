-- 383: Bulk Calls "Delete" for campaigns.
--
-- A deleted campaign keeps its row and its call rows: the monthly answered-calls count and the rupees are added
-- up from the calls. deleted_at takes it off every screen.
-- A deleted campaign is always 'stopped', and the check makes the database refuse anything that would set one
-- calling again: nobody could see it or press Stop.
-- Safe to apply before the code that uses it: nothing is deleted until that code runs.

SET LOCAL lock_timeout = '5s';

ALTER TABLE voice_campaigns ADD COLUMN IF NOT EXISTS deleted_at timestamptz;

ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_deleted_is_stopped;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_deleted_is_stopped
  CHECK (deleted_at IS NULL OR status = 'stopped');
