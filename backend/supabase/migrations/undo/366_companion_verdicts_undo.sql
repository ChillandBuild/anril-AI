-- Undo 366_companion_verdicts.sql. Deploy the backend without companion/verdicts.py first (or accept the
-- warnings it logs: without the table, replies run as before).
DROP TABLE IF EXISTS companion_verdicts;
