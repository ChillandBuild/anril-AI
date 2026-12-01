-- 360_voice_campaign_live_connect.sql
-- Bulk Calls, live connect (Prem, 1 Dec 2026): a campaign can now choose what a press of 1 does.
--   callback (default, what every campaign did before): the person lands in the telecaller call-back list
--   connect: the call stays up and a free telecaller's mobile rings; they talk on the spot
--
-- Example: AstroTamil starts "New year offer" with on_interested = 'connect'.
--   Ravi presses 1    -> his row: connect_status 'ringing', connect_caller_id = Lakshmi, connect_phone '919840011223'
--   Lakshmi picks up  -> 'answered', connect_seconds 240, connect_cost_inr 1.56   (they talked 4 minutes)
--   Meena presses 1, Lakshmi does not pick up in 20 s -> 'missed', and Meena gets a call-back job as before
--   Kumar presses 1 while every telecaller is busy    -> 'none_free', call-back job as before
--
-- Why separate columns: Piopiy treats the telecaller's side as a SECOND call with its own id, seconds and
-- bill (measured on 7 real calls, 1 Dec 2026). billed_seconds / cost_inr stay the lead's side only.
-- result stays 'interested' in every one of these cases, so existing counts and filters do not change.
--
-- Add-only: one column on voice_campaigns, seven on voice_campaign_calls, one unique index, one counting function.
-- Every new column is NULL or has a default, so the backend running before this migration keeps working.
-- Apply BEFORE the backend that uses it is deployed. Undo: undo/360_voice_campaign_live_connect_undo.sql

SET LOCAL lock_timeout = '5s';

ALTER TABLE voice_campaigns
  ADD COLUMN IF NOT EXISTS on_interested text NOT NULL DEFAULT 'callback'
    CHECK (on_interested IN ('callback', 'connect'));

ALTER TABLE voice_campaign_calls
  ADD COLUMN IF NOT EXISTS connect_status     text
    CHECK (connect_status IN ('ringing', 'answered', 'missed', 'none_free')),
  ADD COLUMN IF NOT EXISTS connect_caller_id  uuid REFERENCES callers(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS connect_phone      text CHECK (connect_phone ~ '^91[6-9][0-9]{9}$'),
  ADD COLUMN IF NOT EXISTS connect_call_id    text,
  ADD COLUMN IF NOT EXISTS connect_seconds    integer NOT NULL DEFAULT 0 CHECK (connect_seconds >= 0),
  ADD COLUMN IF NOT EXISTS connect_cost_inr   numeric(10, 2) NOT NULL DEFAULT 0 CHECK (connect_cost_inr >= 0),
  ADD COLUMN IF NOT EXISTS connect_started_at timestamptz;

-- "Is Lakshmi already being rung or talking on another bulk call?" and "how many telecaller lines are in use?"
-- UNIQUE on purpose: one telecaller can be on only ONE live bulk call. Ravi and Meena press 1 in the same
-- instant and both pick Lakshmi: the first write wins, the database refuses the second, and Meena gets the
-- usual call-back instead of a mobile that is already busy.
CREATE UNIQUE INDEX IF NOT EXISTS voice_campaign_calls_connect_live
  ON voice_campaign_calls (connect_caller_id)
  WHERE status = 'dialing' AND connect_status IN ('ringing', 'answered');

COMMENT ON COLUMN voice_campaigns.on_interested IS
  'What a press of 1 does: callback (telecaller call-back list) or connect (ring a free telecaller now, fall back to callback).';
COMMENT ON COLUMN voice_campaign_calls.connect_status IS
  'Live connect: ringing | answered | missed | none_free. NULL = no telecaller was rung for this call.';

-- Counts for the results screen, next to voice_campaign_counts (357). Example for "New year offer":
--   (campaign, 'answered', 9) (campaign, 'missed', 3) (campaign, 'none_free', 2)
CREATE OR REPLACE FUNCTION public.voice_campaign_connect_counts(p_tenant_id uuid, p_campaign_ids uuid[])
RETURNS TABLE (campaign_id uuid, connect_status text, people bigint)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT c.campaign_id, c.connect_status, count(*)
    FROM public.voice_campaign_calls c
   WHERE c.tenant_id = p_tenant_id
     AND c.campaign_id = ANY (p_campaign_ids)
     AND c.connect_status IS NOT NULL
   GROUP BY c.campaign_id, c.connect_status
$$;

REVOKE ALL ON FUNCTION public.voice_campaign_connect_counts(uuid, uuid[]) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.voice_campaign_connect_counts(uuid, uuid[]) TO service_role;
