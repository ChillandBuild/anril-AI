-- Undo 354_companion_chips.sql: drop the chips table.
-- Deploy a backend that no longer reads or writes it first (without the table it only logs a warning). The rows are lost.
DROP TABLE IF EXISTS companion_chips;
