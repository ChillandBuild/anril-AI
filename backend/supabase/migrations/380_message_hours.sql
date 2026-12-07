-- 380 (applied live as "373_message_hours" on 2026-12-07; renumbered because a teammate took 372-378): one "Messages go out" setting (yellow fix P1-15b, 2026-12-07). Seed only, no schema change.
-- Automatic senders now read app_settings key `message_hours`:
--   {"on": bool, "days": [0..6, Mon=0], "start": "HH:MM", "end": "HH:MM"}  (IST)
-- A tenant with no row gets the default {"on": true, all days, 09:00-21:00} from message_hours.py.
-- The old per-feature quiet hours were stored as the hours NOT to send (quiet start/end), so the
-- send window is the inverse: start = quiet_end, end = quiet_start.
-- Source: the lead-reply follow-up quiet hours only (the general follow-up setting). The silence
-- nudge's own quiet hours are NOT copied: they were set for one feature, and widening every
-- automatic sender (payment reminders, offers) to them could send at night. Those tenants get the
-- default 09:00-21:00 and can widen it in Settings.
-- Live on 2026-12-07: no lead_reply_quiet_* rows (so this inserts nothing there); one tenant had
-- silence_nudge_quiet_start = 03:00 and moves to the default.
-- Old keys are left in place here; Task 7 removes the code that reads them.
-- Undo: DELETE FROM public.app_settings WHERE key = 'message_hours';  (only rows this seed wrote exist
-- until an owner saves the new setting, so run the undo before anyone saves.)
WITH s AS (
  SELECT tenant_id,
         max(value) FILTER (WHERE key = 'lead_reply_quiet_enabled') AS lr_on,
         max(value) FILTER (WHERE key = 'lead_reply_quiet_start')   AS lr_qs,
         max(value) FILTER (WHERE key = 'lead_reply_quiet_end')     AS lr_qe
  FROM public.app_settings
  WHERE tenant_id IS NOT NULL
    AND key IN ('lead_reply_quiet_enabled', 'lead_reply_quiet_start', 'lead_reply_quiet_end')
  GROUP BY tenant_id
),
picked AS (
  SELECT tenant_id,
         coalesce(lr_on, 'true') <> 'false' AS is_on,
         coalesce(lr_qe, '09:00')           AS send_start,
         coalesce(lr_qs, '21:00')           AS send_end
  FROM s
)
INSERT INTO public.app_settings (tenant_id, key, value, is_secret, updated_at)
SELECT tenant_id, 'message_hours',
       json_build_object('on', is_on, 'days', json_build_array(0,1,2,3,4,5,6),
                         'start', send_start, 'end', send_end)::text,
       false, now()
FROM picked
WHERE send_start ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'
  AND send_end   ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'
  AND send_start <> send_end
  AND NOT (is_on AND send_start = '09:00' AND send_end = '21:00')   -- same as the default: no row needed
ON CONFLICT (tenant_id, key) DO NOTHING;
