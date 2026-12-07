-- 376_companion_reply_grades.sql
-- Jothidar reliability, phase 5: the judge works offline (docs/superpowers/specs/2026-12-06-jothidar-reliability-design.md).
-- A nightly job grades a 10% sample of yesterday's companion replies with a stronger model and keeps the result
-- here; the Mon + Thu watchman reads the flags. Nothing here is shown to the person or blocks a reply.
--   Example row: (Astrotamil, Jothidar AI, <message id>, scores {"warm": 4, "answers": 5, "promise": 5},
--                 flags {"false_self_claim"}, 'google/gemini-3.8-flash')
--
-- Add-only: one new table, RLS on with no policies: service role only, like 349 and 366.
-- Deleted with the message (ON DELETE CASCADE), so a forgotten person's grades go with their messages.
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS companion_reply_grades (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  companion_id  uuid NOT NULL REFERENCES companions(id) ON DELETE CASCADE,
  message_id    uuid NOT NULL UNIQUE REFERENCES companion_messages(id) ON DELETE CASCADE,
  scores        jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (pg_column_size(scores) <= 1000),
  flags         text[] NOT NULL DEFAULT '{}' CHECK (cardinality(flags) <= 10),
  model         text NOT NULL CHECK (length(model) BETWEEN 1 AND 80),
  graded_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS companion_reply_grades_flagged
  ON companion_reply_grades (companion_id, graded_at DESC) WHERE cardinality(flags) > 0;

ALTER TABLE companion_reply_grades ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE companion_reply_grades IS
  'Nightly offline grades of a sample of companion replies (phase 5); flags feed the watchman. Never shown to the person.';
