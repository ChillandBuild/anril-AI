-- Undo 407. Removes customer files' records (the bucket objects must be emptied first in Storage).
DROP TABLE IF EXISTS record_file_media;
DROP TABLE IF EXISTS record_files;
ALTER TABLE message_templates DROP CONSTRAINT IF EXISTS message_templates_header_source_check;
ALTER TABLE message_templates DROP COLUMN IF EXISTS header_source;
DELETE FROM storage.buckets WHERE id = 'customer-files';
