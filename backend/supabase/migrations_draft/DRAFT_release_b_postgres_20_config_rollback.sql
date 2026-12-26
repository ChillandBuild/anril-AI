-- DATA LOSS: this permanently deletes every saved agent setting and every encrypted client API key. Turn Release B off and take a backup first.
-- Undo DRAFT_release_b_postgres_20_config.sql. Drops only these tables. Safe to run twice.
DO $$
BEGIN
    IF to_regclass('release_b.schema_version') IS NOT NULL THEN
        DELETE FROM release_b.schema_version WHERE component = 'config';
    END IF;
END $$;
DROP TABLE IF EXISTS release_b.rb_secrets;
DROP TABLE IF EXISTS release_b.config_audit_log;
DROP TABLE IF EXISTS release_b.agent_configs;
DROP TABLE IF EXISTS release_b.tenant_credential_refs;
DROP TABLE IF EXISTS release_b.tenant_ai_policies;
