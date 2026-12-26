-- ============================================================================
-- Anril Agents — memory_v3 DRAFT PostgreSQL + pgvector Schema
-- ============================================================================
-- STATUS: DRAFT ONLY (offline build plan — Workstream B)
-- LOCATION: backend/app/companion/memory_v3/schema_draft.sql
-- DO NOT place in backend/supabase/migrations/ until approved and reviewed.
-- VERIFICATION NOTE: Live PostgreSQL / pgvector execution has NOT been run
-- locally (₹0 offline build, no live DB connection). Validate DDL, vector
-- dimensions, HNSW/IVFFlat index parameters, and RLS claims on a staging
-- Supabase instance before applying.
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS vector;

-- ----------------------------------------------------------------------------
-- 1. Scope state & monotonic tombstone fence
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mv3_scope_state (
    namespace       TEXT        NOT NULL DEFAULT 'default',
    tenant_id       TEXT        NOT NULL,
    user_id         TEXT        NOT NULL,
    profile_id      TEXT        NOT NULL,
    agent_id        TEXT        NOT NULL,
    tombstone_token BIGINT      NOT NULL DEFAULT 0 CHECK (tombstone_token >= 0),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (namespace, tenant_id, user_id, profile_id, agent_id)
);

-- ----------------------------------------------------------------------------
-- 2. Versioned memory records (mirrors contracts.MemoryRecord)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mv3_records (
    id                UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    namespace         TEXT        NOT NULL DEFAULT 'default',
    tenant_id         TEXT        NOT NULL,
    user_id           TEXT        NOT NULL,
    profile_id        TEXT        NOT NULL,
    agent_id          TEXT        NOT NULL,
    conversation_id   TEXT,
    kind              TEXT        NOT NULL CHECK (kind IN (
                          'fact', 'relationship', 'preference', 'communication_rule',
                          'event', 'future_plan', 'summary', 'safety_state',
                          'app_data', 'prediction', 'birth_data'
                      )),
    value             TEXT        NOT NULL,
    source_message_id TEXT        NOT NULL CHECK (btrim(source_message_id) <> ''),
    original_language TEXT        NOT NULL DEFAULT 'en',
    observed_at       TIMESTAMPTZ NOT NULL,
    entity_id         TEXT,
    subject           TEXT,
    relationship      TEXT,
    slot              TEXT,
    evidence_ref      TEXT,
    effective_at      TIMESTAMPTZ NOT NULL,
    expires_at        TIMESTAMPTZ,
    status            TEXT        NOT NULL DEFAULT 'active' CHECK (status IN (
                          'active', 'tentative', 'superseded', 'conflicted', 'expired', 'deleted'
                      )),
    ambiguity         TEXT        NOT NULL DEFAULT 'confirmed' CHECK (ambiguity IN (
                          'confirmed', 'unknown', 'clarification_pending', 'clarification_asked'
                      )),
    provenance        TEXT        NOT NULL DEFAULT 'user_statement' CHECK (provenance IN (
                          'user_statement', 'app_data', 'ai_prediction', 'derived_summary', 'system_policy'
                      )),
    sensitivity       TEXT        NOT NULL DEFAULT 'normal' CHECK (sensitivity IN (
                          'normal', 'personal', 'restricted_safety', 'protected_birth'
                      )),
    importance        REAL        NOT NULL DEFAULT 0.5 CHECK (importance >= 0.0 AND importance <= 1.0),
    version           INTEGER     NOT NULL DEFAULT 1 CHECK (version >= 1),
    supersedes        UUID        REFERENCES mv3_records(id) ON DELETE SET NULL,
    superseded_by     UUID        REFERENCES mv3_records(id) ON DELETE SET NULL,
    tombstone_token   BIGINT      NOT NULL DEFAULT 0 CHECK (tombstone_token >= 0),
    metadata          JSONB       NOT NULL DEFAULT '{}'::jsonb,
    deleted_at        TIMESTAMPTZ,
    -- Enforce scrubbed content when deleted
    CONSTRAINT mv3_deleted_value_scrubbed CHECK (status <> 'deleted' OR value = ''),
    -- Enforce TTL on restricted safety records
    CONSTRAINT mv3_safety_requires_expiry CHECK (
        (sensitivity <> 'restricted_safety' AND kind <> 'safety_state')
        OR status = 'deleted'
        OR expires_at IS NOT NULL
    )
);

CREATE INDEX IF NOT EXISTS idx_mv3_records_scope_active
    ON mv3_records (namespace, tenant_id, user_id, profile_id, agent_id, status, observed_at DESC)
    WHERE status IN ('active', 'conflicted', 'tentative');

CREATE INDEX IF NOT EXISTS idx_mv3_records_slot_entity
    ON mv3_records (namespace, tenant_id, user_id, profile_id, agent_id, kind, slot, entity_id)
    WHERE slot IS NOT NULL AND status IN ('active', 'tentative', 'conflicted');

CREATE INDEX IF NOT EXISTS idx_mv3_records_urgent_safety
    ON mv3_records (namespace, tenant_id, user_id, profile_id, agent_id, importance DESC, observed_at DESC)
    WHERE (sensitivity = 'restricted_safety' OR kind = 'safety_state')
      AND status IN ('active', 'conflicted');

CREATE INDEX IF NOT EXISTS idx_mv3_records_expiry_sweep
    ON mv3_records (expires_at)
    WHERE expires_at IS NOT NULL AND status NOT IN ('deleted', 'expired', 'superseded');

CREATE INDEX IF NOT EXISTS idx_mv3_records_version_chain
    ON mv3_records (supersedes)
    WHERE supersedes IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_mv3_records_metadata_gin
    ON mv3_records USING GIN (metadata);

-- ----------------------------------------------------------------------------
-- 3. Scoped embeddings (pgvector; adjust dimension to match chosen embedder)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mv3_embeddings (
    record_id       UUID         PRIMARY KEY REFERENCES mv3_records(id) ON DELETE CASCADE,
    namespace       TEXT         NOT NULL DEFAULT 'default',
    tenant_id       TEXT         NOT NULL,
    user_id         TEXT         NOT NULL,
    profile_id      TEXT         NOT NULL,
    agent_id        TEXT         NOT NULL,
    model_id        TEXT         NOT NULL,
    embedding       vector(1536) NOT NULL,
    tombstone_token BIGINT       NOT NULL DEFAULT 0,
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mv3_embeddings_scope
    ON mv3_embeddings (namespace, tenant_id, user_id, profile_id, agent_id);

-- Optional HNSW index (verify pgvector >= 0.5.0 on target PostgreSQL before enabling):
-- CREATE INDEX IF NOT EXISTS idx_mv3_embeddings_hnsw
--     ON mv3_embeddings USING hnsw (embedding vector_cosine_ops);

-- ----------------------------------------------------------------------------
-- 4. Content-free tombstones audit log
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mv3_tombstones (
    id                BIGSERIAL   PRIMARY KEY,
    namespace         TEXT        NOT NULL DEFAULT 'default',
    tenant_id         TEXT        NOT NULL,
    user_id           TEXT        NOT NULL,
    profile_id        TEXT        NOT NULL,
    agent_id          TEXT        NOT NULL,
    record_id         UUID,       -- NULL indicates full-scope wipe
    tombstone_token   BIGINT      NOT NULL CHECK (tombstone_token >= 1),
    source_message_id TEXT,
    reason            TEXT        NOT NULL,
    deleted_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mv3_tombstones_scope_token
    ON mv3_tombstones (namespace, tenant_id, user_id, profile_id, agent_id, tombstone_token DESC);

CREATE INDEX IF NOT EXISTS idx_mv3_tombstones_record
    ON mv3_tombstones (record_id)
    WHERE record_id IS NOT NULL;

-- ----------------------------------------------------------------------------
-- 5. Ordered message inbox for background extraction
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mv3_inbox_messages (
    message_id      TEXT        NOT NULL,
    namespace       TEXT        NOT NULL DEFAULT 'default',
    tenant_id       TEXT        NOT NULL,
    user_id         TEXT        NOT NULL,
    profile_id      TEXT        NOT NULL,
    agent_id        TEXT        NOT NULL,
    conversation_id TEXT,
    seq             BIGINT      NOT NULL,
    role            TEXT        NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content         TEXT        NOT NULL,
    language        TEXT        NOT NULL DEFAULT 'en',
    created_at      TIMESTAMPTZ NOT NULL,
    metadata        JSONB       NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (namespace, tenant_id, user_id, profile_id, agent_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_mv3_inbox_cursor_order
    ON mv3_inbox_messages (
        namespace, tenant_id, user_id, profile_id, agent_id,
        created_at ASC, seq ASC, message_id ASC
    );

-- ----------------------------------------------------------------------------
-- 6. Persisted worker cursors
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mv3_cursors (
    namespace       TEXT        NOT NULL DEFAULT 'default',
    tenant_id       TEXT        NOT NULL,
    user_id         TEXT        NOT NULL,
    profile_id      TEXT        NOT NULL,
    agent_id        TEXT        NOT NULL,
    last_created_at TIMESTAMPTZ NOT NULL,
    last_seq        BIGINT      NOT NULL,
    last_message_id TEXT        NOT NULL,
    tombstone_token BIGINT      NOT NULL DEFAULT 0,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (namespace, tenant_id, user_id, profile_id, agent_id)
);

-- ----------------------------------------------------------------------------
-- 7. Worker jobs, retries, and concurrent idempotency locks
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mv3_jobs (
    job_id            TEXT        PRIMARY KEY,
    namespace         TEXT        NOT NULL DEFAULT 'default',
    tenant_id         TEXT        NOT NULL,
    user_id           TEXT        NOT NULL,
    profile_id        TEXT        NOT NULL,
    agent_id          TEXT        NOT NULL,
    task              TEXT        NOT NULL CHECK (task IN ('extraction', 'consolidation', 'correction', 'evaluation')),
    status            TEXT        NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'cancelled', 'failed')),
    batch_signature   TEXT,
    target_record_ids UUID[]      NOT NULL DEFAULT '{}',
    tombstone_token   BIGINT      NOT NULL DEFAULT 0,
    retries           INTEGER     NOT NULL DEFAULT 0 CHECK (retries >= 0),
    backoff_until     TIMESTAMPTZ,
    last_error        TEXT,
    metadata          JSONB       NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mv3_jobs_scope_status
    ON mv3_jobs (namespace, tenant_id, user_id, profile_id, agent_id, status, updated_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_mv3_jobs_active_batch_lock
    ON mv3_jobs (namespace, tenant_id, user_id, profile_id, agent_id, batch_signature)
    WHERE status = 'running' AND batch_signature IS NOT NULL;

-- ----------------------------------------------------------------------------
-- 8. Row-Level Security (RLS) Draft Policies
-- ----------------------------------------------------------------------------
-- Review against Anril's live Supabase JWT / service_role pattern before
-- promoting to backend/supabase/migrations/. Every table MUST isolate by
-- tenant_id (+ user/profile/agent via backend trusted scope context).

ALTER TABLE mv3_scope_state    ENABLE ROW LEVEL SECURITY;
ALTER TABLE mv3_records        ENABLE ROW LEVEL SECURITY;
ALTER TABLE mv3_embeddings     ENABLE ROW LEVEL SECURITY;
ALTER TABLE mv3_tombstones     ENABLE ROW LEVEL SECURITY;
ALTER TABLE mv3_inbox_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE mv3_cursors        ENABLE ROW LEVEL SECURITY;
ALTER TABLE mv3_jobs           ENABLE ROW LEVEL SECURITY;

CREATE POLICY mv3_scope_state_tenant_isolation ON mv3_scope_state
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE POLICY mv3_records_tenant_isolation ON mv3_records
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE POLICY mv3_embeddings_tenant_isolation ON mv3_embeddings
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE POLICY mv3_tombstones_tenant_isolation ON mv3_tombstones
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE POLICY mv3_inbox_messages_tenant_isolation ON mv3_inbox_messages
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE POLICY mv3_cursors_tenant_isolation ON mv3_cursors
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE POLICY mv3_jobs_tenant_isolation ON mv3_jobs
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
