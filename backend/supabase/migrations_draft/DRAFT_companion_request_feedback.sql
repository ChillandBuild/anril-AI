-- DRAFT MIGRATION (DO NOT APPLY WITHOUT EXPLICIT APPROVAL)
-- Adds persistent per-request diagnostic trace feedback for Connected API requests.
-- Purely additive and reversible. Matches 252_companion_request_log.sql RLS convention
-- (RLS enabled, no anon/authenticated policies — accessed strictly through backend service role
-- with explicit tenant_id filtering).
-- The application handles this table being absent gracefully until applied (storage_pending=true).

SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.companion_request_feedback (
    id              BIGSERIAL   PRIMARY KEY,
    tenant_id       UUID        NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    request_id      BIGINT      NOT NULL REFERENCES public.companion_request_log(id) ON DELETE CASCADE,
    category        TEXT        NOT NULL CHECK (
        category IN ('Missing memory', 'Incorrect memory', 'Unexpected failure', 'Trace looks right')
    ),
    actor_user_id   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, request_id)
);

CREATE INDEX IF NOT EXISTS idx_companion_request_feedback_tenant_req
    ON public.companion_request_feedback (tenant_id, request_id);

ALTER TABLE public.companion_request_feedback ENABLE ROW LEVEL SECURITY;
