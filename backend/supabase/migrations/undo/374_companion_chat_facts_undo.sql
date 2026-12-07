-- Undo 374: drops the column (saved life facts are lost).
SET LOCAL lock_timeout = '5s';
ALTER TABLE companion_end_users DROP COLUMN IF EXISTS chat_facts;
