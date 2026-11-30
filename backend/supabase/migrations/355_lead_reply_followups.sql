-- 355_lead_reply_followups.sql
-- Lead Reply Follow-up becomes separate, named follow-ups, each with its own lead sources and a ladder of
-- 1-5 steps (docs/superpowers/specs/2026-11-30-lead-reply-followups-design.md). Additive and idempotent:
-- the old 'inbound' reengagement_steps rows are copied here and left in place; 356 removes them once the
-- new backend is live (the old backend still runs them until then, the new one never reads them).

CREATE TABLE IF NOT EXISTS public.lead_reply_followups (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
  enabled boolean NOT NULL DEFAULT true,
  -- Only conversations that start after this moment are followed up, so switching one on never chases old leads.
  enabled_at timestamptz NOT NULL DEFAULT now(),
  target_segments jsonb NOT NULL DEFAULT '["A","B","C"]'::jsonb,
  target_sources jsonb NOT NULL DEFAULT '[]'::jsonb,   -- [] = every source
  target_group_id uuid REFERENCES public.customer_groups(id) ON DELETE SET NULL,
  stop_on_booked boolean NOT NULL DEFAULT true,
  stop_on_lost boolean NOT NULL DEFAULT true,
  -- [{delay_minutes, message_type: ai|text|template, message_content, template_name, template_variables,
  --   fallback_template_name, fallback_template_variables}], validated by the API (1-5 steps).
  steps jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS lead_reply_followups_tenant_idx
  ON public.lead_reply_followups (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.lead_reply_followup_sends (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  followup_id uuid NOT NULL REFERENCES public.lead_reply_followups(id) ON DELETE CASCADE,
  lead_id uuid NOT NULL REFERENCES public.leads(id) ON DELETE CASCADE,
  step_index integer NOT NULL CHECK (step_index BETWEEN 0 AND 4),
  -- The lead's last message (or, for a form lead who never wrote, when the lead came in) this ladder ran for.
  cycle_at timestamptz NOT NULL,
  status text NOT NULL CHECK (status IN ('sent', 'sent_fallback', 'failed', 'skipped_window')),
  reason text,
  what text,                                   -- "AI message", "Your text" or the template name
  day_step boolean NOT NULL DEFAULT false,     -- 24 hours or more after the lead's last message
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (followup_id, lead_id, cycle_at, step_index)
);
CREATE INDEX IF NOT EXISTS lead_reply_followup_sends_history_idx
  ON public.lead_reply_followup_sends (followup_id, created_at DESC);
CREATE INDEX IF NOT EXISTS lead_reply_followup_sends_lead_day_idx
  ON public.lead_reply_followup_sends (tenant_id, lead_id, created_at DESC);

ALTER TABLE public.lead_reply_followups ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.lead_reply_followup_sends ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE public.lead_reply_followups IS
  'Lead Reply Follow-up: a named ladder of steps for leads who go quiet. Service key only.';
COMMENT ON TABLE public.lead_reply_followup_sends IS
  'One row per Lead Reply Follow-up step handled for a lead in one cycle (History). Service key only.';

-- Copy each old 'inbound' step into a one-step follow-up (live on 2026-11-30: one, kelirsm). Old source
-- keys: organic -> whatsapp, csv -> upload. Re-running copies nothing twice (same tenant + created_at).
INSERT INTO public.lead_reply_followups
  (tenant_id, name, enabled, enabled_at, target_segments, target_sources, target_group_id,
   stop_on_booked, stop_on_lost, steps, created_at, updated_at)
SELECT
  s.tenant_id,
  'Lead Reply Follow-up',
  true,
  s.created_at,
  COALESCE(s.target_segments, '["A","B","C"]'::jsonb),
  COALESCE((
    SELECT jsonb_agg(CASE x WHEN 'organic' THEN 'whatsapp' WHEN 'csv' THEN 'upload' ELSE x END)
    FROM jsonb_array_elements_text(COALESCE(s.target_sources, '[]'::jsonb)) AS x
  ), '[]'::jsonb),
  s.target_group_id,
  s.stop_on_booked,
  s.stop_on_lost,
  jsonb_build_array(jsonb_build_object(
    'delay_minutes', s.delay_hours * 60,
    'message_type', CASE s.message_type WHEN 'freeform' THEN 'text' ELSE 'template' END,
    'message_content', s.message_content,
    'template_name', s.template_name,
    'template_variables', s.template_variables,
    'fallback_template_name', s.fallback_template_name,
    'fallback_template_variables', s.fallback_template_variables
  )),
  COALESCE(s.created_at, now()),
  now()
FROM public.reengagement_steps s
WHERE s.type = 'inbound'
  AND NOT EXISTS (
    SELECT 1 FROM public.lead_reply_followups f
    WHERE f.tenant_id = s.tenant_id AND f.created_at = COALESCE(s.created_at, now())
  );
