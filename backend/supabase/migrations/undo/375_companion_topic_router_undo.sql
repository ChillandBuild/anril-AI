-- Undo 375: drops the three columns (rule tags are lost; characters reply with all rules again).
SET LOCAL lock_timeout = '5s';
ALTER TABLE public.companions DROP COLUMN IF EXISTS kb_judge_off;
ALTER TABLE public.companions DROP COLUMN IF EXISTS rule_tags;
ALTER TABLE public.companions DROP COLUMN IF EXISTS topic_rules;
