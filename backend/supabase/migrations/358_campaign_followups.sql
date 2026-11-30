-- 358_campaign_followups.sql
-- Campaign Follow-up becomes separate, named follow-ups: each follows one broadcast, picks a clock (the
-- broadcast, or the lead's last reply) and runs a ladder of 1-5 steps
-- (docs/superpowers/specs/2026-12-01-campaign-followups-design.md). Additive and idempotent: the old
-- 'broadcast' reengagement_steps rows and their logs are copied here and left in place; 359 removes them
-- once the new backend is live (the old backend still runs them until then, the new one never reads them).

CREATE TABLE IF NOT EXISTS public.campaign_followups (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
  enabled boolean NOT NULL DEFAULT true,
  -- Set on create, on switching back on, and when the broadcast or clock changes. A lead's round only
  -- counts when its step 1 fell due no earlier than 2 days before this, so nobody old is blasted.
  enabled_at timestamptz NOT NULL DEFAULT now(),
  broadcast_id uuid NOT NULL REFERENCES public.scheduled_broadcasts(id) ON DELETE CASCADE,
  clock text NOT NULL CHECK (clock IN ('broadcast', 'last_reply')),
  -- Only used with clock 'last_reply': one round then back to Lead Reply follow-ups, or start over each time.
  after_done text NOT NULL DEFAULT 'hand_back' CHECK (after_done IN ('hand_back', 'restart')),
  target_segments jsonb NOT NULL DEFAULT '["A","B","C"]'::jsonb,
  target_sources jsonb NOT NULL DEFAULT '[]'::jsonb,   -- [] = every source
  target_group_id uuid REFERENCES public.customer_groups(id) ON DELETE SET NULL,
  stop_on_booked boolean NOT NULL DEFAULT true,
  stop_on_lost boolean NOT NULL DEFAULT true,
  -- Same shape as lead_reply_followups.steps, validated by the API (1-5 steps).
  steps jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS campaign_followups_tenant_idx
  ON public.campaign_followups (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.campaign_followup_sends (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  followup_id uuid NOT NULL REFERENCES public.campaign_followups(id) ON DELETE CASCADE,
  lead_id uuid NOT NULL REFERENCES public.leads(id) ON DELETE CASCADE,
  step_index integer NOT NULL CHECK (step_index BETWEEN 0 AND 4),
  -- When this round's clock started: the broadcast reaching the lead, or her later reply.
  cycle_at timestamptz NOT NULL,
  status text NOT NULL CHECK (status IN ('sent', 'sent_fallback', 'failed', 'skipped_window')),
  reason text,
  what text,                                   -- "AI message", "Your text" or the template name
  day_step boolean NOT NULL DEFAULT false,     -- 24 hours or more after the clock start
  meta_message_id text,                        -- WhatsApp's id, so History can show Delivered / Read / Meta's reason
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (followup_id, lead_id, cycle_at, step_index)
);
CREATE INDEX IF NOT EXISTS campaign_followup_sends_history_idx
  ON public.campaign_followup_sends (followup_id, created_at DESC);
CREATE INDEX IF NOT EXISTS campaign_followup_sends_lead_day_idx
  ON public.campaign_followup_sends (tenant_id, lead_id, created_at DESC);

ALTER TABLE public.campaign_followups ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.campaign_followup_sends ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE public.campaign_followups IS
  'Campaign Follow-up: a named ladder of steps after one broadcast. Service key only.';
COMMENT ON TABLE public.campaign_followup_sends IS
  'One row per Campaign Follow-up step handled for a lead in one round (History). Service key only.';

-- Copy each old 'broadcast' step into a one-step follow-up on the "broadcast" clock (live on 2026-12-01:
-- two, kelirsm). Old source keys: organic -> whatsapp, csv -> upload. enabled_at = now(), so the switch-on
-- rule keeps their long-past rounds from sending again. Re-running copies nothing twice
-- (same tenant + broadcast + created_at).
INSERT INTO public.campaign_followups
  (tenant_id, name, enabled, enabled_at, broadcast_id, clock, after_done, target_segments, target_sources,
   target_group_id, stop_on_booked, stop_on_lost, steps, created_at, updated_at)
SELECT
  s.tenant_id,
  left(COALESCE(NULLIF(btrim(s.template_name), ''), 'Campaign follow-up') || ' · '
       || to_char(b.fire_at AT TIME ZONE 'Asia/Kolkata', 'FMDD Mon'), 80),
  true,
  now(),
  s.broadcast_id,
  'broadcast',
  'hand_back',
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
JOIN public.scheduled_broadcasts b ON b.id = s.broadcast_id
WHERE s.type = 'broadcast'
  AND NOT EXISTS (
    SELECT 1 FROM public.campaign_followups f
    WHERE f.tenant_id = s.tenant_id AND f.broadcast_id = s.broadcast_id
      AND f.created_at = COALESCE(s.created_at, now())
  );

-- Their logs become History rows. cycle_at = when the broadcast reached the lead. The WhatsApp id is
-- found from the chat row written in the same 2 minutes, so History shows Delivered / Read. A row logged
-- "failed" although its message did go out (e.g. "Server disconnected" after the send) is recorded as sent.
INSERT INTO public.campaign_followup_sends
  (tenant_id, followup_id, lead_id, step_index, cycle_at, status, reason, what, day_step, meta_message_id,
   created_at)
SELECT
  l.tenant_id,
  f.id,
  l.lead_id,
  0,
  r.first_at,
  CASE WHEN l.status = 'failed' AND m.meta_message_id IS NOT NULL THEN 'sent' ELSE l.status END,
  CASE WHEN l.status = 'failed' AND m.meta_message_id IS NOT NULL THEN NULL ELSE l.reason END,
  COALESCE(s.template_name, 'Your text'),
  s.delay_hours >= 24,
  m.meta_message_id,
  l.sent_at
FROM public.reengagement_logs l
JOIN public.reengagement_steps s ON s.id = l.step_id AND s.type = 'broadcast'
JOIN public.campaign_followups f
  ON f.tenant_id = s.tenant_id AND f.broadcast_id = s.broadcast_id AND f.created_at = COALESCE(s.created_at, f.created_at)
JOIN LATERAL (
  SELECT min(br.created_at) AS first_at FROM public.broadcast_recipients br
  WHERE br.broadcast_id = s.broadcast_id AND br.lead_id = l.lead_id
) r ON r.first_at IS NOT NULL
LEFT JOIN LATERAL (
  SELECT NULLIF(mm.meta_message_id, '') AS meta_message_id FROM public.messages mm
  WHERE mm.lead_id = l.lead_id AND mm.reply_source = 'reengagement' AND mm.direction = 'outbound'
    AND mm.created_at BETWEEN l.sent_at - interval '2 minutes' AND l.sent_at + interval '2 minutes'
  ORDER BY abs(extract(epoch FROM mm.created_at - l.sent_at))
  LIMIT 1
) m ON true
WHERE l.status IN ('sent', 'sent_fallback', 'failed', 'skipped_window')
ON CONFLICT (followup_id, lead_id, cycle_at, step_index) DO NOTHING;
