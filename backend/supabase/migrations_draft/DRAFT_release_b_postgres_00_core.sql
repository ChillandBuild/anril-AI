-- ============================================================================
-- Anril AI — Release B in Postgres, part 00: schema, runtime role, row-level-security helpers.
-- ============================================================================
-- STATUS: REVIEW-ONLY DRAFT. Do NOT move to backend/supabase/migrations/ or apply to a live database
--         without review and approval. A human applies the parts in file-name order:
--           DRAFT_release_b_postgres_00_core.sql  ... _60_mem0.sql
--         and undoes them in the reverse order with the matching *_rollback.sql files.
--
-- Replaces the earlier per-store drafts (DRAFT_release_b_ledger.sql, DRAFT_release_b_config.sql): one schema
-- ("release_b"), one runtime role, one RLS rule, so there is a single design to review.
--
-- Rules every part follows:
--   * Tables live in schema release_b. Column names and types follow the SQLite tables they replace
--     (epoch seconds as DOUBLE PRECISION, counters and money in picodollars as BIGINT, flags as SMALLINT),
--     so the stores' SQL stays the same.
--   * The server connects as its normal login and runs SET ROLE release_b_runtime: a non-owner, NOBYPASSRLS role.
--   * Every table has row-level security. Policy: the row's tenant_id equals the transaction-local setting
--     app.tenant_id, or the transaction is in "system" scope (app.scope = 'system'). Tables with no tenant are
--     system-scope only.
--   * Nothing is granted to PUBLIC, anon, authenticated or service_role.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS release_b;
CREATE SCHEMA IF NOT EXISTS extensions;
REVOKE ALL ON SCHEMA release_b FROM PUBLIC;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'release_b_runtime') THEN
        CREATE ROLE release_b_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
    END IF;
END $$;

-- The login the server uses must be allowed to SET ROLE to it (and to nothing wider).
GRANT release_b_runtime TO CURRENT_USER;
GRANT USAGE ON SCHEMA release_b TO release_b_runtime;
GRANT USAGE ON SCHEMA extensions TO release_b_runtime;

CREATE TABLE IF NOT EXISTS release_b.schema_version (
    component   TEXT        PRIMARY KEY CHECK (btrim(component) <> ''),
    version     INTEGER     NOT NULL CHECK (version >= 1),
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
GRANT SELECT ON release_b.schema_version TO release_b_runtime;

-- True when this transaction may see/write rows of `row_tenant`.
CREATE OR REPLACE FUNCTION release_b.in_scope(row_tenant TEXT) RETURNS BOOLEAN
LANGUAGE sql STABLE AS $$
    SELECT current_setting('app.scope', true) = 'system'
        OR (row_tenant IS NOT NULL
            AND coalesce(current_setting('app.tenant_id', true), '') <> ''
            AND row_tenant = current_setting('app.tenant_id', true))
$$;

CREATE OR REPLACE FUNCTION release_b.system_scope() RETURNS BOOLEAN
LANGUAGE sql STABLE AS $$ SELECT current_setting('app.scope', true) = 'system' $$;

GRANT EXECUTE ON FUNCTION release_b.in_scope(TEXT), release_b.system_scope() TO release_b_runtime;

-- protect('release_b.some_table', 'tenant_id')  -> RLS on, runtime role gets DML, policy by that column.
-- protect('release_b.some_table', NULL)         -> RLS on, system scope only (no tenant column).
CREATE OR REPLACE FUNCTION release_b.protect(tbl REGCLASS, tenant_col TEXT, grants TEXT DEFAULT 'SELECT, INSERT, UPDATE, DELETE')
RETURNS VOID LANGUAGE plpgsql AS $$
DECLARE
    cond TEXT := CASE WHEN tenant_col IS NULL THEN 'release_b.system_scope()'
                      ELSE format('release_b.in_scope(%I)', tenant_col) END;
    numbering TEXT;
BEGIN
    EXECUTE format('REVOKE ALL ON %s FROM PUBLIC', tbl);
    EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('DROP POLICY IF EXISTS release_b_scope ON %s', tbl);
    EXECUTE format('CREATE POLICY release_b_scope ON %s FOR ALL TO release_b_runtime USING (%s) WITH CHECK (%s)',
                   tbl, cond, cond);
    EXECUTE format('GRANT %s ON %s TO release_b_runtime', grants, tbl);
    -- The one-time copy of old files moves each row counter past the numbers it copied (setval needs UPDATE).
    FOR numbering IN SELECT pg_get_serial_sequence(tbl::text, attname) FROM pg_attribute
                     WHERE attrelid = tbl AND attidentity <> '' AND NOT attisdropped LOOP
        EXECUTE format('GRANT USAGE, UPDATE ON SEQUENCE %s TO release_b_runtime', numbering);
    END LOOP;
END $$;

INSERT INTO release_b.schema_version (component, version) VALUES ('core', 1)
    ON CONFLICT (component) DO UPDATE SET version = EXCLUDED.version, applied_at = NOW();
