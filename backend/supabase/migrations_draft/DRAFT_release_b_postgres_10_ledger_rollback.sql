-- DATA LOSS: this permanently deletes every spending record, budget and unresolved charge. Turn Release B off and take a backup first.
-- Undo DRAFT_release_b_postgres_10_ledger.sql (drops only the ledger's tables). Safe to run twice.
DROP TABLE IF EXISTS release_b.budget_admin_events;
DROP TABLE IF EXISTS release_b.alert_dedup_log;
DROP TABLE IF EXISTS release_b.pending_write_queue;
DROP TABLE IF EXISTS release_b.gateway_settlement_events;
DROP TABLE IF EXISTS release_b.gateway_reservations;
DROP TABLE IF EXISTS release_b.global_budget_meta;
DROP TABLE IF EXISTS release_b.tenant_budgets;
DO $$ BEGIN
    IF to_regclass('release_b.schema_version') IS NOT NULL THEN
        DELETE FROM release_b.schema_version WHERE component = 'ledger';
    END IF;
END $$;

DROP SEQUENCE IF EXISTS release_b.gateway_reservation_owner_seq;
