-- Undo DRAFT_release_b_postgres_00_core.sql. Run LAST (after every other part's rollback). Safe to run twice.
DROP FUNCTION IF EXISTS release_b.protect(REGCLASS, TEXT, TEXT);
DROP FUNCTION IF EXISTS release_b.in_scope(TEXT);
DROP FUNCTION IF EXISTS release_b.system_scope();
DROP TABLE IF EXISTS release_b.schema_version;
DROP SCHEMA IF EXISTS release_b CASCADE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'release_b_runtime') THEN
        REVOKE USAGE ON SCHEMA extensions FROM release_b_runtime;
        DROP OWNED BY release_b_runtime;
        BEGIN
            DROP ROLE release_b_runtime;
        EXCEPTION WHEN dependent_objects_still_exist THEN
            -- roles belong to the whole cluster: keep it while another database still uses it
            RAISE NOTICE 'release_b_runtime kept: another database still depends on it';
        END;
    END IF;
END $$;
