-- ============================================================================
-- Anril AI — Phase 3B Mem0 Native Runtime Storage (REVIEW-ONLY DRAFT)
-- ============================================================================
-- STATUS: REVIEW-ONLY DRAFT — DO NOT MOVE TO backend/supabase/migrations/
--         OR APPLY TO ANY LIVE DATABASE WITHOUT EXPLICIT REVIEW & APPROVAL.
-- Require a dedicated non-owner, NOBYPASSRLS role per tenant plus transaction-local app.tenant_id.
-- Grant only SELECT on the role mapping. Never grant role switching between tenants.
-- ============================================================================

-- Operator-managed role binding. Populate as the migration owner before use.
CREATE TABLE mem0_native_role_tenants (role_name NAME PRIMARY KEY, tenant_id TEXT NOT NULL CHECK (btrim(tenant_id) <> ''));
REVOKE ALL ON mem0_native_role_tenants FROM PUBLIC;
ALTER TABLE mem0_native_role_tenants ENABLE ROW LEVEL SECURITY;
CREATE POLICY mem0_native_own_binding ON mem0_native_role_tenants
    FOR SELECT USING (role_name = current_user);


-- ----------------------------------------------------------------------------
-- Helper trigger function for updated_at timestamps
-- ----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION mem0_native_set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := NOW();
    RETURN NEW;
END;
$$;

-- ----------------------------------------------------------------------------
-- 1. Sidecar metadata for native Mem0 memories
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mem0_native_memories_meta (
    id                      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    memory_id               TEXT        NOT NULL,
    environment             TEXT        NOT NULL CHECK (btrim(environment) <> ''),
    tenant_id               TEXT        NOT NULL CHECK (btrim(tenant_id) <> ''),
    client_id               TEXT        NOT NULL CHECK (btrim(client_id) <> ''),
    user_id                 TEXT        NOT NULL CHECK (btrim(user_id) <> ''),
    profile_id              TEXT        NOT NULL CHECK (btrim(profile_id) <> ''),
    agent_id                TEXT        NOT NULL CHECK (btrim(agent_id) <> ''),
    conversation_id         TEXT,
    session_id              TEXT,
    engine                  TEXT        NOT NULL DEFAULT 'mem0_native' CHECK (btrim(engine) <> ''),
    external_message_id     TEXT,
    privacy_mode            TEXT        CHECK (privacy_mode IS NULL OR privacy_mode IN ('A', 'B')),
    owner_visible           BOOLEAN     NOT NULL DEFAULT FALSE,
    classification_status   TEXT        NOT NULL DEFAULT 'disabled'
                                        CHECK (classification_status IN ('disabled', 'classified', 'unclassified', 'unknown')),
    categories              TEXT[]      NOT NULL DEFAULT '{}',
    companion_metadata      JSONB       NOT NULL DEFAULT '{}'::jsonb,
    expires_at              TIMESTAMPTZ,
    is_deleted              BOOLEAN     NOT NULL DEFAULT FALSE,
    deleted_at              TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_mem0_meta_memory_scope UNIQUE (environment, tenant_id, client_id, engine, memory_id)
);

CREATE INDEX IF NOT EXISTS idx_mem0_meta_tenant_user_scope
    ON mem0_native_memories_meta (environment, tenant_id, client_id, user_id, profile_id, agent_id, is_deleted);

CREATE INDEX IF NOT EXISTS idx_mem0_meta_conversation
    ON mem0_native_memories_meta (tenant_id, user_id, conversation_id)
    WHERE conversation_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_mem0_meta_expires
    ON mem0_native_memories_meta (expires_at)
    WHERE expires_at IS NOT NULL AND is_deleted = FALSE;

CREATE TRIGGER trg_mem0_native_memories_meta_updated_at
    BEFORE UPDATE ON mem0_native_memories_meta
    FOR EACH ROW EXECUTE FUNCTION mem0_native_set_updated_at();

ALTER TABLE mem0_native_memories_meta ENABLE ROW LEVEL SECURITY;

CREATE POLICY mem0_native_memories_meta_tenant_isolation
    ON mem0_native_memories_meta
    USING (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user));

-- ----------------------------------------------------------------------------
-- 2. Native history audit log (plaintext scrubbed on hard delete)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mem0_native_history_audit (
    id                      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    memory_id               TEXT        NOT NULL,
    environment             TEXT        NOT NULL CHECK (btrim(environment) <> ''),
    tenant_id               TEXT        NOT NULL CHECK (btrim(tenant_id) <> ''),
    client_id               TEXT        NOT NULL CHECK (btrim(client_id) <> ''),
    user_id                 TEXT        NOT NULL CHECK (btrim(user_id) <> ''),
    profile_id              TEXT        NOT NULL CHECK (btrim(profile_id) <> ''),
    agent_id                TEXT        NOT NULL CHECK (btrim(agent_id) <> ''),
    conversation_id         TEXT,
    session_id              TEXT,
    engine                  TEXT        NOT NULL DEFAULT 'mem0_native',
    event_type              TEXT        NOT NULL CHECK (event_type IN ('ADD', 'UPDATE', 'DELETE', 'EXPIRE', 'SCRUB')),
    old_text                TEXT,
    new_text                TEXT,
    actor                   TEXT        NOT NULL DEFAULT 'system',
    scrubbed_at             TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mem0_history_lookup
    ON mem0_native_history_audit (environment, tenant_id, client_id, user_id, profile_id, agent_id, memory_id);

CREATE INDEX IF NOT EXISTS idx_mem0_history_conversation
    ON mem0_native_history_audit (tenant_id, user_id, conversation_id)
    WHERE conversation_id IS NOT NULL;

CREATE TRIGGER trg_mem0_native_history_audit_updated_at
    BEFORE UPDATE ON mem0_native_history_audit
    FOR EACH ROW EXECUTE FUNCTION mem0_native_set_updated_at();

ALTER TABLE mem0_native_history_audit ENABLE ROW LEVEL SECURITY;

CREATE POLICY mem0_native_history_audit_tenant_isolation
    ON mem0_native_history_audit
    USING (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user));

-- ----------------------------------------------------------------------------
-- 3. Durable multi-worker ingest queue (idempotency INCLUDES conversation_id)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mem0_native_ingest_queue (
    id                      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    environment             TEXT        NOT NULL CHECK (btrim(environment) <> ''),
    tenant_id               TEXT        NOT NULL CHECK (btrim(tenant_id) <> ''),
    client_id               TEXT        NOT NULL CHECK (btrim(client_id) <> ''),
    user_id                 TEXT        NOT NULL CHECK (btrim(user_id) <> ''),
    profile_id              TEXT        NOT NULL CHECK (btrim(profile_id) <> ''),
    agent_id                TEXT        NOT NULL CHECK (btrim(agent_id) <> ''),
    conversation_id         TEXT,
    conversation_id_key     TEXT        GENERATED ALWAYS AS (COALESCE(conversation_id, '')) STORED,
    session_id              TEXT,
    engine                  TEXT        NOT NULL DEFAULT 'mem0_native',
    external_message_id     TEXT        NOT NULL CHECK (btrim(external_message_id) <> ''),
    payload_messages        JSONB,
    state                   TEXT        NOT NULL DEFAULT 'queued'
                                        CHECK (state IN ('queued', 'leased', 'done', 'parked', 'erased')),
    attempts                INTEGER     NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_token             TEXT,
    locked_by               TEXT,
    available_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_error              TEXT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_mem0_ingest_idempotency UNIQUE (
        environment,
        tenant_id,
        client_id,
        user_id,
        profile_id,
        agent_id,
        conversation_id_key,
        engine,
        external_message_id
    ),
    CONSTRAINT chk_mem0_ingest_erased_scrubbed CHECK (
        state <> 'erased' OR payload_messages IS NULL
    )
);

CREATE INDEX IF NOT EXISTS idx_mem0_ingest_claim
    ON mem0_native_ingest_queue (state, available_at, created_at)
    WHERE state = 'queued';

CREATE INDEX IF NOT EXISTS idx_mem0_ingest_scope
    ON mem0_native_ingest_queue (environment, tenant_id, client_id, user_id, profile_id, agent_id, conversation_id_key);

CREATE TRIGGER trg_mem0_native_ingest_queue_updated_at
    BEFORE UPDATE ON mem0_native_ingest_queue
    FOR EACH ROW EXECUTE FUNCTION mem0_native_set_updated_at();

ALTER TABLE mem0_native_ingest_queue ENABLE ROW LEVEL SECURITY;

CREATE POLICY mem0_native_ingest_queue_tenant_isolation
    ON mem0_native_ingest_queue
    USING (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user));

-- ----------------------------------------------------------------------------
-- 4. Shared explicit user preferences & boundaries (zero extra LLM calls)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mem0_shared_preferences (
    id                          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    pref_id                     TEXT        NOT NULL UNIQUE,
    environment                 TEXT        NOT NULL CHECK (btrim(environment) <> ''),
    tenant_id                   TEXT        NOT NULL CHECK (btrim(tenant_id) <> ''),
    client_id                   TEXT        NOT NULL CHECK (btrim(client_id) <> ''),
    user_id                     TEXT        NOT NULL CHECK (btrim(user_id) <> ''),
    profile_id                  TEXT        NOT NULL CHECK (btrim(profile_id) <> ''),
    agent_id                    TEXT        NOT NULL CHECK (btrim(agent_id) <> ''),
    conversation_id             TEXT,
    engine                      TEXT        NOT NULL DEFAULT 'mem0_native',
    native_memory_id            TEXT,
    rule_type                   TEXT        NOT NULL CHECK (rule_type IN ('boundary', 'preference')),
    field                       TEXT        NOT NULL,
    value                       TEXT        NOT NULL,
    directive                   TEXT        NOT NULL,
    raw_text                    TEXT        NOT NULL,
    outgoing_reminder_created   BOOLEAN     NOT NULL DEFAULT FALSE
                                            CHECK (outgoing_reminder_created = FALSE),
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mem0_shared_prefs_scope
    ON mem0_shared_preferences (environment, tenant_id, client_id, user_id, profile_id, agent_id);

CREATE INDEX IF NOT EXISTS idx_mem0_shared_prefs_memory_id
    ON mem0_shared_preferences (tenant_id, native_memory_id)
    WHERE native_memory_id IS NOT NULL;

CREATE TRIGGER trg_mem0_shared_preferences_updated_at
    BEFORE UPDATE ON mem0_shared_preferences
    FOR EACH ROW EXECUTE FUNCTION mem0_native_set_updated_at();

ALTER TABLE mem0_shared_preferences ENABLE ROW LEVEL SECURITY;

CREATE POLICY mem0_shared_preferences_tenant_isolation
    ON mem0_shared_preferences
    USING (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user));

-- ----------------------------------------------------------------------------
-- 5. Spend ledger references (no raw message text stored)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mem0_spend_ledger_refs (
    id                      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    reservation_id          TEXT        NOT NULL UNIQUE,
    environment             TEXT        NOT NULL CHECK (btrim(environment) <> ''),
    tenant_id               TEXT        NOT NULL CHECK (btrim(tenant_id) <> ''),
    client_id               TEXT        NOT NULL CHECK (btrim(client_id) <> ''),
    user_id                 TEXT        NOT NULL CHECK (btrim(user_id) <> ''),
    profile_id              TEXT        NOT NULL CHECK (btrim(profile_id) <> ''),
    agent_id                TEXT        NOT NULL CHECK (btrim(agent_id) <> ''),
    conversation_id         TEXT,
    engine                  TEXT        NOT NULL DEFAULT 'mem0_native',
    operation_kind          TEXT        NOT NULL CHECK (operation_kind IN ('llm_extract', 'embed_document', 'embed_query', 'reply')),
    model_id                TEXT        NOT NULL,
    status                  TEXT        NOT NULL CHECK (status IN ('reserved', 'settled', 'released', 'failed', 'held')),
    input_tokens            INTEGER     CHECK (input_tokens IS NULL OR input_tokens >= 0),
    output_tokens           INTEGER     CHECK (output_tokens IS NULL OR output_tokens >= 0),
    cost_inr                NUMERIC(14, 6) CHECK (cost_inr IS NULL OR cost_inr >= 0),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mem0_spend_refs_tenant_created
    ON mem0_spend_ledger_refs (tenant_id, environment, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_mem0_spend_refs_user
    ON mem0_spend_ledger_refs (tenant_id, user_id, agent_id);

CREATE TRIGGER trg_mem0_spend_ledger_refs_updated_at
    BEFORE UPDATE ON mem0_spend_ledger_refs
    FOR EACH ROW EXECUTE FUNCTION mem0_native_set_updated_at();

ALTER TABLE mem0_spend_ledger_refs ENABLE ROW LEVEL SECURITY;

CREATE POLICY mem0_spend_ledger_refs_tenant_isolation
    ON mem0_spend_ledger_refs
    USING (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true) AND tenant_id = (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user));

-- ----------------------------------------------------------------------------
-- 6. Hard-delete history scrubbing trigger & RPC draft
-- ----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION mem0_native_scrub_history_on_delete()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    UPDATE mem0_native_history_audit
       SET old_text = NULL,
           new_text = NULL,
           scrubbed_at = NOW()
     WHERE environment = OLD.environment
       AND tenant_id = OLD.tenant_id
       AND client_id = OLD.client_id
       AND user_id = OLD.user_id
       AND profile_id = OLD.profile_id
       AND agent_id = OLD.agent_id
       AND engine = OLD.engine
       AND memory_id = OLD.memory_id;

    DELETE FROM mem0_shared_preferences
     WHERE environment = OLD.environment
       AND tenant_id = OLD.tenant_id
       AND client_id = OLD.client_id
       AND user_id = OLD.user_id
       AND profile_id = OLD.profile_id
       AND agent_id = OLD.agent_id
       AND engine = OLD.engine
       AND native_memory_id = OLD.memory_id;

    RETURN OLD;
END;
$$;

CREATE TRIGGER trg_mem0_meta_scrub_on_hard_delete
    AFTER DELETE ON mem0_native_memories_meta
    FOR EACH ROW EXECUTE FUNCTION mem0_native_scrub_history_on_delete();

CREATE TRIGGER trg_mem0_meta_scrub_on_soft_delete
    AFTER UPDATE OF is_deleted ON mem0_native_memories_meta
    FOR EACH ROW
    WHEN (NEW.is_deleted = TRUE AND OLD.is_deleted = FALSE)
    EXECUTE FUNCTION mem0_native_scrub_history_on_delete();

CREATE OR REPLACE FUNCTION mem0_native_hard_delete_scope(
    p_environment   TEXT,
    p_tenant_id     TEXT,
    p_client_id     TEXT,
    p_user_id       TEXT,
    p_profile_id    TEXT DEFAULT NULL,
    p_agent_id      TEXT DEFAULT NULL,
    p_engine        TEXT DEFAULT 'mem0_native'
)
RETURNS JSONB
LANGUAGE plpgsql
AS $$
DECLARE
    v_meta_deleted   INTEGER := 0;
    v_hist_scrubbed  INTEGER := 0;
    v_queue_erased   INTEGER := 0;
    v_prefs_deleted  INTEGER := 0;
BEGIN
    IF p_tenant_id IS DISTINCT FROM current_setting('app.tenant_id', true) OR p_tenant_id IS DISTINCT FROM (SELECT b.tenant_id FROM public.mem0_native_role_tenants b WHERE b.role_name = current_user) THEN
        RAISE EXCEPTION 'Tenant boundary violation in mem0_native_hard_delete_scope';
    END IF;

    UPDATE mem0_native_history_audit
       SET old_text = NULL,
           new_text = NULL,
           scrubbed_at = NOW()
     WHERE environment = p_environment
       AND tenant_id = p_tenant_id
       AND client_id = p_client_id
       AND user_id = p_user_id
       AND engine = p_engine
       AND (p_profile_id IS NULL OR profile_id = p_profile_id)
       AND (p_agent_id IS NULL OR agent_id = p_agent_id);
    GET DIAGNOSTICS v_hist_scrubbed = ROW_COUNT;

    UPDATE mem0_native_ingest_queue
       SET state = 'erased',
           payload_messages = NULL,
           lease_token = NULL,
           locked_by = NULL,
           last_error = NULL
     WHERE environment = p_environment
       AND tenant_id = p_tenant_id
       AND client_id = p_client_id
       AND user_id = p_user_id
       AND engine = p_engine
       AND (p_profile_id IS NULL OR profile_id = p_profile_id)
       AND (p_agent_id IS NULL OR agent_id = p_agent_id);
    GET DIAGNOSTICS v_queue_erased = ROW_COUNT;

    DELETE FROM mem0_shared_preferences
     WHERE environment = p_environment
       AND tenant_id = p_tenant_id
       AND client_id = p_client_id
       AND user_id = p_user_id
       AND engine = p_engine
       AND (p_profile_id IS NULL OR profile_id = p_profile_id)
       AND (p_agent_id IS NULL OR agent_id = p_agent_id);
    GET DIAGNOSTICS v_prefs_deleted = ROW_COUNT;

    DELETE FROM mem0_native_memories_meta
     WHERE environment = p_environment
       AND tenant_id = p_tenant_id
       AND client_id = p_client_id
       AND user_id = p_user_id
       AND engine = p_engine
       AND (p_profile_id IS NULL OR profile_id = p_profile_id)
       AND (p_agent_id IS NULL OR agent_id = p_agent_id);
    GET DIAGNOSTICS v_meta_deleted = ROW_COUNT;

    RETURN jsonb_build_object(
        'meta_deleted', v_meta_deleted,
        'history_scrubbed', v_hist_scrubbed,
        'queue_erased', v_queue_erased,
        'preferences_deleted', v_prefs_deleted
    );
END;
$$;

-- Direct access is reserved for a tenant-bound runtime role. The tenant setting alone
-- cannot authenticate a caller with arbitrary SQL access.
REVOKE ALL ON mem0_native_memories_meta, mem0_native_history_audit, mem0_native_ingest_queue, mem0_shared_preferences, mem0_spend_ledger_refs FROM PUBLIC;
REVOKE ALL ON FUNCTION mem0_native_hard_delete_scope(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC;
DO $$
DECLARE r TEXT;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON mem0_native_role_tenants FROM %I', r);
      EXECUTE format('REVOKE ALL ON mem0_native_memories_meta, mem0_native_history_audit, mem0_native_ingest_queue, mem0_shared_preferences, mem0_spend_ledger_refs FROM %I', r);
      EXECUTE format('REVOKE ALL ON FUNCTION mem0_native_hard_delete_scope(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) FROM %I', r);
    END IF;
  END LOOP;
END $$;
