-- Undo 355: drop the Lead Reply follow-ups and their History (the old 'inbound' steps were never removed by 355).
DROP TABLE IF EXISTS public.lead_reply_followup_sends;
DROP TABLE IF EXISTS public.lead_reply_followups;
