"""Storage keys for knowledge uploads must be ASCII-safe, whatever the client's file name is.
A non-ASCII name (e.g. an en dash or Tamil letters) made Supabase Storage reject the upload."""
import re

from app.routes.knowledge import storage_key

KEY_PATTERN = re.compile(r"^t1/[0-9a-f-]{36}_[A-Za-z0-9._-]+$")


def test_storage_key_is_ascii():
    key = storage_key("t1", "Anril – AI chat v13 – 6 Dec 2026.txt")
    assert KEY_PATTERN.match(key), key
    assert key.endswith(".txt")


def test_storage_key_tamil_only_name():
    key = storage_key("t1", "விலை.pdf")
    assert KEY_PATTERN.match(key), key
    assert key.endswith("_file.pdf")
