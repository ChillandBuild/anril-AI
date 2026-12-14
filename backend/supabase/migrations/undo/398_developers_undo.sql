-- Undo 398. Every developer loses access to the Developer console.
SET LOCAL lock_timeout = '5s';
DROP TABLE IF EXISTS public.developers;
