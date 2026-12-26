-- ROLLBACK FOR DRAFT_token_usage_companion_id.sql
SET LOCAL lock_timeout = '5s';

DROP INDEX IF EXISTS public.idx_tenant_token_usage_companion;

ALTER TABLE public.tenant_token_usage
    DROP COLUMN IF EXISTS companion_id;
