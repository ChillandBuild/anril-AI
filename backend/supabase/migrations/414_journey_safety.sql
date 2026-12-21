-- 414_journey_safety.sql
-- Group 6 Journey safety (docs/plans/group6-journey-safety.md). Additive and idempotent.
-- Apply before the backend goes out: the journeys job reads journeys.priority and writes journey_days.

-- A: which journey goes first when two are due for the same customer. Read live, not from the run's copy.
ALTER TABLE public.journeys ADD COLUMN IF NOT EXISTS priority text NOT NULL DEFAULT 'normal';
ALTER TABLE public.journeys DROP CONSTRAINT IF EXISTS journeys_priority_check;
ALTER TABLE public.journeys ADD CONSTRAINT journeys_priority_check CHECK (priority IN ('high', 'normal', 'low'));

-- B: one journey message per customer per India day. The row is inserted before the message goes, so the primary
-- key decides between two workers; it is deleted when the message never left (services/journey_day.py).
-- run_id has no foreign key: deleting the journey must not free a day whose message already went.
CREATE TABLE IF NOT EXISTS public.journey_days (
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  lead_id uuid NOT NULL REFERENCES public.leads(id) ON DELETE CASCADE,
  day date NOT NULL,                                 -- the India date
  run_id uuid NOT NULL,
  step_index integer NOT NULL,
  claimed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, lead_id, day)
);
CREATE INDEX IF NOT EXISTS journey_days_lead_idx ON public.journey_days (lead_id);
ALTER TABLE public.journey_days ENABLE ROW LEVEL SECURITY;
COMMENT ON TABLE public.journey_days IS 'Whose journey step has a customer''s day (one a day). Service key only.';

-- D: automatic WhatsApp messages that leave no chat row (payment links, payment receipts), so the daily limit can
-- count them (services/daily_limit.py note_sent). Not shown anywhere.
CREATE TABLE IF NOT EXISTS public.automatic_notices (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  lead_id uuid NOT NULL REFERENCES public.leads(id) ON DELETE CASCADE,
  kind text NOT NULL,                                -- pay_link, receipt, view_order
  meta_message_id text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS automatic_notices_lead_idx ON public.automatic_notices (lead_id, created_at DESC);
CREATE INDEX IF NOT EXISTS automatic_notices_tenant_idx ON public.automatic_notices (tenant_id);
ALTER TABLE public.automatic_notices ENABLE ROW LEVEL SECURITY;
COMMENT ON TABLE public.automatic_notices IS 'Automatic messages sent without a chat row, for the daily limit. Service key only.';
