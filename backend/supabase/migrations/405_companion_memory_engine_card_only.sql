-- 405: remove the 'mem0' memory engine. It was never built (memory_mem0.py never existed);
-- provider_for() always returned the card engine, so a character set to 'mem0' already ran on 'card'.
-- Step 1 moves those characters to 'card' (no change in behaviour), step 2 lets only 'card' in.
-- Safe under the code deployed before it: that code accepts 'card'.

SET LOCAL lock_timeout = '5s';

UPDATE companions SET memory_engine = 'card' WHERE memory_engine = 'mem0';

ALTER TABLE companions DROP CONSTRAINT IF EXISTS companions_memory_engine_check;
ALTER TABLE companions
  ADD CONSTRAINT companions_memory_engine_check CHECK (memory_engine IN ('card'));
