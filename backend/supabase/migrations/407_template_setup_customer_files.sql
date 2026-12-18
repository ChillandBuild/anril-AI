-- 407: Set up templates (plan board 18 Dec 2026), phases 4-5: each customer's own file in a template header.
--   message_templates.header_source: which file a media header carries at send time.
--     fixed  = the one file stored on the template (header_media_url), the same for everyone (as before)
--     record = the customer's own file, attached to their lead, order or booking (record_files)
--     anril  = a file Anril makes per send (the bill picture / GST invoice PDF)
--   record_files: files attached to a lead (and optionally its order or booking). Kept in the PRIVATE bucket
--     customer-files under <tenant_id>/..., never public: invoices and tickets carry personal details.
--     delete_after: one year by default (Prem, 18 Dec 2026); a daily job removes the file and marks deleted_at.
--   record_file_media: Meta's media id for a file, per sending number. An uploaded id works only from the number
--     that uploaded it, and Meta keeps it 30 days; Anril reuses it for 29.
-- RLS on with no policies: only the backend's service key reads or writes (the routes check leads.view / leads.manage).
-- Additive. Undo: undo/407_template_setup_customer_files_undo.sql

ALTER TABLE message_templates ADD COLUMN IF NOT EXISTS header_source text NOT NULL DEFAULT 'fixed';
ALTER TABLE message_templates DROP CONSTRAINT IF EXISTS message_templates_header_source_check;
ALTER TABLE message_templates ADD CONSTRAINT message_templates_header_source_check
  CHECK (header_source IN ('fixed', 'record', 'anril'));
UPDATE message_templates SET header_source = 'anril' WHERE name IN ('anril_bill_picture', 'anril_bill_pdf');

CREATE TABLE IF NOT EXISTS record_files (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  lead_id uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
  deal_id uuid REFERENCES deals(id) ON DELETE CASCADE,
  booking_id uuid REFERENCES bookings(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('image', 'document', 'video')),
  mime_type text NOT NULL,
  size_bytes bigint NOT NULL CHECK (size_bytes > 0),
  filename text NOT NULL CHECK (length(filename) BETWEEN 1 AND 120),
  sha256 text NOT NULL CHECK (length(sha256) = 64),
  storage_path text NOT NULL UNIQUE,
  template_name text,
  source text NOT NULL DEFAULT 'upload' CHECK (source IN ('upload', 'api')),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  delete_after timestamptz NOT NULL DEFAULT now() + interval '365 days',
  deleted_at timestamptz
);
CREATE INDEX IF NOT EXISTS record_files_lead_idx ON record_files (tenant_id, lead_id, created_at DESC)
  WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS record_files_deal_idx ON record_files (tenant_id, deal_id, created_at DESC)
  WHERE deal_id IS NOT NULL AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS record_files_booking_idx ON record_files (tenant_id, booking_id, created_at DESC)
  WHERE booking_id IS NOT NULL AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS record_files_expiry_idx ON record_files (delete_after) WHERE deleted_at IS NULL;
ALTER TABLE record_files ENABLE ROW LEVEL SECURITY;  -- no policies: only the backend reads it, behind leads.view

CREATE TABLE IF NOT EXISTS record_file_media (
  file_id uuid NOT NULL REFERENCES record_files(id) ON DELETE CASCADE,
  phone_number_id text NOT NULL,
  media_id text NOT NULL,
  uploaded_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  PRIMARY KEY (file_id, phone_number_id)
);
ALTER TABLE record_file_media ENABLE ROW LEVEL SECURITY;  -- no policies: backend only

INSERT INTO storage.buckets (id, name, public) VALUES ('customer-files', 'customer-files', false)
  ON CONFLICT (id) DO NOTHING;
UPDATE storage.buckets SET public = false, file_size_limit = 52428800,
  allowed_mime_types = ARRAY['image/jpeg', 'image/png', 'application/pdf', 'video/mp4', 'video/3gpp']
  WHERE id = 'customer-files';
