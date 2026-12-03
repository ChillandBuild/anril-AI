-- 366_companion_verdicts.sql
-- A repeat question gets the same verdict and the same dates (AstroTamil's answer rules, 3 Dec 2026: "if a question
-- repeats, even reworded or asked on another day, the verdict and dates must stay exactly the same").
-- The first [window: ...] line a chart guard character gives a person, per topic, kind of question and running
-- dasa-bhukti, is kept here with the [remedy: ...] line that came with it; the next time that person asks about that topic in that same period, the line is
-- shown to the model as its earlier answer and code puts it back word for word (companion/verdicts.py).
-- A new dasa or bhukti is a new period: the chart has moved on, so a new verdict is allowed.
--
-- Example: Karthik asks "Enaku marriage epo nadakum" during Rahu dasa - Saturn bhukti:
--   (Astrotamil, Jothidar AI, Karthik, 'marriage', 'when', 'Rahu-Saturn',
--    'இப்போ தெளிவான அறிகுறி இல்ல; next: சனி தசை - புதன் புத்தி, டிசம்பர் 2029')
-- A week later "kalyanam eppo?" gets that same line first, and the reply adds something new.
--
-- Add-only: one new table, no index beyond its unique key. No existing table or row is touched.
-- RLS on with no policies: service role only, like 349, 351 and 354.
-- Deleted with the person: store.forget_end_user deletes the rows (the person row itself is kept, so the
-- ON DELETE CASCADE below only covers a real delete).
-- Apply BEFORE the backend that uses it is deployed (without the table the read and the write only log a warning
-- and replies run as before).

SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS companion_verdicts (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  companion_id  uuid NOT NULL REFERENCES companions(id) ON DELETE CASCADE,
  end_user_id   uuid NOT NULL REFERENCES companion_end_users(id) ON DELETE CASCADE,
  topic         text NOT NULL CHECK (length(topic) BETWEEN 1 AND 80),
  kind          text NOT NULL CHECK (kind IN ('when', 'verdict')),
  period        text NOT NULL CHECK (length(period) BETWEEN 1 AND 40),
  line          text NOT NULL CHECK (length(line) BETWEEN 1 AND 200),
  remedy        text CHECK (remedy IS NULL OR length(remedy) BETWEEN 1 AND 200),
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (companion_id, end_user_id, topic, kind, period)
);

ALTER TABLE companion_verdicts ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE companion_verdicts IS
  'The first verdict / time window (and its remedy) a chart guard character gave a person per topic, question kind and running dasa-bhukti: repeats get the same lines.';
