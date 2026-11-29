-- Undo 353: remove the saved voice notes and the chat-media bucket (the files cannot be fetched again from WhatsApp after about a week).
DELETE FROM storage.objects WHERE bucket_id = 'chat-media';
DELETE FROM storage.buckets WHERE id = 'chat-media';
