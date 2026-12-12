-- 397: The owner runs Anril from their own WhatsApp (app/owner_wa).
--
--   owner_wa_links     which phone may act for which business, and for which owner login
--   owner_wa_codes     the one-time code that connects a phone (only its hash is kept)
--   owner_wa_messages  what the owner and the assistant wrote; the unique Meta id means nothing runs twice
--   owner_wa_actions   each change the assistant offered: open -> running -> done / no / undone ...
--   owner_wa_alerts    alerts waiting to go to the owner's WhatsApp
-- Only adds tables. Nothing reads them until a client has the "owner_whatsapp" feature and
-- OWNER_ASSISTANT_PHONE_NUMBER_ID is set on the server.

CREATE TABLE IF NOT EXISTS public.owner_wa_links (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL,                          -- the owner's login; their role is checked on every message
  wa_id text NOT NULL CHECK (wa_id ~ '^[0-9]{7,20}$'),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'revoked')),
  awaiting jsonb,                                 -- they tapped Reply: the next typed text is for this customer
  picked_at timestamptz,                          -- a phone with several businesses acts for the last one picked
  last_inbound_at timestamptz,                    -- opens WhatsApp's 24-hour free-text window
  created_at timestamptz NOT NULL DEFAULT now(),
  confirmed_at timestamptz,
  revoked_at timestamptz
);
-- One live phone, and one phone waiting to be confirmed, per owner and business.
CREATE UNIQUE INDEX IF NOT EXISTS owner_wa_links_one_active_idx
  ON public.owner_wa_links (tenant_id, user_id) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS owner_wa_links_one_pending_idx
  ON public.owner_wa_links (tenant_id, user_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS owner_wa_links_phone_idx
  ON public.owner_wa_links (wa_id) WHERE status <> 'revoked';

CREATE TABLE IF NOT EXISTS public.owner_wa_codes (
  code_hash text PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL,
  expires_at timestamptz NOT NULL,
  used_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS owner_wa_codes_owner_idx ON public.owner_wa_codes (tenant_id, user_id);

CREATE TABLE IF NOT EXISTS public.owner_wa_messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  meta_message_id text UNIQUE,
  wa_id text NOT NULL,
  link_id uuid REFERENCES public.owner_wa_links(id) ON DELETE CASCADE,
  direction text NOT NULL CHECK (direction IN ('in', 'out')),
  kind text NOT NULL,                             -- in: text, tap, code, other; out: reply, card, chat, alert, template
  body text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS owner_wa_messages_link_idx ON public.owner_wa_messages (link_id, created_at DESC);
CREATE INDEX IF NOT EXISTS owner_wa_messages_phone_idx ON public.owner_wa_messages (wa_id, created_at DESC);
CREATE INDEX IF NOT EXISTS owner_wa_messages_age_idx ON public.owner_wa_messages (created_at);

CREATE TABLE IF NOT EXISTS public.owner_wa_actions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  link_id uuid NOT NULL REFERENCES public.owner_wa_links(id) ON DELETE CASCADE,
  user_id uuid NOT NULL,
  steps jsonb NOT NULL,                           -- [{name, params, line}], exactly what the Yes will do
  undo jsonb,                                     -- [{name, params}], filled in when it is done
  status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'running', 'done', 'failed', 'no', 'replaced', 'expired', 'undone')),
  result text,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_at timestamptz
);
CREATE INDEX IF NOT EXISTS owner_wa_actions_link_idx ON public.owner_wa_actions (link_id, created_at DESC);
CREATE INDEX IF NOT EXISTS owner_wa_actions_tenant_idx ON public.owner_wa_actions (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.owner_wa_alerts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  link_id uuid NOT NULL REFERENCES public.owner_wa_links(id) ON DELETE CASCADE,
  alert_type text NOT NULL,
  subject text NOT NULL,                          -- "lead:<id>[:<handover>]", "deal:<id>" ...: one message per subject per day
  day date NOT NULL,                              -- Indian date
  title text NOT NULL,
  body text,
  url text,
  status text NOT NULL DEFAULT 'waiting'
    CHECK (status IN ('waiting', 'sending', 'nudged', 'shown', 'skipped')),
  why text,
  tries integer NOT NULL DEFAULT 0,               -- how often WhatsApp refused it
  send_after timestamptz NOT NULL DEFAULT now(),
  created_at timestamptz NOT NULL DEFAULT now(),
  sent_at timestamptz,
  UNIQUE (link_id, subject, day)
);
CREATE INDEX IF NOT EXISTS owner_wa_alerts_due_idx
  ON public.owner_wa_alerts (send_after) WHERE status = 'waiting';
CREATE INDEX IF NOT EXISTS owner_wa_alerts_link_idx ON public.owner_wa_alerts (link_id, status);

-- A phone in these tables can change a business: only the server (service role) reads or writes them.
ALTER TABLE public.owner_wa_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.owner_wa_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.owner_wa_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.owner_wa_actions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.owner_wa_alerts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.owner_wa_links, public.owner_wa_codes, public.owner_wa_messages,
  public.owner_wa_actions, public.owner_wa_alerts FROM PUBLIC, anon, authenticated;
