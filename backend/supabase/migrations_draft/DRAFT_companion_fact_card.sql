-- Review only: not applied. Apply to the live database only with Prem's approval.
-- companions.fact_card: the customer card (married, children, work, city, from chat) for any character, set by
-- its business on the dashboard (Memory tab). Off by default, so every existing character is unchanged.
-- Chart-guard characters (Jothidar) keep the card through chart_guard and need no change here.
-- Example: a tuition centre's helper with fact_card on hears "En paiyan 8th padikkiraan" once and remembers
-- children=has_children in later chats (while its memory is on).
ALTER TABLE public.companions ADD COLUMN IF NOT EXISTS fact_card boolean NOT NULL DEFAULT false;
