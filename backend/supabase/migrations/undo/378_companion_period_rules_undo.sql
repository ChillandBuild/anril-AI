-- Undo 378: drops the column (the timing tables are lost; replies go back to the model choosing periods).
SET LOCAL lock_timeout = '5s';
ALTER TABLE public.companions DROP COLUMN IF EXISTS period_rules;
