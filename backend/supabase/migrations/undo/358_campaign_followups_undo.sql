-- Undo 358: drop the Campaign follow-ups and their History (the old 'broadcast' steps were never removed by 358).
DROP TABLE IF EXISTS public.campaign_followup_sends;
DROP TABLE IF EXISTS public.campaign_followups;
