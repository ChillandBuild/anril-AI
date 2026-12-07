-- Undo 373: drops the two columns (their values are lost: crisis locks end, code notes go).
SET LOCAL lock_timeout = '5s';
ALTER TABLE companion_messages DROP COLUMN IF EXISTS code_note;
ALTER TABLE companion_end_users DROP COLUMN IF EXISTS crisis_until;
