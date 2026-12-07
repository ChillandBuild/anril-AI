-- Undo 362. Waiting / skipped rows are deleted (they are not sends); the old campaign follow-ups go back to
-- the 'broadcast' clock (still switched off).
DELETE FROM public.lead_reply_followup_sends WHERE status IN ('waiting', 'skipped');
DELETE FROM public.campaign_followup_sends WHERE status IN ('waiting', 'skipped');
ALTER TABLE public.lead_reply_followup_sends DROP CONSTRAINT IF EXISTS lead_reply_followup_sends_status_check;
ALTER TABLE public.lead_reply_followup_sends ADD CONSTRAINT lead_reply_followup_sends_status_check
  CHECK (status IN ('sent', 'sent_fallback', 'failed', 'skipped_window'));
ALTER TABLE public.campaign_followup_sends DROP CONSTRAINT IF EXISTS campaign_followup_sends_status_check;
ALTER TABLE public.campaign_followup_sends ADD CONSTRAINT campaign_followup_sends_status_check
  CHECK (status IN ('sent', 'sent_fallback', 'failed', 'skipped_window'));
ALTER TABLE public.lead_reply_followup_sends DROP COLUMN IF EXISTS reason_code, DROP COLUMN IF EXISTS updated_at;
ALTER TABLE public.campaign_followup_sends DROP COLUMN IF EXISTS reason_code, DROP COLUMN IF EXISTS updated_at;
ALTER TABLE public.campaign_followups DROP CONSTRAINT IF EXISTS campaign_followups_clock_check;
UPDATE public.campaign_followups SET clock = CASE clock WHEN 'our_last' THEN 'broadcast' WHEN 'both' THEN 'last_reply' ELSE clock END;
ALTER TABLE public.campaign_followups ADD CONSTRAINT campaign_followups_clock_check CHECK (clock IN ('broadcast', 'last_reply'));
ALTER TABLE public.campaign_followups ALTER COLUMN clock DROP DEFAULT;
ALTER TABLE public.campaign_followups DROP COLUMN IF EXISTS target_form_ids;
ALTER TABLE public.lead_reply_followups DROP CONSTRAINT IF EXISTS lead_reply_followups_clock_check;
ALTER TABLE public.lead_reply_followups DROP COLUMN IF EXISTS clock, DROP COLUMN IF EXISTS target_form_ids;
