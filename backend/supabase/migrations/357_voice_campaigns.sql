-- 357_voice_campaigns.sql (applied live 2026-11-30 under the name 355_voice_campaigns; renumbered because 355 was taken)
-- Bulk Calls, Mode A (Prem, 30 Nov 2026): a client picks leads, uploads one recording that ends with
-- "press 1 if interested", presses Start, and Anril places the calls through TeleCMI Piopiy, 4 at a time.
--
--   voice_campaigns        one campaign (who, which recording, which number the leads see)
--   voice_campaign_calls   one lead in one campaign, and what happened on that call
--
-- Example: AstroTamil starts "New year offer" for 118 people.
--   voice_campaigns:       (AstroTamil, 'New year offer', 'recording', <audio url>, '917948568665', 'running', 118)
--   voice_campaign_calls:  (…, Lakshmi, '919840011223', 'done', 'interested',     digits '1', 9 billed seconds)
--                          (…, Karthik, '919789044556', 'done', 'not_interested', no key,     12 billed seconds)
--                          (…, Meena,   '919952077889', 'done', 'no_answer',      never picked up)
--
-- result is decided in ONE place (services/voice_campaign_results.classify):
--   answered + pressed 1 -> interested | answered, no 1 -> not_interested | not answered / failed -> no_answer
--
-- Also adds the public storage bucket for the recordings: Piopiy downloads the file by plain HTTPS,
-- so it cannot be a signed-URL bucket. Paths are <tenant_id>/<random>.<ext>, never guessable.
--
-- Add-only: two new tables, four indexes, one counting function, one bucket. No existing table or row is touched.
-- RLS on with no policies: service role only, like 349, 351 and 354. Every query filters tenant_id in code.
-- Apply BEFORE the backend that uses it is deployed. Undo: undo/357_voice_campaigns_undo.sql

SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS voice_campaigns (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  mode          text NOT NULL DEFAULT 'recording' CHECK (mode IN ('recording')),
  audio_url     text NOT NULL CHECK (audio_url LIKE 'https://%'),
  audio_seconds integer CHECK (audio_seconds IS NULL OR audio_seconds BETWEEN 1 AND 600),
  caller_id     text NOT NULL CHECK (caller_id ~ '^[1-9][0-9]{6,15}$'),
  status        text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'running', 'stopped', 'done')),
  stop_reason   text,
  total_count   integer NOT NULL DEFAULT 0 CHECK (total_count >= 0),
  created_by    uuid,
  created_at    timestamptz NOT NULL DEFAULT now(),
  started_at    timestamptz,
  finished_at   timestamptz
);

CREATE INDEX IF NOT EXISTS voice_campaigns_tenant_recent
  ON voice_campaigns (tenant_id, created_at DESC);

CREATE INDEX IF NOT EXISTS voice_campaigns_running   -- the dispatcher's "who still has work" scan
  ON voice_campaigns (started_at) WHERE status = 'running';

CREATE TABLE IF NOT EXISTS voice_campaign_calls (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  campaign_id       uuid NOT NULL REFERENCES voice_campaigns(id) ON DELETE CASCADE,
  tenant_id         uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  lead_id           uuid REFERENCES leads(id) ON DELETE SET NULL,
  phone             text NOT NULL CHECK (phone ~ '^[1-9][0-9]{6,15}$'),
  name              text,
  status            text NOT NULL DEFAULT 'queued'
                      CHECK (status IN ('queued', 'dialing', 'done', 'cancelled')),
  result            text CHECK (result IN ('interested', 'not_interested', 'no_answer')),
  digits            text,
  piopiy_request_id text,
  piopiy_call_id    text,
  billed_seconds    integer,
  cost_inr          numeric(10, 2),
  hangup_reason     text,
  dialed_at         timestamptz,
  answered_at       timestamptz,
  ended_at          timestamptz,
  created_at        timestamptz NOT NULL DEFAULT now(),
  UNIQUE (campaign_id, phone),
  CHECK ((status = 'done') = (result IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS voice_campaign_calls_by_campaign
  ON voice_campaign_calls (campaign_id, status);

CREATE INDEX IF NOT EXISTS voice_campaign_calls_in_flight   -- "how many of the 4 lines are busy" + stuck-call sweep
  ON voice_campaign_calls (dialed_at) WHERE status = 'dialing';

ALTER TABLE voice_campaigns ENABLE ROW LEVEL SECURITY;
ALTER TABLE voice_campaign_calls ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE voice_campaigns IS
  'Bulk Calls: one recorded-message call campaign per row (Reach > Bulk Calls).';
COMMENT ON TABLE voice_campaign_calls IS
  'Bulk Calls: one lead in one campaign. result = interested | not_interested | no_answer, set once the Piopiy call report arrives.';

-- The results screen refreshes every few seconds: count in the database instead of downloading
-- up to 5,000 call rows each time. Example for "New year offer" half way through:
--   (campaign, 'queued', NULL, 60) (campaign, 'dialing', NULL, 4) (campaign, 'done', 'interested', 9)
--   (campaign, 'done', 'not_interested', 21) (campaign, 'done', 'no_answer', 24)
CREATE OR REPLACE FUNCTION public.voice_campaign_counts(p_tenant_id uuid, p_campaign_ids uuid[])
RETURNS TABLE (campaign_id uuid, status text, result text, people bigint)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT c.campaign_id, c.status, c.result, count(*)
    FROM public.voice_campaign_calls c
   WHERE c.tenant_id = p_tenant_id
     AND c.campaign_id = ANY (p_campaign_ids)
   GROUP BY c.campaign_id, c.status, c.result
$$;

REVOKE ALL ON FUNCTION public.voice_campaign_counts(uuid, uuid[]) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.voice_campaign_counts(uuid, uuid[]) TO service_role;

INSERT INTO storage.buckets (id, name, public) VALUES ('voice-campaign-audio', 'voice-campaign-audio', true)
  ON CONFLICT (id) DO NOTHING;
UPDATE storage.buckets SET file_size_limit = 5242880,
  allowed_mime_types = ARRAY['audio/wav', 'audio/x-wav', 'audio/wave', 'audio/vnd.wave', 'audio/mpeg', 'audio/mp3']
 WHERE id = 'voice-campaign-audio';
