-- Review-only offline rehearsal journal. Apply only to a throwaway Release B database.

CREATE TABLE release_b.jothidar_replay (
    singleton SMALLINT PRIMARY KEY CHECK (singleton = 1),
    tenant_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    content_key_check TEXT NOT NULL CHECK (length(content_key_check) = 64),
    paused SMALLINT NOT NULL DEFAULT 0 CHECK (paused IN (0, 1)),
    active_exchange TEXT,
    carried_microinr BIGINT NOT NULL DEFAULT 0 CHECK (carried_microinr >= 0),
    UNIQUE (tenant_id, agent_id)
);

CREATE TABLE release_b.jothidar_replay_exchanges (
    tenant_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    exchange_id TEXT NOT NULL,
    person_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    local_timezone TEXT NOT NULL,
    content_binding TEXT NOT NULL CHECK (length(content_binding) = 64),
    prewrite_binding TEXT CHECK (length(prewrite_binding) = 64),
    attempt BIGINT NOT NULL DEFAULT 1 CHECK (attempt > 0),
    source_sequence BIGINT NOT NULL CHECK (source_sequence >= 0),
    state TEXT NOT NULL CHECK (state IN ('active', 'done', 'interrupted', 'retryable')),
    outcome TEXT CHECK (outcome IN ('stored', 'nothing_to_store', 'reconciled')),
    verification_ref UUID,
    PRIMARY KEY (tenant_id, agent_id, exchange_id),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES release_b.jothidar_replay (tenant_id, agent_id)
);

CREATE TABLE release_b.jothidar_replay_charges (
    tenant_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    exchange_id TEXT NOT NULL,
    call_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('writer', 'embedding')),
    model_id TEXT NOT NULL,
    reserved_microinr BIGINT NOT NULL CHECK (reserved_microinr > 0),
    actual_microinr BIGINT CHECK (actual_microinr >= 0),
    receipt_id UUID UNIQUE,
    CHECK ((actual_microinr IS NULL) = (receipt_id IS NULL)),
    PRIMARY KEY (tenant_id, agent_id, call_id),
    FOREIGN KEY (tenant_id, agent_id, exchange_id)
        REFERENCES release_b.jothidar_replay_exchanges (tenant_id, agent_id, exchange_id)
);

SELECT release_b.protect(t, 'tenant_id') FROM unnest(ARRAY[
    'release_b.jothidar_replay',
    'release_b.jothidar_replay_exchanges',
    'release_b.jothidar_replay_charges'
]::regclass[]) AS t;
