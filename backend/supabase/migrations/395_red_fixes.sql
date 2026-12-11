-- 395: red UX-audit fixes (2026-12-11).
-- 1. A won deal marks its lead converted (P1-10): every code path that sets stage='won'
--    goes through the deals trigger, so the lead's converted_at is set there, once.
-- 2. tenant_subscriptions.anchor_day keeps the billing day a plan was approved on (P2-19),
--    so a cycle anchored on the 31st renews 28 Feb, then 31 Mar (no permanent drift).
-- 3. handover_reminders: one row per tenant per IST day claims the daily "chats still
--    waiting" reminder (P1-9); the primary key makes the claim atomic across workers.

-- 1 ─────────────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION public.deals_sync_lead_is_buyer()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
  ids uuid[] := ARRAY[]::uuid[];
BEGIN
  IF TG_OP <> 'INSERT' AND OLD.lead_id IS NOT NULL THEN ids := ids || OLD.lead_id; END IF;
  IF TG_OP <> 'DELETE' AND NEW.lead_id IS NOT NULL THEN ids := ids || NEW.lead_id; END IF;
  -- A won deal converts its lead (first win wins; a later manual convert is kept).
  IF TG_OP <> 'DELETE' AND NEW.lead_id IS NOT NULL AND NEW.stage = 'won' THEN
    UPDATE leads
       SET converted_at = coalesce(NEW.won_at, now())
     WHERE id = NEW.lead_id
       AND converted_at IS NULL;
  END IF;
  UPDATE leads l
     SET is_buyer = lead_is_buyer(l.id, l.converted_at, l.booked_at)
   WHERE l.id = ANY (ids)
     AND l.is_buyer IS DISTINCT FROM lead_is_buyer(l.id, l.converted_at, l.booked_at);
  RETURN NULL;
END $function$;

-- Backfill: leads that already have a won deal but were never marked converted.
UPDATE leads l
   SET converted_at = w.first_won
  FROM (SELECT lead_id, min(coalesce(won_at, updated_at)) AS first_won
          FROM deals
         WHERE stage = 'won' AND lead_id IS NOT NULL
         GROUP BY lead_id) w
 WHERE l.id = w.lead_id
   AND l.converted_at IS NULL;

-- 2 ─────────────────────────────────────────────────────────────────────────────
ALTER TABLE public.tenant_subscriptions
  ADD COLUMN IF NOT EXISTS anchor_day smallint
  CHECK (anchor_day IS NULL OR anchor_day BETWEEN 1 AND 31);

-- Existing plans keep the renewal day they have today.
UPDATE public.tenant_subscriptions
   SET anchor_day = extract(day FROM period_end)::smallint
 WHERE anchor_day IS NULL AND period_end IS NOT NULL;

-- 3 ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.handover_reminders (
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  sent_on   date NOT NULL,
  waiting   integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, sent_on)
);
ALTER TABLE public.handover_reminders ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.handover_reminders FROM anon, authenticated;
