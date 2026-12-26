"""Settings (AgentConfigStore) and provider-key ciphertext (EncryptedSecretBackend) in Postgres: what two servers
at once, a leaked log line, or another tenant's connection must not be able to do. Real throwaway Postgres.
The store's ordinary behaviour is covered by the existing test modules, which also run against Postgres."""
import base64
import json
import logging
import os

import psycopg
import pytest

from app.companion.agent_config import (Actor, AgentConfigStore, ClientPolicy, ConflictError, UNITS_PER_USD)
from app.companion.gateway.credentials import CredentialVault
from app.companion.release_b_engines.secrets import EncryptedSecretBackend
from app.companion.release_b_pg import PgTarget, open_db

ADMIN = Actor(user_id="admin-1", role="system_admin")
OWNER_A = Actor(user_id="owner-a", role="tenant_owner", tenant_id="tenant-a")
OWNER_B = Actor(user_id="owner-b", role="tenant_owner", tenant_id="tenant-b")


# The three things somebody must pick for an agent (no default fills them).
PICKS = {"engine": "mem0_oss", "writer_model_id": "openai/gpt-6-luna",
         "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"}


def _policy(tenant_id: str) -> ClientPolicy:
    return ClientPolicy(
        tenant_id=tenant_id,
        allowed_reply_models=("deepseek/deepseek-v4.1-flash-1214", "google/gemini-3.8-flash"),
        allowed_writer_models=("openai/gpt-6-luna", "deepseek/deepseek-v4.1-flash-1214"),
        allowed_engines=("mem0_oss",), allowed_presets=("balanced", "custom"),
        daily_limit_usd_pico=10 * UNITS_PER_USD, monthly_limit_usd_pico=100 * UNITS_PER_USD)


def _seed(store: AgentConfigStore, tenants=("tenant-a", "tenant-b")) -> None:
    owners = {"tenant-a": OWNER_A, "tenant-b": OWNER_B}
    for tenant in tenants:
        store.put_policy(_policy(tenant), ADMIN)
        store.create_agent_config(tenant, "agent-1", owners[tenant], overrides=PICKS)


_RACER = '''
import sys
from app.companion.agent_config import Actor, AgentConfigStore, ConflictError
from app.companion.release_b_pg import PgTarget
dsn, patch = sys.argv[1], sys.argv[2]
import json
store = AgentConfigStore(PgTarget(dsn))
owner = Actor(user_id="owner-" + sys.argv[3], role="tenant_owner", tenant_id="tenant-a")
# --- GO ---
try:
    store.update_agent_config("tenant-a", "agent-1", json.loads(patch), owner, expected_version=1)
    print("won")
except ConflictError as exc:
    print("conflict")
'''


def test_two_concurrent_config_edits_one_wins_and_audit_records_both(pg_target):
    from tests.release_b_pg_support import spawn_racers
    store = AgentConfigStore(pg_target)
    _seed(store, ("tenant-a",))
    patches = [{"memory_enabled": False}, {"language": "en"}]
    results = spawn_racers(_RACER, 2, per_process=[(pg_target.dsn, json.dumps(patches[i]), str(i)) for i in range(2)])
    assert [rc for rc, _, _ in results] == [0, 0], [err[-400:] for _, _, err in results]
    assert sorted(out.strip() for _, out, _ in results) == ["conflict", "won"], results
    final = store.get_agent_config_internal("tenant-a", "agent-1")
    assert final.config_version == 2                                   # exactly one edit landed; no lost update
    winner = 0 if results[0][1].strip() == "won" else 1
    for key, value in patches[winner].items():
        assert getattr(final, key) == value
    for key, value in patches[1 - winner].items():                      # the loser's change is not there
        assert getattr(final, key) != value
    events = store.list_audit_events("tenant-a", ADMIN, agent_id="agent-1")
    actions = sorted(e["action"] for e in events)
    assert actions.count("agent.config_updated") == 1, actions                       # the winner
    assert actions.count("agent.config_update_rejected_stale_version") == 1, actions  # the loser, recorded though refused
    rejected = next(e for e in events if e["action"] == "agent.config_update_rejected_stale_version")
    assert rejected["after_redacted"] == {"expected_version": 1, "current_version": 2}


def test_a_stale_edit_is_audited_on_sqlite_too(tmp_path):
    store = AgentConfigStore(tmp_path / "cfg.sqlite3")
    _seed(store, ("tenant-a",))
    store.update_agent_config("tenant-a", "agent-1", {"memory_enabled": False}, OWNER_A, expected_version=1)
    with pytest.raises(ConflictError):
        store.update_agent_config("tenant-a", "agent-1", {"memory_enabled": True}, OWNER_A, expected_version=1)
    actions = [e["action"] for e in store.list_audit_events("tenant-a", ADMIN, agent_id="agent-1")]
    assert actions.count("agent.config_update_rejected_stale_version") == 1


def test_config_survives_a_new_store_on_the_same_database(pg_target):
    first = AgentConfigStore(pg_target)
    _seed(first, ("tenant-a",))
    first.close()
    again = AgentConfigStore(pg_target)
    assert again.get_agent_config_internal("tenant-a", "agent-1").config_version == 1
    assert again.list_policy_tenants() == ["tenant-a"]


# ---- provider keys: ciphertext only ----------------------------------------------------------------------------
MARKER = "sk-or-PLAINTEXT-MARKER-7d41c9e0b5a2"


def _every_row_as_text(cluster, dsn_db: str) -> str:
    tables = cluster.psql(dsn_db, "-c", "SELECT tablename FROM pg_tables WHERE schemaname = 'release_b'").split()
    return "\n".join(cluster.psql(dsn_db, "-c", f"SELECT x::text FROM release_b.{t} x") for t in tables)


def test_secret_plaintext_never_in_rows_logs_or_errors(pg_cluster, pg_target, caplog):
    caplog.set_level(logging.DEBUG)
    key = os.urandom(32)
    store = AgentConfigStore(pg_target)
    _seed(store, ("tenant-a",))
    backend = EncryptedSecretBackend(pg_target, key)
    vault = CredentialVault(config_store=store, secret_backend=backend)
    errors: list[str] = []
    saved = vault.store_credential(tenant_id="tenant-a", owner_type="customer_byok", provider="openrouter",
                                   route_id="openrouter", plaintext_key=MARKER, workspace_tag="ws-1",
                                   isolation_verified=True, actor=ADMIN)
    ref = next(c.secret_ref for c in store.list_credential_refs_internal("tenant-a"))
    assert backend.get(ref) == MARKER                                   # the right key reads it back

    wrong = EncryptedSecretBackend(pg_target, os.urandom(32))           # wrong key: "no key", never an exception text
    assert wrong.get(ref) is None
    open_db(pg_target).execute("UPDATE rb_secrets SET ct = nonce WHERE ref = ?", (ref,))   # tampered row
    assert backend.get(ref) is None
    for attempt in (lambda: vault.store_credential(tenant_id="tenant-a", owner_type="customer_byok",
                                                   provider="openrouter", route_id="openrouter", plaintext_key=MARKER,
                                                   actor=OWNER_A),      # a non-admin may not store keys
                    lambda: store.register_credential_ref(saved, OWNER_A)):
        with pytest.raises(Exception) as caught:
            attempt()
        errors.append(str(caught.value) + repr(caught.value))
    vault.revoke_credential(tenant_id="tenant-a", cred_id=saved.id, actor=ADMIN)
    assert backend.get(ref) is None                                     # revoking deletes the ciphertext

    rows = _every_row_as_text(pg_cluster, pg_target.dsn.split("dbname=")[1].split()[0])
    hexed = MARKER.encode().hex()
    assert MARKER not in rows and hexed not in rows
    assert MARKER not in caplog.text and MARKER not in "\n".join(errors)
    assert MARKER not in repr(backend) and MARKER not in repr(store._db) and MARKER not in repr(pg_target)


def test_ciphertext_row_holds_no_plaintext_even_while_stored(pg_cluster, pg_target):
    backend = EncryptedSecretBackend(pg_target, os.urandom(32))
    backend.put("vault://tenant-a/openrouter/openrouter/abc", MARKER)
    name = pg_target.dsn.split("dbname=")[1].split()[0]
    assert MARKER not in _every_row_as_text(pg_cluster, name)
    row = open_db(pg_target).execute("SELECT tenant_id, length(ct) AS n FROM rb_secrets").fetchone()
    assert row["tenant_id"] == "tenant-a" and row["n"] > len(MARKER)    # AES-GCM adds a tag
    backend.put("vault://tenant-a/openrouter/openrouter/abc", "second")  # replacing a ref keeps one row
    assert open_db(pg_target).execute("SELECT count(*) AS n FROM rb_secrets").fetchone()["n"] == 1
    backend.delete("vault://tenant-a/openrouter/openrouter/abc")
    assert backend.get("vault://tenant-a/openrouter/openrouter/abc") is None


# ---- tenant isolation (row-level security, as the runtime role) ---------------------------------------------------
def _as_tenant(dsn: str, tenant: str | None):
    conn = psycopg.connect(dsn, autocommit=False)
    conn.execute("SET search_path TO release_b")
    conn.execute("SET ROLE release_b_runtime")
    if tenant is not None:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
    return conn


def test_a_tenant_cannot_read_or_change_another_tenants_rows(pg_target):
    store = AgentConfigStore(pg_target)
    _seed(store)
    backend = EncryptedSecretBackend(pg_target, os.urandom(32))
    vault = CredentialVault(config_store=store, secret_backend=backend)
    for tenant in ("tenant-a", "tenant-b"):
        vault.store_credential(tenant_id=tenant, owner_type="customer_byok", provider="openrouter",
                               route_id="openrouter", plaintext_key=f"sk-{tenant}-key", workspace_tag=f"ws-{tenant}",
                               isolation_verified=True, actor=ADMIN)
    tables = ("tenant_ai_policies", "tenant_credential_refs", "agent_configs", "config_audit_log", "rb_secrets")
    for table in tables:
        conn = _as_tenant(pg_target.dsn, "tenant-a")
        seen = {r[0] for r in conn.execute(f"SELECT tenant_id FROM {table}").fetchall()}
        assert seen == {"tenant-a"}, (table, seen)
        if table != "config_audit_log":                                  # the audit trail is append-only for everyone
            assert conn.execute(f"UPDATE {table} SET tenant_id = tenant_id WHERE tenant_id = 'tenant-b'").rowcount == 0
            assert conn.execute(f"DELETE FROM {table} WHERE tenant_id = 'tenant-b'").rowcount == 0
        conn.rollback()
        conn.close()
        nobody = _as_tenant(pg_target.dsn, None)                         # no tenant named: nothing is visible
        assert nobody.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        nobody.close()
    for sql in ("DELETE FROM config_audit_log", "UPDATE config_audit_log SET action = 'x'"):
        conn = _as_tenant(pg_target.dsn, "tenant-a")                      # no rewriting history
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql)
        conn.close()
    conn = _as_tenant(pg_target.dsn, "tenant-a")
    with pytest.raises(psycopg.Error) as caught:
        conn.execute("INSERT INTO agent_configs (tenant_id, agent_id, config_version, payload) "
                     "VALUES ('tenant-b', 'agent-evil', 1, '{}')")        # RLS WITH CHECK: not another tenant's row
    assert "row-level security" in str(caught.value)
    conn.close()


def test_store_transactions_are_scoped_to_their_tenant(pg_target):
    store = AgentConfigStore(pg_target)
    _seed(store)
    db = open_db(pg_target)
    with db.tx(tenant="tenant-a") as tx:
        assert {r["tenant_id"] for r in tx.execute("SELECT tenant_id FROM agent_configs").fetchall()} == {"tenant-a"}
        with pytest.raises(Exception):
            tx.execute("INSERT INTO agent_configs (tenant_id, agent_id, config_version, payload) "
                       "VALUES ('tenant-b', 'x', 1, '{}')")
