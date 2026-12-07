-- 362_followup_clock_forms_reasons.sql
-- Both follow-up kinds get three clock options, pick specific Instant forms, and History rows for steps that
-- wait or are skipped (docs/superpowers/specs/2026-12-02-followup-clock-forms-reasons-design.md).
-- Safe before the new backend is live: the old backend never reads the new columns, and it only writes the
-- statuses it already knows. The two old campaign follow-ups are switched off (they are finished; under
-- "our last message" a later message to their people would start them again).

-- Lead Reply follow-ups: the live one keeps today's behaviour ("The lead's last reply").
ALTER TABLE public.lead_reply_followups
  ADD COLUMN IF NOT EXISTS clock text NOT NULL DEFAULT 'both',
  ADD COLUMN IF NOT EXISTS target_form_ids jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE public.lead_reply_followups DROP CONSTRAINT IF EXISTS lead_reply_followups_clock_check;
ALTER TABLE public.lead_reply_followups ADD CONSTRAINT lead_reply_followups_clock_check
  CHECK (clock IN ('last_reply', 'our_last', 'both'));
UPDATE public.lead_reply_followups SET clock = 'last_reply' WHERE created_at < '2026-12-03';

-- Campaign follow-ups: 'broadcast' becomes 'our_last' (and those rows are switched off).
ALTER TABLE public.campaign_followups DROP CONSTRAINT IF EXISTS campaign_followups_clock_check;
UPDATE public.campaign_followups SET clock = 'our_last', enabled = false, updated_at = now()
  WHERE clock = 'broadcast';
ALTER TABLE public.campaign_followups ADD CONSTRAINT campaign_followups_clock_check
  CHECK (clock IN ('last_reply', 'our_last', 'both'));
ALTER TABLE public.campaign_followups ALTER COLUMN clock SET DEFAULT 'both';
ALTER TABLE public.campaign_followups
  ADD COLUMN IF NOT EXISTS target_form_ids jsonb NOT NULL DEFAULT '[]'::jsonb;

-- History rows for steps that wait (retried) or are skipped (handled), with a reason code.
ALTER TABLE public.lead_reply_followup_sends DROP CONSTRAINT IF EXISTS lead_reply_followup_sends_status_check;
ALTER TABLE public.lead_reply_followup_sends ADD CONSTRAINT lead_reply_followup_sends_status_check
  CHECK (status IN ('sent', 'sent_fallback', 'failed', 'skipped_window', 'waiting', 'skipped'));
ALTER TABLE public.lead_reply_followup_sends
  ADD COLUMN IF NOT EXISTS reason_code text,
  ADD COLUMN IF NOT EXISTS updated_at timestamptz;

ALTER TABLE public.campaign_followup_sends DROP CONSTRAINT IF EXISTS campaign_followup_sends_status_check;
ALTER TABLE public.campaign_followup_sends ADD CONSTRAINT campaign_followup_sends_status_check
  CHECK (status IN ('sent', 'sent_fallback', 'failed', 'skipped_window', 'waiting', 'skipped'));
ALTER TABLE public.campaign_followup_sends
  ADD COLUMN IF NOT EXISTS reason_code text,
  ADD COLUMN IF NOT EXISTS updated_at timestamptz;
