-- 379 (applied live as "372_report_card_passed" on 2026-12-07; renumbered because a teammate took 372-378): "Passed to a person" means one thing everywhere (yellow fix P2-17, 2026-12-07).
-- The report card counted a handover only when the same chat also had an inbound message in the period;
-- Reports > Team counted every lead with a handover opened in the period. Brain, the report card and
-- Reports now all use the Team rule: distinct leads with a handover opened in the period, any status.
-- Only the `handed` set changes (no join to `inbound`); chats and handled-alone are unchanged.
-- Undo: re-run 326_ai_report_card_counts.sql.
CREATE OR REPLACE FUNCTION public.ai_report_card_counts(p_tenant_id uuid, p_start timestamptz, p_end timestamptz)
RETURNS TABLE (chats bigint, handled_alone bigint, handed_over bigint, knowledge_gaps bigint)
LANGUAGE sql
STABLE
SET search_path = public
AS $$
  WITH inbound AS (
    SELECT DISTINCT m.lead_id FROM public.messages m
    WHERE m.tenant_id = p_tenant_id AND m.created_at >= p_start AND m.created_at < p_end
      AND m.direction = 'inbound' AND m.lead_id IS NOT NULL
  ),
  answered AS (
    SELECT DISTINCT m.lead_id FROM public.messages m
    WHERE m.tenant_id = p_tenant_id AND m.created_at >= p_start AND m.created_at < p_end
      AND m.direction = 'outbound' AND m.is_ai_generated IS TRUE
      AND m.reply_source IN ('ai', 'knowledge') AND m.lead_id IS NOT NULL
  ),
  -- one row per chat that was handed over, under its most telling reason:
  -- 1 asked for a person, 2 missing answer, 3 payment link, 4 other
  handed AS (
    SELECT h.lead_id,
           MIN(CASE
                 WHEN btrim(h.reason) = 'User requested a human agent' THEN 1
                 WHEN btrim(h.reason) IN (
                   'Anril told the customer it is checking with the team',
                   'Aira told the customer it is checking with the team',
                   'AI failed to generate a response',
                   'AI gave a generic fallback reply',
                   'AI indicated team will follow up') THEN 2
                 WHEN lower(btrim(h.reason)) LIKE 'payment link could not be created%' THEN 3
                 ELSE 4
               END) AS top_kind
    FROM public.chat_handovers h
    WHERE h.tenant_id = p_tenant_id AND h.opened_at >= p_start AND h.opened_at < p_end
      AND h.lead_id IS NOT NULL
    GROUP BY h.lead_id
  )
  SELECT
    (SELECT count(*) FROM inbound),
    (SELECT count(*) FROM inbound i JOIN answered a ON a.lead_id = i.lead_id
       WHERE NOT EXISTS (SELECT 1 FROM handed x WHERE x.lead_id = i.lead_id)),
    (SELECT count(*) FROM handed),
    (SELECT count(*) FROM handed WHERE top_kind = 2);
$$;

REVOKE ALL ON FUNCTION public.ai_report_card_counts(uuid, timestamptz, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.ai_report_card_counts(uuid, timestamptz, timestamptz) FROM anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ai_report_card_counts(uuid, timestamptz, timestamptz) TO service_role;
