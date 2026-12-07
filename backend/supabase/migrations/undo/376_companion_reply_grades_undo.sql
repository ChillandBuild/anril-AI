-- Undo 376: drops the grades table (nightly grades are lost).
SET LOCAL lock_timeout = '5s';
DROP TABLE IF EXISTS companion_reply_grades;
