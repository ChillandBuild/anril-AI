-- Undo 408. Drops the journeys tables (their history goes too) and takes the two keys back off every role.
DROP TABLE IF EXISTS public.journey_sends;
DROP TABLE IF EXISTS public.journey_runs;
DROP TABLE IF EXISTS public.journeys;
UPDATE public.tenant_roles
SET permissions = array_remove(array_remove(permissions, 'journeys.view'), 'journeys.manage')
WHERE permissions && array['journeys.view', 'journeys.manage'];
DELETE FROM public.app_settings WHERE key = 'journey_daily_cap';
-- Journey chat rows stay (they're real messages): relabel them, then restore the old list.
UPDATE public.messages SET reply_source = 'automation' WHERE reply_source = 'journey';
ALTER TABLE public.messages DROP CONSTRAINT IF EXISTS messages_reply_source_check;
ALTER TABLE public.messages ADD CONSTRAINT messages_reply_source_check CHECK (reply_source = ANY (ARRAY[
  'knowledge', 'ai', 'automation', 'reengagement', 'expert_handoff', 'silence_nudge', 'quick_reply_block',
  'business_picker'])) NOT VALID;
