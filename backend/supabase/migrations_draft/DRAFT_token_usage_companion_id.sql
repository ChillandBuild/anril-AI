-- DRAFT MIGRATION (DO NOT APPLY WITHOUT EXPLICIT APPROVAL)
-- Adds optional nullable companion_id column to public.tenant_token_usage for per-agent
-- memory vs reply cost/token breakdowns (Phase 4). Purely additive and reversible.
-- IMPORTANT: public.tenant_token_usage currently has PRIMARY KEY (tenant_id, usage_date, purpose,
-- provider, model) and RPCs increment_token_usage / add_token_usage_batch do not accept companion_id
-- yet. Per-agent row splitting requires a follow-up PK + RPC migration after approval.
-- Application remains fully compatible before this migration is applied.

SET LOCAL lock_timeout = '5s';

ALTER TABLE public.tenant_token_usage
    ADD COLUMN IF NOT EXISTS companion_id TEXT;

CREATE INDEX IF NOT EXISTS idx_tenant_token_usage_companion
    ON public.tenant_token_usage (tenant_id, companion_id, usage_date DESC)
    WHERE companion_id IS NOT NULL;
