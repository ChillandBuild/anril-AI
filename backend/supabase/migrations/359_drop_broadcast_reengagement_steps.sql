-- 359_drop_broadcast_reengagement_steps.sql
-- APPLY ONLY AFTER the backend with Campaign follow-ups (358) is live on Render: until then the old backend
-- still runs these rows. The new backend never reads 'broadcast' (or 'inbound') rows and the API refuses
-- to create them. Idempotent. It also deletes the old 'inbound' (Lead Reply) steps that 355 copied.

-- Broadcast steps made after 358 ran: copy them too (same as 358; re-running copies nothing twice).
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


-- Logs the old backend wrote after 358 ran: copy them into History first (same mapping as 358).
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

-- Lead Reply ('inbound') steps made after 355 ran: copy them too (same as 355; re-running copies nothing twice).
INSERT INTO public.lead_reply_followups
  (tenant_id, name, enabled, enabled_at, target_segments, target_sources, target_group_id,
   stop_on_booked, stop_on_lost, steps, created_at, updated_at)
SELECT
  s.tenant_id,
  'Lead Reply Follow-up',
  true,
  s.created_at,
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
WHERE s.type = 'inbound'
  AND NOT EXISTS (
    SELECT 1 FROM public.lead_reply_followups f
    WHERE f.tenant_id = s.tenant_id AND f.created_at = COALESCE(s.created_at, now())
  );

-- Old Campaign Follow-up ('broadcast', copied by 358/this file) and Lead Reply ('inbound', copied by 355)
-- steps; their reengagement_logs go with them (ON DELETE CASCADE).
DELETE FROM public.reengagement_steps WHERE type IN ('broadcast', 'inbound');

ALTER TABLE public.reengagement_steps DROP CONSTRAINT IF EXISTS reengagement_steps_type_check;
ALTER TABLE public.reengagement_steps ADD CONSTRAINT reengagement_steps_type_check
  CHECK (type IN ('campaign_reply'));
