-- Undo 367_knowledge_sort_gate.sql. Loses: the memory of which knowledge files keep failing to sort
-- (so "Sort again" has no limit again) and every 'knowledge_sort_blocked' bell alert.
-- The backend keeps working either way: with the table gone its gate reads fail, are logged, and
-- sorting runs ungated.
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS public.knowledge_sort_failures;
ALTER TABLE public.knowledge_documents DROP COLUMN IF EXISTS source_hash;

DELETE FROM incidents WHERE type = 'knowledge_sort_blocked';
ALTER TABLE incidents DROP CONSTRAINT IF EXISTS incidents_type_check;
ALTER TABLE incidents ADD CONSTRAINT incidents_type_check CHECK (type IN (
  'quality_yellow', 'quality_red', 'failover', 'migration_sent', 'appeal_filed', 'standby_promoted',
  'warm_up_complete', 'token_invalid', 'webhook_unhealthy', 'number_recovered',
  'sms_pe_tm_proof', 'sms_credit_request',
  'companion_memory_parked', 'companion_memory_parked_dead', 'companion_memory_cleanup_gave_up',
  'companion_memory_delete_incomplete', 'companion_memory_fact_ceiling'
));
