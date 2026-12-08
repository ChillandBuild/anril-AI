-- 387: Bulk Calls - when a customer calls the number back.
--
-- Ravi missed Astro Tamil's "Pongal offer" call and rings 917948568665 back. Piopiy asks our Answer URL what to
-- do; Anril plays the client's call-back greeting, then the Pongal recording, and puts Ravi on the Interested
-- call-back list. Each such call is one voice_inbound_calls row (never a voice_campaign_calls row: those mean
-- "people we called", one per campaign and phone).
--
-- voice_recordings.callback_greeting: the ONE saved recording a client marked "Call-back greeting".
-- voice_campaign_month_usage: rupees now include incoming calls; "answered" (the monthly cap) still counts only
-- the calls we placed: we never refuse a call the customer chose to make.
-- Safe to apply before the code that uses it: nothing writes the new table or column until that code runs.

SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS voice_inbound_calls (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  campaign_id      uuid NOT NULL REFERENCES voice_campaigns(id) ON DELETE CASCADE,
  lead_id          uuid REFERENCES leads(id) ON DELETE SET NULL,
  phone            text NOT NULL CHECK (phone ~ '^[1-9][0-9]{6,15}$'),
  piopiy_uuid      text,
  status           text NOT NULL DEFAULT 'answered' CHECK (status IN ('answered', 'done')),
  digits           text,
  connect_phone    text,               -- the telecaller rung after a press of 1 on a 'connect' campaign
  billed_seconds   integer,
  cost_inr         numeric(10, 2),
  connect_cost_inr numeric(10, 2) NOT NULL DEFAULT 0,
  created_at       timestamptz NOT NULL DEFAULT now(),
  ended_at         timestamptz
);

CREATE INDEX IF NOT EXISTS voice_inbound_calls_tenant_recent
  ON voice_inbound_calls (tenant_id, created_at DESC);

-- Piopiy may send the same incoming call twice (our reply was slow): one row per call.
CREATE UNIQUE INDEX IF NOT EXISTS voice_inbound_calls_one_per_piopiy_call
  ON voice_inbound_calls (tenant_id, piopiy_uuid) WHERE piopiy_uuid IS NOT NULL;

-- RLS on with no policies: service role only, like 357 and 361. Every query filters tenant_id in code.
ALTER TABLE voice_inbound_calls ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE voice_inbound_calls IS
  'Bulk Calls: one call a customer made TO a client''s Bulk Calls number (played a campaign recording, made a call-back).';

ALTER TABLE voice_recordings ADD COLUMN IF NOT EXISTS callback_greeting boolean NOT NULL DEFAULT false;

-- One greeting per client. A deleted recording no longer counts, so deleting it turns the greeting off.
CREATE UNIQUE INDEX IF NOT EXISTS voice_recordings_one_callback_greeting
  ON voice_recordings (tenant_id) WHERE callback_greeting AND deleted_at IS NULL;

CREATE OR REPLACE FUNCTION public.voice_campaign_month_usage(p_tenant_id uuid, p_since timestamptz)
RETURNS TABLE (answered bigint, rupees numeric)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT (SELECT count(*) FROM public.voice_campaign_calls c
           WHERE c.tenant_id = p_tenant_id AND c.ended_at >= p_since AND c.billed_seconds > 0),
         (SELECT coalesce(sum(coalesce(c.cost_inr, 0) + c.connect_cost_inr), 0) FROM public.voice_campaign_calls c
           WHERE c.tenant_id = p_tenant_id AND c.ended_at >= p_since)
       + (SELECT coalesce(sum(coalesce(i.cost_inr, 0) + i.connect_cost_inr), 0) FROM public.voice_inbound_calls i
           WHERE i.tenant_id = p_tenant_id AND i.created_at >= p_since)
$$;

REVOKE ALL ON FUNCTION public.voice_campaign_month_usage(uuid, timestamptz) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.voice_campaign_month_usage(uuid, timestamptz) TO service_role;
