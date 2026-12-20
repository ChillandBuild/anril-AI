-- 408_journeys.sql
-- Journeys engine, step 1 (docs/plans/journeys-engine-step-1.md): a journey starts for a customer when
-- something happens (a booking marked Came / Didn't come), then runs 1-5 steps, each after its wait.
-- Additive and idempotent. Service key only: RLS on, no policies (like 355).

CREATE TABLE IF NOT EXISTS public.journeys (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
  trigger text NOT NULL CHECK (trigger IN ('booking_came', 'booking_no_show')),
  trigger_filter jsonb NOT NULL DEFAULT '{}'::jsonb,   -- {"service_ids": [...]}; empty = every service
  -- [{delay_minutes, message_type: text|template, message_content, template_name, template_variables,
  --   fallback_template_name, fallback_template_variables, can_wait, skip_if_sent}], validated by the API.
  steps jsonb NOT NULL DEFAULT '[]'::jsonb,
  stop_on_reply boolean NOT NULL DEFAULT false,
  stop_on_booked boolean NOT NULL DEFAULT true,
  enabled boolean NOT NULL DEFAULT false,
  version integer NOT NULL DEFAULT 1,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name)
);
CREATE INDEX IF NOT EXISTS journeys_trigger_idx ON public.journeys (tenant_id, trigger) WHERE enabled;

CREATE TABLE IF NOT EXISTS public.journey_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  journey_id uuid NOT NULL REFERENCES public.journeys(id) ON DELETE CASCADE,
  journey_version integer NOT NULL,
  steps jsonb NOT NULL,                          -- the steps as they were when this run started
  lead_id uuid REFERENCES public.leads(id) ON DELETE CASCADE,   -- null only for a test run
  ref_id uuid,                                   -- what started it (the booking)
  test_phone text,                               -- set only for a test run
  started_at timestamptz NOT NULL,
  next_index integer NOT NULL DEFAULT 0,
  next_at timestamptz,                           -- when the next step is due (a hold never moves it)
  hold_until timestamptz,                        -- daily limit / message hours: not looked at before this
  status text NOT NULL CHECK (status IN ('running', 'finished', 'stopped')),
  stop_reason text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((lead_id IS NULL) = (test_phone IS NOT NULL))
);
-- One run per journey, customer and booking: Came pressed twice starts nothing new.
CREATE UNIQUE INDEX IF NOT EXISTS journey_runs_once
  ON public.journey_runs (journey_id, lead_id, ref_id) WHERE test_phone IS NULL;
CREATE INDEX IF NOT EXISTS journey_runs_due ON public.journey_runs (next_at) WHERE status = 'running';
CREATE INDEX IF NOT EXISTS journey_runs_journey_idx ON public.journey_runs (journey_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.journey_sends (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  run_id uuid NOT NULL REFERENCES public.journey_runs(id) ON DELETE CASCADE,
  journey_id uuid NOT NULL REFERENCES public.journeys(id) ON DELETE CASCADE,
  lead_id uuid REFERENCES public.leads(id) ON DELETE CASCADE,
  step_index integer NOT NULL CHECK (step_index BETWEEN 0 AND 4),
  status text NOT NULL CHECK (status IN ('sent', 'sent_fallback', 'failed', 'skipped', 'waiting')),
  reason_code text,
  reason text,
  what text,                                     -- "Your text" or the template name
  meta_message_id text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (run_id, step_index)
);
CREATE INDEX IF NOT EXISTS journey_sends_journey_idx ON public.journey_sends (journey_id, created_at DESC);

ALTER TABLE public.journeys ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.journey_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.journey_sends ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE public.journeys IS 'Journeys: a start, then 1-5 steps. Service key only.';
COMMENT ON TABLE public.journey_runs IS 'One customer going through one journey. Service key only.';
COMMENT ON TABLE public.journey_sends IS 'One row per journey step handled for a run (History). Service key only.';

-- New permissions journeys.view / journeys.manage go to every role that has the matching Auto-Messages
-- key today, so nobody who manages automatic messages loses sight of Journeys. Owners get every key anyway.
UPDATE public.tenant_roles r
SET permissions = (SELECT array(SELECT DISTINCT p FROM unnest(r.permissions || array['journeys.view']) AS p ORDER BY p))
WHERE r.permissions @> array['auto_messages.view'] AND NOT (r.permissions @> array['journeys.view']);

UPDATE public.tenant_roles r
SET permissions = (SELECT array(SELECT DISTINCT p FROM unnest(r.permissions || array['journeys.manage']) AS p ORDER BY p))
WHERE r.permissions @> array['auto_messages.manage'] AND NOT (r.permissions @> array['journeys.manage']);

-- Journey messages are stored in the chat with reply_source = 'journey' (so they show in the chat and count
-- toward the daily limit). Same list as before plus 'journey'; NOT VALID like the old one (old rows unchecked).
ALTER TABLE public.messages DROP CONSTRAINT IF EXISTS messages_reply_source_check;
ALTER TABLE public.messages ADD CONSTRAINT messages_reply_source_check CHECK (reply_source = ANY (ARRAY[
  'knowledge', 'ai', 'automation', 'reengagement', 'expert_handoff', 'silence_nudge', 'quick_reply_block',
  'business_picker', 'journey'])) NOT VALID;
