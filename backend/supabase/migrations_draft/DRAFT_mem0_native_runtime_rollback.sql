-- ============================================================================
-- Anril AI — Phase 3B Mem0 Native Runtime Rollback (REVIEW-ONLY DRAFT)
-- ============================================================================
-- Reverts DRAFT_mem0_native_runtime.sql in clean reverse dependency order.
-- DO NOT APPLY TO ANY LIVE DATABASE WITHOUT EXPLICIT REVIEW & APPROVAL.
-- ============================================================================

-- Data loss: everything in these tables goes. Memories themselves live in Qdrant and are not touched.
BEGIN;
DROP FUNCTION IF EXISTS mem0_native_hard_delete_scope(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT);


DROP TABLE IF EXISTS mem0_spend_ledger_refs;

DROP TABLE IF EXISTS mem0_shared_preferences;

DROP TABLE IF EXISTS mem0_native_ingest_queue;

DROP TABLE IF EXISTS mem0_native_history_audit;

DROP TABLE IF EXISTS mem0_native_memories_meta;

DROP FUNCTION IF EXISTS mem0_native_scrub_history_on_delete();
DROP FUNCTION IF EXISTS mem0_native_set_updated_at();

DROP TABLE IF EXISTS mem0_native_role_tenants;
COMMIT;
