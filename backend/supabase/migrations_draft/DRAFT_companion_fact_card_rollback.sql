-- Undo DRAFT_companion_fact_card.sql. Saved cards (companion_end_users.chat_facts) are not touched.
ALTER TABLE public.companions DROP COLUMN IF EXISTS fact_card;
