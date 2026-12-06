-- 373_companion_crisis_and_code_note.sql
-- Jothidar reliability, phase 1 (docs/superpowers/specs/2026-12-06-jothidar-reliability-design.md, 1.2 and 1.7).
--
-- companion_end_users.crisis_until: a message with distress words locks predictions for 24 hours
-- (companion/crisis.py). Live, a person in distress got the helpline and then a career prediction one
-- message later; the rule lived only in the prompt.
--   Example: 21:02 distress message -> crisis_until = tomorrow 21:02; 21:05 "velai eppo?" -> hold line, no model call.
--
-- companion_messages.code_note: why code wrote or changed a bot reply ("handoff line: the chart facts in the
-- draft were wrong twice"). Shown to the model under that reply in history, so it can explain it when asked.
--
-- Add-only: two nullable columns, no default, no index, no backfill. Existing rows and RLS are untouched.
-- Apply BEFORE the backend that reads them is deployed: recent_messages selects code_note.

SET LOCAL lock_timeout = '5s';

ALTER TABLE companion_end_users ADD COLUMN IF NOT EXISTS crisis_until timestamptz;
ALTER TABLE companion_messages ADD COLUMN IF NOT EXISTS code_note text
  CHECK (code_note IS NULL OR length(code_note) <= 300);
