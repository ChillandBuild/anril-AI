-- ============================================================================
-- Anril Agents — memory_v3 DRAFT Schema Undo Script
-- ============================================================================
-- Reverts backend/app/companion/memory_v3/schema_draft.sql in reverse order.
-- Leaves the `vector` extension intact in case other tables depend on it.
-- VERIFICATION NOTE: Live PostgreSQL execution NOT verified locally.
-- ============================================================================

DROP TABLE IF EXISTS mv3_jobs           CASCADE;
DROP TABLE IF EXISTS mv3_cursors        CASCADE;
DROP TABLE IF EXISTS mv3_inbox_messages CASCADE;
DROP TABLE IF EXISTS mv3_tombstones     CASCADE;
DROP TABLE IF EXISTS mv3_embeddings     CASCADE;
DROP TABLE IF EXISTS mv3_records        CASCADE;
DROP TABLE IF EXISTS mv3_scope_state    CASCADE;
