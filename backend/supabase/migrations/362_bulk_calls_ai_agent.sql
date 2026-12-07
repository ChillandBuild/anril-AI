-- 362_bulk_calls_ai_agent.sql
-- Bulk Calls, the AI agent (Prem, 1 Dec 2026; plan docs/superpowers/plans/2026-12-01-bulk-calls-ai-agent.md).
-- A client can now pick, per campaign:
--   1. how a call starts: the recording (as before) or the AI agent      -> voice_campaigns.mode 'ai'
--   2. what a press of 1 does on a recording call: telecaller, call-back list, or the AI agent
--                                                                         -> voice_campaigns.on_interested 'ai'
--   3. the AI's goal line, "interested" rule, warm/blind handover, what to do when the AI is down,
--      max call length                                                    -> voice_campaigns.ai_settings
-- and each person's row says what really went out and what the AI concluded -> voice_campaign_calls.call_kind,
-- ai_reason, ai_note, ai_handover. One row per AI conversation holds the meter and the transcript -> voice_ai_calls.
--
-- Example: AstroTamil's "Pongal offer" has mode 'ai' and ai_settings
--   {"goal": "Pongal offer: 20% off reports till 15 Jan", "interested_rule": "wants the offer or asks for a call back",
--    "handover": "warm", "on_ai_down": "recording", "max_seconds": 300}
-- Ravi's row: call_kind 'ai', result interested, ai_reason "wants it for his son", ai_handover 'warm'.
-- His voice_ai_calls row: 212 seconds, average reply 900 ms, 3 interruptions, est. Rs 1.40, the transcript.
--
-- Add-only for data. Changed rules: mode and on_interested each allow one more value, and audio_url may be
-- NULL on an AI campaign only (a recording campaign still needs one). The backend running before this
-- migration never writes 'ai', so it keeps working. Apply BEFORE the backend that uses it is deployed.
-- Undo: undo/362_bulk_calls_ai_agent_undo.sql

SET LOCAL lock_timeout = '5s';

ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_mode_check;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_mode_check CHECK (mode IN ('recording', 'ai'));

ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_on_interested_check;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_on_interested_check
  CHECK (on_interested IN ('callback', 'connect', 'ai'));

-- An AI campaign may have no recording (it needs one only when "play the recording" is its AI-down choice,
-- which the backend checks). A recording campaign still must have one.
ALTER TABLE voice_campaigns ALTER COLUMN audio_url DROP NOT NULL;
ALTER TABLE voice_campaigns DROP CONSTRAINT IF EXISTS voice_campaigns_recording_has_audio;
ALTER TABLE voice_campaigns ADD CONSTRAINT voice_campaigns_recording_has_audio
  CHECK (mode <> 'recording' OR audio_url IS NOT NULL);

ALTER TABLE voice_campaigns
  ADD COLUMN IF NOT EXISTS ai_settings jsonb CHECK (ai_settings IS NULL OR jsonb_typeof(ai_settings) = 'object');

COMMENT ON COLUMN voice_campaigns.ai_settings IS
  'AI agent settings for this campaign: goal, interested_rule, handover (warm|blind), on_ai_down (pause|recording|telecaller|second_agent), max_seconds. NULL when the AI is not used.';

ALTER TABLE voice_campaign_calls
  ADD COLUMN IF NOT EXISTS call_kind   text CHECK (call_kind IN ('recording', 'ai', 'telecaller')),
  ADD COLUMN IF NOT EXISTS ai_reason   text CHECK (ai_reason IS NULL OR length(ai_reason) <= 300),
  ADD COLUMN IF NOT EXISTS ai_note     text CHECK (ai_note IS NULL OR length(ai_note) <= 1000),
  ADD COLUMN IF NOT EXISTS ai_handover text CHECK (ai_handover IN ('warm', 'blind', 'none_free', 'missed', 'failed'));

-- Applied as a second step the same night (live name 362_bulk_calls_ai_agent_verdict).
ALTER TABLE voice_campaign_calls
  ADD COLUMN IF NOT EXISTS ai_verdict text CHECK (ai_verdict IN ('interested', 'not_interested'));
COMMENT ON COLUMN voice_campaign_calls.ai_verdict IS
  'What the AI agent concluded against the campaign''s "interested" rule. When set it decides the result of an answered call (a key press alone no longer does). NULL = the AI gave no verdict.';

COMMENT ON COLUMN voice_campaign_calls.call_kind IS
  'What was really placed for this person: recording | ai | telecaller (an AI-down fallback may differ from the campaign mode). NULL = not dialed yet, or dialed before 362.';
COMMENT ON COLUMN voice_campaign_calls.ai_handover IS
  'AI handed the person to a telecaller: warm | blind; or could not: none_free | missed | failed. NULL = no handover asked.';

-- One row per AI conversation (an AI campaign call, or the AI part of a recording call after a press of 1).
CREATE TABLE IF NOT EXISTS voice_ai_calls (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  campaign_id      uuid NOT NULL REFERENCES voice_campaigns(id) ON DELETE CASCADE,
  call_row_id      uuid NOT NULL UNIQUE REFERENCES voice_campaign_calls(id) ON DELETE CASCADE,
  agent            text NOT NULL DEFAULT 'primary' CHECK (agent IN ('primary', 'second')),
  seconds          integer NOT NULL DEFAULT 0 CHECK (seconds >= 0),
  input_tokens     integer NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
  output_tokens    integer NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
  replies          integer NOT NULL DEFAULT 0 CHECK (replies >= 0),
  reply_ms_avg     integer CHECK (reply_ms_avg IS NULL OR reply_ms_avg >= 0),
  reply_ms_max     integer CHECK (reply_ms_max IS NULL OR reply_ms_max >= 0),
  interruptions    integer NOT NULL DEFAULT 0 CHECK (interruptions >= 0),
  cut_off          boolean NOT NULL DEFAULT false,   -- the person hung up while the AI was speaking
  failed           boolean NOT NULL DEFAULT false,
  failure_reason   text CHECK (failure_reason IS NULL OR length(failure_reason) <= 200),
  est_provider_inr numeric(10, 2) NOT NULL DEFAULT 0 CHECK (est_provider_inr >= 0),
  transcript       jsonb CHECK (transcript IS NULL OR jsonb_typeof(transcript) = 'array'),
  summary          text CHECK (summary IS NULL OR length(summary) <= 1000),
  started_at       timestamptz,
  ended_at         timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS voice_ai_calls_tenant_recent ON voice_ai_calls (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS voice_ai_calls_by_campaign ON voice_ai_calls (campaign_id);

-- RLS on with no policies: service role only, like 357 and 361. Every query filters tenant_id in code.
ALTER TABLE voice_ai_calls ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE voice_ai_calls IS
  'Bulk Calls AI agent: one row per AI conversation. The meter (seconds, tokens, reply times, interruptions, estimated provider rupees) and, per the client''s choice, the transcript or a summary. Transcripts are cleared after 90 days.';

-- "AI calls this month" for the tiles and the monthly AI-minutes cap.
-- Example: AstroTamil, 1-12 Dec: 140 AI calls, 21,300 seconds (355 min), est. Rs 196.40 provider, Rs 136.50 line.
CREATE OR REPLACE FUNCTION public.voice_ai_month_usage(p_tenant_id uuid, p_since timestamptz)
RETURNS TABLE (calls bigint, seconds bigint, provider_inr numeric, line_inr numeric)
LANGUAGE sql
STABLE
SET search_path = public, pg_temp
AS $$
  SELECT count(a.id),
         coalesce(sum(a.seconds), 0),
         coalesce(sum(a.est_provider_inr), 0),
         coalesce(sum(coalesce(c.cost_inr, 0) + c.connect_cost_inr), 0)
    FROM public.voice_ai_calls a
    JOIN public.voice_campaign_calls c ON c.id = a.call_row_id
   WHERE a.tenant_id = p_tenant_id
     AND a.created_at >= p_since
$$;

REVOKE ALL ON FUNCTION public.voice_ai_month_usage(uuid, timestamptz) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.voice_ai_month_usage(uuid, timestamptz) TO service_role;
