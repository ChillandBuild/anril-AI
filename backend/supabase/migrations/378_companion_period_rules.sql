-- 378_companion_period_rules.sql
-- Linked periods: code works out WHICH தசை-புத்தி answers a timing question, from the business's own rule book,
-- so the model only explains it (jothidar-linked-periods-plan.md; eval 7 Dec 2026: the model had Rule Book 2.1
-- "profit comes in the 2nd, 10th or 11th lord's period" and still named an unlinked சுக்கிரன் புத்தி).
--
-- companions.period_rules: one row per timing rule of the business's rule book; empty = feature off (every
-- character except the ones Claude fills after the business approves its table).
--   Example (AstroTamil Rule Book 2.1):
--   {"id": "2.1", "name": "business profit", "words": "லாப|laabam|labam|profit",
--    "lords": [10, 11, 2], "karakas": [], "in_houses": [], "caution_lords": [], "caution_note": ""}
--   For a ரிஷப lagna: lords of 10, 11, 2 = சனி, குரு, புதன் -> the running புதன் புத்தி is the linked period.
--
-- Additive, constant default (no rewrite). Safe before or after the code deploy (read with .get()).
-- Undo: undo/378_companion_period_rules_undo.sql
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.companions ADD COLUMN IF NOT EXISTS period_rules jsonb NOT NULL DEFAULT '[]'::jsonb;
