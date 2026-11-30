-- 354_companion_chips.sql
-- Every reply with reply_format shows exactly 2 follow-up chips (Prem, 30 Nov 2026; chip_pair.py). When the model
-- wrote too few (or none: the AI call failed), the pair is filled from this table, never from another customer:
--   source 'shown': the 2 chips this person was shown with a reply. A chip shown but never tapped may be shown
--                   again (a tapped one came back as their message, so the 7-day check drops it).
--   source 'seed' : a starter set written once per character and language by the model, from the character's
--                   own settings (no customer text). end_user_id is null.
--
-- Example: Karthik asks "வேலை எப்போ கிடைக்கும்?" and the AI call fails → his last reply's untapped chips, then his
-- older ones, then Jothidar AI's Tamil starter set fill the pair:
--   (Astrotamil, Jothidar AI, Karthik, 'அரசு வேலை கிடைக்குமா?', 'ta', 'shown', 10:02)
--   (Astrotamil, Jothidar AI, null,    'கல்யாணம் எப்போ நடக்கும்?', 'ta', 'seed', 09:00)
-- The nightly companion-chips-prune job (03:25 IST) deletes 'shown' rows older than 30 days (chip_pair.prune).
--
-- Add-only: one new table, three indexes. No existing table or row is touched.
-- RLS on with no policies: service role only, like 349 and 351.
-- Apply BEFORE the backend that uses it is deployed (without the table the reads and writes only log a warning
-- and the pair falls back to the built-in floor lines).

SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS companion_chips (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  companion_id  uuid NOT NULL REFERENCES companions(id) ON DELETE CASCADE,
  end_user_id   uuid REFERENCES companion_end_users(id) ON DELETE CASCADE,
  text          text NOT NULL CHECK (length(text) BETWEEN 1 AND 80),
  language      text NOT NULL CHECK (length(language) BETWEEN 1 AND 8),
  source        text NOT NULL CHECK (source IN ('shown', 'seed')),
  created_at    timestamptz NOT NULL DEFAULT now(),
  CHECK ((source = 'seed') = (end_user_id IS NULL))
);

CREATE INDEX IF NOT EXISTS companion_chips_person
  ON companion_chips (companion_id, end_user_id, created_at DESC) WHERE source = 'shown';

CREATE INDEX IF NOT EXISTS companion_chips_shown_age   -- the nightly prune
  ON companion_chips (created_at) WHERE source = 'shown';

CREATE INDEX IF NOT EXISTS companion_chips_seed
  ON companion_chips (companion_id, language) WHERE source = 'seed';

ALTER TABLE companion_chips ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE companion_chips IS
  'Follow-up chips a person was shown (kept 30 days) and each character''s starter set: the fallback when a reply has fewer than 2 chips of its own.';
