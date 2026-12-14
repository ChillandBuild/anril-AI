-- 398: Who may open the Developer console (/developer).
-- One row per developer. Being a system admin does not make someone a developer, or the other way round.
-- Only adds a table. It starts empty, so nobody gets in until someone is added. Run by hand, with the real email:
--   INSERT INTO public.developers (user_id) SELECT id FROM auth.users WHERE email = 'PUT-EMAIL-HERE';
-- Undo: undo/398_developers_undo.sql
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.developers (
  user_id    uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,  -- login deleted: access gone too
  added_by   uuid REFERENCES auth.users(id) ON DELETE SET NULL,             -- who gave the access
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Only the backend (service_role) reads or writes this. Supabase gives new tables open rights, so take them away.
ALTER TABLE public.developers ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.developers FROM PUBLIC, anon, authenticated;
GRANT ALL ON TABLE public.developers TO service_role;
