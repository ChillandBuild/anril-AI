-- Undo DRAFT_release_b_postgres_40_lifecycle.sql. Drops only this part's tables. Safe to run twice.
-- WARNING: forgetting markers are the record that stops a forgotten memory coming back. Dropping them is
-- only right when rolling back to a state that holds them elsewhere (a copy of this schema or the SQLite file).
DROP TABLE IF EXISTS release_b.memory_pause_windows;
DROP TABLE IF EXISTS release_b.memory_references;
DROP TABLE IF EXISTS release_b.sharing_grants;
DROP TABLE IF EXISTS release_b.bulk_confirmation_tokens;
DROP TABLE IF EXISTS release_b.deletion_markers;
DO $$ BEGIN
    IF to_regclass('release_b.schema_version') IS NOT NULL THEN
        DELETE FROM release_b.schema_version WHERE component = 'lifecycle';
    END IF;
END $$;
