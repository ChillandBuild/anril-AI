-- Undo 359: allow 'broadcast' steps again. The deleted rows don't come back; their copies live in
-- campaign_followups / campaign_followup_sends (358).
ALTER TABLE public.reengagement_steps DROP CONSTRAINT IF EXISTS reengagement_steps_type_check;
ALTER TABLE public.reengagement_steps ADD CONSTRAINT reengagement_steps_type_check
  CHECK (type IN ('broadcast', 'campaign_reply'));
