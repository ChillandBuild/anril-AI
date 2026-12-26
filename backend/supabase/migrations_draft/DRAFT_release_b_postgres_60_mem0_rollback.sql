-- DATA LOSS: this permanently deletes EVERY CUSTOMER MEMORY and its history. Turn Release B off and take a backup first.
-- Undo DRAFT_release_b_postgres_60_mem0.sql: drops only this part's tables (the vector extension stays: other
-- schemas may use it). Safe to run twice.
DROP TABLE IF EXISTS release_b.mem0_session_owners;
DROP TABLE IF EXISTS release_b.mem0_user_sessions;
DROP TABLE IF EXISTS release_b.mem0_messages;
DROP TABLE IF EXISTS release_b.mem0_history;
DROP TABLE IF EXISTS release_b.mem0_vectors_entities;
DROP TABLE IF EXISTS release_b.mem0_vectors;
DROP TABLE IF EXISTS release_b.mem0_store_meta;
DO $$
BEGIN
    IF to_regclass('release_b.schema_version') IS NOT NULL THEN
        DELETE FROM release_b.schema_version WHERE component = 'mem0';
    END IF;
END $$;
