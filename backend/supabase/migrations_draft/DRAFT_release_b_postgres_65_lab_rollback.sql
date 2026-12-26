-- Destructive. Restore a backup before reverting a populated deployment.
DO $$
BEGIN
    IF to_regclass('release_b.schema_version') IS NOT NULL THEN
        DELETE FROM release_b.schema_version WHERE component='lab';
    END IF;
END $$;
DROP TABLE IF EXISTS release_b.lab_blind_scopes;
DROP TABLE IF EXISTS release_b.lab_erased_scopes;
DROP TABLE IF EXISTS release_b.diagnostic_records;
DROP TABLE IF EXISTS release_b.blind_review_events;
DROP TABLE IF EXISTS release_b.blind_reviews;
DROP TABLE IF EXISTS release_b.blind_items;
DROP TABLE IF EXISTS release_b.blind_batches;
