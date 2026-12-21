"""A real, empty Postgres for the attendance tests: its own database, built from the real migration file, dropped at the end.

ATTENDANCE_TEST_DATABASE_URL (or COMPANION_MEMORY_TEST_DATABASE_URL, which GitHub CI sets) must name a server on THIS
computer where we may create databases. Never the live one: any other host is refused."""
import atexit
import os
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

MIGRATION = Path(__file__).resolve().parents[2] / "supabase" / "migrations" / "416_staff_attendance.sql"
SERVER = os.environ.get("ATTENDANCE_TEST_DATABASE_URL") or os.environ.get("COMPANION_MEMORY_TEST_DATABASE_URL") or ""
_url: str | None = None


def available() -> bool:
    return urlsplit(SERVER).hostname in ("localhost", "127.0.0.1")


def _on(name: str) -> str:
    parts = urlsplit(SERVER)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", "", ""))


def start() -> str:
    """Make the database (once per process) and point the package at it. → its URL"""
    global _url
    if _url:
        return _url
    import psycopg

    from app.staff_attendance import pg
    if not available():
        raise RuntimeError("the attendance tests run only on a Postgres on this computer")
    name = f"att_test_{os.getpid()}"
    with psycopg.connect(SERVER, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {name}")
    sql = re.sub(r"\nINSERT INTO storage\.buckets[^;]*;", "", MIGRATION.read_text(encoding="utf-8"))  # Supabase only
    with psycopg.connect(_on(name)) as conn:
        conn.execute(sql)
    _url = pg.URL = _on(name)

    def drop():
        pg.close()
        with psycopg.connect(SERVER, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    atexit.register(drop)
    return _url


def empty() -> None:
    """No rows, ids from 1 again."""
    import psycopg

    from app.staff_attendance import pg
    with psycopg.connect(start(), autocommit=True) as conn:
        tables = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'attendance'").fetchall()]
        conn.execute(f"TRUNCATE {', '.join('attendance.' + t for t in tables)} RESTART IDENTITY CASCADE")
    pg._wrote()
