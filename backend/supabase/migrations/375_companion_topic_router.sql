-- 375_companion_topic_router.sql
-- Jothidar reliability, phase 3: rules by topic (docs/superpowers/specs/2026-12-06-jothidar-reliability-design.md).
--
-- companions.topic_rules: when true, each message gets only the rules tagged "always" plus the rules tagged with
-- the message's topics (companion/rule_router.py); a message with no topic gets every rule. Default false = every
-- character exactly as before. Turned on per character, Jothidar first, so it can be switched off without a deploy.
-- companions.rule_tags: the tags code gave each rule when the rules were saved:
--   [{"rule": "<the rule text>", "tags": ["always"]}, {"rule": "<porutham rule>", "tags": ["marriage"]}]
--   A rule whose text has no entry (edited since) counts as "always".
--   Example: Jothidar's 40 rules -> "enakku eppo kalyanam?" sends the ~20 "always" + "marriage" ones.
-- companions.kb_judge_off: when true (and topic_rules is on), the knowledge search keeps its top passages by score
-- and skips the judge call (~7,000 input tokens a message). Default false.
--
-- Additive. Safe before or after the code deploy (the code reads them with .get()).
-- Undo: undo/375_companion_topic_router_undo.sql
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.companions ADD COLUMN IF NOT EXISTS topic_rules boolean NOT NULL DEFAULT false;
ALTER TABLE public.companions ADD COLUMN IF NOT EXISTS rule_tags jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE public.companions ADD COLUMN IF NOT EXISTS kb_judge_off boolean NOT NULL DEFAULT false;
