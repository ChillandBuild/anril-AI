-- DATA LOSS: this permanently deletes the migration journal, its "never bring back" list and the recovery snapshots. Turn Release B off and take a backup first.
-- Undo DRAFT_release_b_postgres_50_migration.sql (drops only its own tables). Safe to run twice.
DROP TABLE IF EXISTS
    release_b.rollback_writes, release_b.migration_snapshots, release_b.import_rollbacks,
    release_b.import_revoked_clients, release_b.import_tombstones, release_b.import_embed_attempts,
    release_b.import_deltas, release_b.import_records, release_b.migration_audit_log, release_b.cutover_intents,
    release_b.agent_routing_state, release_b.purged_namespaces, release_b.migration_checkpoints,
    release_b.delta_events, release_b.deletion_tombstones, release_b.memory_records, release_b.migration_events,
    release_b.migration_rollbacks, release_b.migration_verifications, release_b.migration_copied_records,
    release_b.migration_approvals, release_b.migrations, release_b.migration_run_approvals CASCADE;
DO $$ BEGIN
    IF to_regclass('release_b.schema_version') IS NOT NULL THEN
        DELETE FROM release_b.schema_version WHERE component = 'migration';
    END IF;
END $$;
