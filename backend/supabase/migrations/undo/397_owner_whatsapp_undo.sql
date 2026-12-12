-- Undo 397. Every connected phone, waiting alert and saved change is lost; owners connect again.
SET LOCAL lock_timeout = '5s';
DROP TABLE IF EXISTS public.owner_wa_alerts;
DROP TABLE IF EXISTS public.owner_wa_actions;
DROP TABLE IF EXISTS public.owner_wa_messages;
DROP TABLE IF EXISTS public.owner_wa_codes;
DROP TABLE IF EXISTS public.owner_wa_links;
