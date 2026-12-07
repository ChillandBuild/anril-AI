-- 374_companion_chat_facts.sql
-- Jothidar reliability, phase 2 (docs/superpowers/specs/2026-12-06-jothidar-reliability-design.md, phase 2):
-- the chat record and the contradiction check.
--
-- companion_end_users.chat_facts: the life facts this person stated or a question assumed, with their own words
-- and when (companion/chat_facts.py). One row per profile, like the chart the app sends with it.
--   Example: {"marital_status": {"value": "unmarried", "quote": "Enaku marriage epo nadakum",
--             "at": "2026-12-03T10:24:48Z", "how": "assumed"},
--             "open_conflict": {"fact": "marital_status", "old": "unmarried", "new": "married",
--             "old_quote": "Enaku marriage epo nadakum", "new_quote": "En husband work epdi irkum", "at": "..."}}
-- Live, 3 Dec: "when will I marry" -> "my husband" -> "my son" -> "married 11 years" in 16 minutes, and the bot
-- answered each question alone.
--
-- A saved verdict built on a fact the person later corrects (the 3:54 marriage window, once they say they have been
-- married 11 years) is deleted by code (store.withdraw_verdicts), so the next answer can be saved fresh under the
-- same unique key. No column needed for that.
--
-- Add-only: one jsonb column with a constant default (no table rewrite). RLS untouched.
-- Apply BEFORE the backend that reads them is deployed.

SET LOCAL lock_timeout = '5s';

ALTER TABLE companion_end_users ADD COLUMN IF NOT EXISTS chat_facts jsonb NOT NULL DEFAULT '{}'::jsonb;
