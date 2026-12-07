"""Migration 384: only the server may use app_settings, callers and phone_numbers.
They hold keys and passwords, and the database's own web address let signed-in users read them.
These tests read the SQL files only. They do not show what the live database allows."""
import re
from pathlib import Path

import pytest

MIGRATIONS = Path(__file__).resolve().parents[1] / "supabase" / "migrations"
NUMBER = 384
NAME = f"{NUMBER}_close_secret_tables"
POLICIES = {
    "app_settings": (
        "app_settings_tenant_member_select",
        "app_settings_tenant_owner_insert",
        "app_settings_tenant_owner_update",
        "app_settings_tenant_owner_delete",
    ),
    "callers": ("callers_tenant_member_select",),
    "phone_numbers": ("phone_numbers_tenant_member_select",),
}
TABLE_POLICY_PAIRS = [(table, policy) for table, names in POLICIES.items() for policy in names]


def _statements(sql: str) -> list[str]:
    """Statements only: comments stripped, whitespace collapsed, lower case."""
    without_comments = re.sub(r"--[^\n]*", " ", sql)
    return [" ".join(s.split()).lower() for s in without_comments.split(";") if s.strip()]


def _read(path: Path) -> list[str]:
    return _statements(path.read_text(encoding="utf-8"))


def _reopens(statement: str) -> bool:
    """Would this statement let a signed-in or anonymous user back into one of the tables?"""
    tables = "|".join(POLICIES)
    if re.match(r"grant\b", statement) and re.search(r"\bto\b.*\b(anon|authenticated|public)\b", statement):
        return bool(re.search(rf"\b({tables})\b|\ball tables in schema\b", statement))
    if re.search(rf"\bcreate policy\b.*\bon (public\.)?({tables})\b", statement):
        return not re.search(r"\bto service_role\b", statement)
    return False


@pytest.mark.parametrize("table", POLICIES)
def test_migration_removes_signed_in_and_anonymous_access(table):
    statements = _read(MIGRATIONS / f"{NAME}.sql")
    assert f"revoke all on table public.{table} from anon, authenticated" in statements


@pytest.mark.parametrize("table,policy", TABLE_POLICY_PAIRS)
def test_migration_drops_every_member_and_owner_rule(table, policy):
    statements = _read(MIGRATIONS / f"{NAME}.sql")
    assert f"drop policy if exists {policy} on public.{table}" in statements


def test_migration_leaves_the_server_alone_and_grants_nothing():
    statements = _read(MIGRATIONS / f"{NAME}.sql")
    assert not [s for s in statements if "service_role" in s or s.startswith("grant")]


@pytest.mark.parametrize("statement,reopens", [
    ("GRANT SELECT ON public.app_settings TO authenticated", True),
    ("GRANT SELECT ON TABLE callers TO anon, authenticated", True),
    ("GRANT ALL ON ALL TABLES IN SCHEMA public TO authenticated", True),
    ("CREATE POLICY x ON public.phone_numbers FOR SELECT USING (true)", True),
    ("CREATE POLICY x ON app_settings FOR SELECT TO authenticated USING (true)", True),
    ("CREATE POLICY x ON app_settings FOR ALL TO service_role USING (true)", False),
    ("GRANT SELECT ON public.app_settings TO service_role", False),
    ("GRANT SELECT ON public.bulk_callers TO authenticated", False),
    ("CREATE INDEX i ON callers (tenant_id)", False),
])
def test_the_reopening_detector(statement, reopens):
    assert _reopens(_statements(statement)[0]) is reopens


def test_no_later_migration_reopens_these_tables():
    later = [
        p for p in MIGRATIONS.glob("*.sql")
        if (m := re.match(r"(\d+)_", p.name)) and int(m.group(1)) > NUMBER
    ]
    offenders = [(p.name, s) for p in later for s in _read(p) if _reopens(s)]
    assert offenders == []


@pytest.mark.parametrize("table,policy", TABLE_POLICY_PAIRS)
def test_undo_recreates_each_rule(table, policy):
    statements = _read(MIGRATIONS / "undo" / f"{NAME}_undo.sql")
    assert [s for s in statements if s.startswith(f"create policy {policy} on public.{table} for ")
            and " to authenticated " in s]


def test_undo_puts_back_the_old_permissions():
    statements = _read(MIGRATIONS / "undo" / f"{NAME}_undo.sql")
    assert "grant all on table public.app_settings to anon, authenticated" in statements
    # app_settings never had TRUNCATE for these two roles; the other two tables did.
    assert "revoke truncate on table public.app_settings from anon, authenticated" in statements
    assert "grant all on table public.callers, public.phone_numbers to anon, authenticated" in statements
