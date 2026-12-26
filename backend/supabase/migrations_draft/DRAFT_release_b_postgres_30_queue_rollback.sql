-- Undo DRAFT_release_b_postgres_30_queue.sql. Safe to run twice. Drops the job queue and upkeep rows (queued
-- memory work is lost: drain the queue first).
DROP TABLE IF EXISTS release_b.rb_playground_leases, release_b.rb_tidy_runs, release_b.rb_card_archive,
    release_b.rb_card_expiry, release_b.rb_owners, release_b.rb_turns, release_b.rb_jobs;
DO $$
BEGIN
    IF to_regclass('release_b.schema_version') IS NOT NULL THEN
        DELETE FROM release_b.schema_version WHERE component = 'queue';
    END IF;
END $$;
