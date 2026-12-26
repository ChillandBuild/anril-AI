-- Undo 405: allow 'mem0' again. Characters moved from 'mem0' to 'card' are not moved back
-- (both ran the card engine; there is nothing to restore).

SET LOCAL lock_timeout = '5s';

ALTER TABLE companions DROP CONSTRAINT IF EXISTS companions_memory_engine_check;
ALTER TABLE companions
  ADD CONSTRAINT companions_memory_engine_check CHECK (memory_engine IN ('card', 'mem0'));
