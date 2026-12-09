-- Undo 388_companion_chip_audience.sql. Run only together with reverting the backend that selects
-- companion_chips.audience (store.seed_chips fails without it, and the chips fall back to FLOOR lines).
alter table public.companion_chips drop column if exists audience;
