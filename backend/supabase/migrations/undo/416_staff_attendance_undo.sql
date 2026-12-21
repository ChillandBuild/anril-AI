-- Undo 416: removes Staff Attendance's own tables (all their data), role and empty bucket. Nothing else of ours is touched.
DROP SCHEMA attendance CASCADE;
DROP ROLE attendance_app;
DELETE FROM storage.buckets WHERE id = 'attendance-selfies' AND NOT EXISTS (SELECT 1 FROM storage.objects WHERE bucket_id = 'attendance-selfies');
