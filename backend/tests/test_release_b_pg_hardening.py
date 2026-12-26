"""Fixes from the Christmas-day database review, each proven on a real local PostgreSQL."""
import contextlib
import random
import sqlite3
import threading
import uuid

import psycopg
import pytest

from app.companion import release_b_pg as pg
from app.companion import release_b_to_postgres as copier
from app.companion.agent_config import UNITS_PER_USD
from app.companion import playground_ids
from app.companion.gateway.ledger import SpendingLedger
from app.companion.memory_v3.mem0_postgres import MEMORY_TABLE, ReleaseBPGVector, tenant_context
from app.companion.release_b_bootstrap import ReleaseBStartupError
from tests.release_b_pg_support import PARTS, ROLLBACKS

ONE = UNITS_PER_USD // 100


def reserve(ledger, key, tenant="t1", pico=ONE, **kw):
    return ledger.reserve(idempotency_key=key, tenant_id=tenant, agent_id="a1", request_id=f"r-{key}", role="reply",
                          provider="google", route_id="direct", model_id="gemini-3.8-flash",
                          funding_source="customer_byok", estimated_pico=pico, **kw)


def drop_connections(target, application_name):
    """What a database restart or a network blip does to this server's connections."""
    with psycopg.connect(target.dsn, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE application_name = %s",
                      (application_name,))


# ---- spending: a dropped connection must not stop replies until the next restart

@pytest.fixture
def ledger(pg_target):
    led = SpendingLedger(pg_target)
    led.configure_budget("t1", daily_limit_pico=50 * ONE)
    led.start_reservation_ownership()
    yield led
    led.close()


def test_a_dropped_owner_connection_heals_on_the_next_reservation(ledger, pg_target):
    before = reserve(ledger, "before")
    drop_connections(pg_target, "anril_release_b_ledger_owner")
    after = reserve(ledger, "after")
    # Both are again seen as live by every other server, and count once each.
    assert SpendingLedger(pg_target).recover_on_restart(skip_unowned=True) == []
    assert {ledger.get_reservation(r.reservation_id).state for r in (before, after)} == {"reserved"}
    assert ledger.summary("t1")["daily_committed_pico"] == 2 * ONE


def test_a_server_never_marks_its_own_live_reservation_as_orphaned(ledger, pg_target):
    held = reserve(ledger, "held")
    drop_connections(pg_target, "anril_release_b_ledger_owner")
    assert ledger.recover_on_restart(skip_unowned=True, skip_locked=True) == []
    assert ledger.get_reservation(held.reservation_id).state == "reserved"
    assert SpendingLedger(pg_target).recover_on_restart(skip_unowned=True) == []      # the periodic pass healed it


def test_a_charge_marked_during_the_outage_is_still_settled_at_its_real_cost(ledger, pg_target):
    held = reserve(ledger, "held")
    drop_connections(pg_target, "anril_release_b_ledger_owner")
    assert SpendingLedger(pg_target).recover_on_restart(skip_unowned=True) == [held.reservation_id]
    assert ledger.settle(held.reservation_id, actual_pico=ONE // 2).state == "settled"
    assert ledger.summary("t1")["daily_committed_pico"] == ONE // 2


def test_many_threads_heal_one_dropped_connection_once(ledger, pg_target):
    reserve(ledger, "first")
    drop_connections(pg_target, "anril_release_b_ledger_owner")
    failed = []

    def work(n):
        try:
            reserve(ledger, f"k{n}")
        except Exception as exc:
            failed.append(exc)
    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert failed == []
    assert ledger.summary("t1")["daily_committed_pico"] == 7 * ONE
    with psycopg.connect(pg_target.dsn) as admin:
        assert admin.execute("SELECT count(*) FROM pg_stat_activity WHERE application_name = "
                             "'anril_release_b_ledger_owner'").fetchone()[0] == 1


def test_pooled_connections_dropped_by_the_server_are_replaced_quietly(pg_target):
    db = pg.open_db(pg_target)
    assert db.execute("SELECT 1").fetchone()[0] == 1
    drop_connections(pg_target, "anril_release_b")
    assert db.execute("SELECT 1").fetchone()[0] == 1


def test_a_statement_or_a_lock_wait_cannot_hang_for_ever(pg_target):
    row = pg.open_db(pg_target).execute("SELECT current_setting('statement_timeout'), current_setting('lock_timeout')"
                                        ).fetchone()
    assert "0" not in tuple(row)


# ---- spending totals: the database's sums equal adding the rows up one by one

def by_hand(rows, tenant, day, month):
    t = dict.fromkeys(("daily_ordinary_pico", "monthly_ordinary_pico", "tenant_global_ordinary_pico",
                       "emergency_committed_pico", "credit_fallback_committed_pico", "system_global_pico",
                       "unresolved_exposure_pico", "unresolved_count", "live_unresolved_count",
                       "reserved_pico", "cached_input_tokens",
                       "upstream_byok_cost_pico", "gateway_fee_pico", "cache_cost_pico"), 0)
    for r in rows:
        held, booked = r["state"] in ("reserved", "unresolved"), r["state"] in ("settled", "overrun")
        c = r["estimated_pico"] if held else (r["actual_pico"] or 0) if booked else 0
        t["system_global_pico"] += c
        if r["tenant_id"] != tenant:
            continue
        t["credit_fallback_committed_pico"] += c * r["is_credit_fallback"]
        if booked:
            for k in ("cached_input_tokens", "upstream_byok_cost_pico", "gateway_fee_pico", "cache_cost_pico"):
                t[k] += r[k]
        if r["state"] == "reserved":
            t["reserved_pico"] += c
        if r["state"] == "unresolved":
            t["unresolved_exposure_pico"] += c
            t["unresolved_count"] += 1
            if not playground_ids.is_test_agent_id(r["agent_id"]):
                t["live_unresolved_count"] += 1
        if r["allowance_bucket"] == "emergency":
            t["emergency_committed_pico"] += c
            continue
        t["tenant_global_ordinary_pico"] += c
        t["daily_ordinary_pico"] += c * (held or r["day_key"] == day)
        t["monthly_ordinary_pico"] += c * (held or r["month_key"] == month)
    return t


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_spending_totals_match_a_row_by_row_count(backend, pg_target, tmp_path):
    led = SpendingLedger(pg_target if backend == "postgres" else tmp_path / "ledger.sqlite3")
    rnd = random.Random(25)
    ids = []
    for tenant in ("t1", "t2"):
        led.configure_budget(tenant)
        ids += [reserve(led, f"{tenant}-{n}", tenant=tenant).reservation_id for n in range(60)]
    con = led._connect()
    for rid in ids:
        state = rnd.choice(["reserved", "unresolved", "settled", "overrun", "released_unbilled"])
        con.execute("UPDATE gateway_reservations SET state=?, actual_pico=?, estimated_pico=?, allowance_bucket=?, "
                    "is_credit_fallback=?, day_key=?, month_key=?, cached_input_tokens=?, upstream_byok_cost_pico=?, "
                    "gateway_fee_pico=?, cache_cost_pico=? WHERE reservation_id=?",
                    (state, rnd.randrange(ONE) if state in ("settled", "overrun") else None, rnd.randrange(1, ONE),
                     rnd.choice(["ordinary", "emergency"]), rnd.randrange(2), rnd.choice(["2026-12-24", "2026-12-25"]),
                     rnd.choice(["2026-11", "2026-12"]), rnd.randrange(99), rnd.randrange(99), rnd.randrange(99),
                     rnd.randrange(99), rid))
    rows = [dict(zip(r.keys(), tuple(r))) for r in con.execute("SELECT * FROM gateway_reservations").fetchall()]
    for tenant in ("t1", "t2", "nobody"):
        assert led._compute_totals(con, tenant, day_key="2026-12-25", month_key="2026-12") == by_hand(
            rows, tenant, "2026-12-25", "2026-12")


# ---- start-up checks

@pytest.mark.parametrize("dsn", ["postgresql://u:pw@db.example.test:6543/postgres",
                                 "host=db.example.test port=6543 user=u password=pw dbname=postgres"])
def test_the_transaction_pooler_is_refused_before_connecting(dsn):
    with pytest.raises(ReleaseBStartupError, match="5432") as refused:
        pg.check_ready(pg.PgTarget(dsn))
    assert "pw" not in str(refused.value)


def test_a_newer_schema_than_this_server_knows_is_refused(pg_target, monkeypatch):
    monkeypatch.setitem(pg.EXPECTED_VERSIONS, "ledger", pg.EXPECTED_VERSIONS["ledger"] - 1)
    with pytest.raises(ReleaseBStartupError, match="component 'ledger'"):
        pg.check_ready(pg_target)


# ---- memory search reads one client's rows, not everyone's

def test_memory_search_uses_the_client_index_and_returns_the_same_rows(pg_target):
    db = pg.open_db(pg_target)
    with psycopg.connect(pg_target.dsn, autocommit=True) as admin:
        admin.execute("INSERT INTO release_b.mem0_vectors (id, vector, payload) SELECT gen_random_uuid(), "
                      "(SELECT array_agg(random())::extensions.vector(768) FROM generate_series(1, 768) WHERE n > 0), "
                      "jsonb_build_object('anril_tenant_id', 't' || (n % 40), 'user_id', 'u' || (n % 7), 'agent_id', 'a', "
                      "'data', 'fact ' || n, 'text_lemmatized', 'fact ' || n) FROM generate_series(1, 2000) AS n")
        admin.execute("ANALYZE release_b.mem0_vectors")
    store = ReleaseBPGVector(collection_name=MEMORY_TABLE, embedding_model_dims=768, db=db)
    seen, probe = [], [0.5] * 768

    class Explained:
        """The real cursor, asked for its plan first."""
        def __init__(self, cur):
            self._cur = cur

        def execute(self, query, params=None):
            self._cur.execute(psycopg.sql.SQL("EXPLAIN ") + query, params)
            seen.append("\n".join(r[0] for r in self._cur.fetchall()))
            return self._cur.execute(query, params)

        def __getattr__(self, name):
            return getattr(self._cur, name)

    real = store._get_cursor

    @contextlib.contextmanager
    def explained(commit=False):
        with real(commit) as cur:
            yield Explained(cur)
    store._get_cursor = explained
    filters = {"user_id": "u3", "agent_id": "a"}
    want = {f"fact {n}" for n in range(1, 2001) if n % 40 == 3 and n % 7 == 3}
    with tenant_context("t3"):
        assert {r.payload["data"] for r in store.search("", probe, top_k=100, filters=filters)} == want
        assert {r.payload["data"] for r in store.keyword_search("fact", top_k=100, filters=filters)} == want
        assert {r.payload["data"] for r in store.list(filters, top_k=100)[0]} == want
        assert {p.payload["data"] for p in store.scroll(filters, 100)[0]} == want
        assert store.count_matching(filters) == len(want)
        assert store.delete_matching({**filters, "agent_id": "nobody"}) == 0
    assert len(seen) == 6
    assert all("owner_idx" in plan for plan in seen), seen


# ---- the one-time copy of old local files

@pytest.fixture
def old_files(tmp_path):
    led = SpendingLedger(tmp_path / "ledger.sqlite3")
    led.configure_budget("t1", daily_limit_pico=50 * ONE)
    led.configure_global_cap(400 * ONE)
    first = reserve(led, "old-1")
    led.settle(first.reservation_id, actual_pico=ONE)
    return tmp_path


def test_old_files_copy_as_the_runtime_role_and_new_rows_do_not_collide(pg_target, old_files):
    assert copier.run(old_files, target=pg_target, dry_run=True).ok
    report = copier.run(old_files, target=pg_target)
    assert report.ok and sum(t.added for t in report.tables) > 0
    assert sum(t.added for t in copier.run(old_files, target=pg_target).tables) == 0       # a repeat adds nothing
    ledger = SpendingLedger(pg_target)
    assert ledger.summary("t1")["daily_committed_pico"] == ONE
    reserve(ledger, "new-1")
    assert ledger.summary("t1")["daily_committed_pico"] == 2 * ONE


def test_a_copy_that_fails_half_way_leaves_nothing_behind(pg_target, old_files, monkeypatch):
    real, done = copier._copy_table, []

    def fails_after_the_reservations(tx, schema, table, *rest):
        if "gateway_reservations" in done:
            raise ConnectionError("the connection dropped")
        done.append(table)
        return real(tx, schema, table, *rest)
    monkeypatch.setattr(copier, "_copy_table", fails_after_the_reservations)
    with pytest.raises(ConnectionError):
        copier.run(old_files, target=pg_target)
    db = pg.open_db(pg_target)
    assert "gateway_reservations" in done
    assert {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in done} == {
        t: int(t == "global_budget_meta") for t in done}                # that one row comes with the schema
    assert db.execute("SELECT global_cap_pico FROM global_budget_meta").fetchone()[0] is None


def test_the_system_wide_cap_survives_the_copy_and_a_later_one_is_kept(pg_target, old_files):
    copier.run(old_files, target=pg_target)
    cap = lambda: pg.open_db(pg_target).execute("SELECT global_cap_pico FROM global_budget_meta").fetchone()[0]
    assert cap() == 400 * ONE
    SpendingLedger(pg_target).configure_global_cap(300 * ONE)
    copier.run(old_files, target=pg_target)
    assert cap() == 300 * ONE


def test_a_row_that_cannot_arrive_undoes_the_whole_copy(pg_target, old_files):
    theirs = SpendingLedger(pg_target)
    theirs.configure_budget("t2", daily_limit_pico=50 * ONE)
    reserve(theirs, "old-1", tenant="t2")                               # the same unique key, another row
    with pytest.raises(copier.CopyRefused, match="nothing was copied"):
        copier.run(old_files, target=pg_target)
    assert pg.open_db(pg_target).execute("SELECT count(*) FROM tenant_budgets WHERE tenant_id = 't1'").fetchone()[0] == 0


def test_local_files_the_copy_does_not_know_are_named_in_the_report(pg_target, old_files):
    (old_files / "migration.sqlite3.live_import.sqlite").touch()
    assert any("live_import" in line for line in copier.run(old_files, target=pg_target, dry_run=True).skipped)


# ---- the draft applies to a database set up like the live one (read there on 25 Dec 2026)

def test_the_schema_applies_where_vector_already_lives_in_public(pg_cluster):
    """Live Supabase: the owner is not a superuser, `vector` is already installed in public (not in extensions),
    and every part must work as one transaction, so an error leaves nothing half made."""
    name = f"live_{pg_cluster.new_database()}"
    owner = f"owner_{name}"
    pg_cluster._admin(f"CREATE DATABASE {name}")
    pg_cluster.databases.append(name)
    pg_cluster.psql(name, "-c", f"""
        CREATE ROLE {owner} LOGIN NOSUPERUSER CREATEROLE CREATEDB BYPASSRLS;
        GRANT release_b_runtime TO {owner} WITH ADMIN OPTION;
        GRANT CREATE ON DATABASE {name} TO {owner};
        CREATE EXTENSION vector WITH SCHEMA public;
        CREATE SCHEMA extensions AUTHORIZATION {owner};""")
    dsn = f"host={pg_cluster.root} dbname={name} user={owner}"
    target = pg.PgTarget(dsn)
    try:
        for part in [*PARTS, PARTS[0].with_name("DRAFT_jothidar_replay.sql")]:
            with psycopg.connect(dsn) as conn:          # one transaction per part
                conn.execute(part.read_text())
        db = pg.check_ready(target)
        store = ReleaseBPGVector(collection_name=MEMORY_TABLE, embedding_model_dims=768, db=db)
        with tenant_context("t1"):
            store.insert([[0.5] * 768], [{"anril_tenant_id": "t1", "user_id": "u1", "data": "x"}], [str(uuid.uuid4())])
            assert len(store.search("x", [0.5] * 768, filters={"user_id": "u1"})) == 1
        with tenant_context("t2"):
            assert store.search("x", [0.5] * 768, filters={"user_id": "u1"}) == []
    finally:
        pg.close_target(target)
        pg_cluster.drop(name)


@pytest.fixture
def fresh_live_shaped():
    """A cluster of its own that has never seen Release B: no role, no schema. (connection string, admin psql)"""
    from tests.release_b_pg_support import PgCluster, find_postgres
    bin_dir, why = find_postgres()
    if bin_dir is None:
        pytest.skip(why)
    cluster = PgCluster(bin_dir)
    try:
        cluster.drop(cluster.template)
        cluster._admin("DROP ROLE release_b_runtime")
        cluster._admin("CREATE ROLE live_owner LOGIN NOSUPERUSER CREATEROLE CREATEDB BYPASSRLS")
        cluster._admin("CREATE DATABASE live OWNER live_owner")
        cluster.psql("live", "-c", """
            CREATE EXTENSION vector WITH SCHEMA public;
            GRANT CREATE ON SCHEMA public TO live_owner;
            CREATE SCHEMA extensions AUTHORIZATION live_owner;""")
        yield f"host={cluster.root} dbname=live user=live_owner", cluster
    finally:
        cluster.stop()


def test_apply_and_roll_back_twice_on_a_live_shaped_database_leaves_the_app_untouched(fresh_live_shaped):
    """The non-superuser owner creates the role and schema, removes both, and can start again. The app's own vector
    table, the extension and the extensions schema survive."""
    dsn, cluster = fresh_live_shaped
    replay = PARTS[0].with_name("DRAFT_jothidar_replay.sql")
    target = pg.PgTarget(dsn)
    with psycopg.connect(dsn, autocommit=True) as app:
        app.execute("CREATE TABLE public.knowledge (id int PRIMARY KEY, embedding vector(3))")
        app.execute("INSERT INTO public.knowledge VALUES (1, '[1,2,3]')")
        for _ in range(2):
            for part in [*PARTS, replay]:
                with psycopg.connect(dsn) as conn:
                    conn.execute(part.read_text())
            pg.check_ready(target)
            pg.close_target(target)
            for part in [replay.with_name("DRAFT_jothidar_replay_rollback.sql"), *ROLLBACKS]:
                with psycopg.connect(dsn) as conn:
                    conn.execute(part.read_text())
            assert app.execute("SELECT count(*) FROM pg_namespace WHERE nspname = 'release_b'").fetchone()[0] == 0
            assert app.execute("SELECT count(*) FROM pg_roles WHERE rolname = 'release_b_runtime'").fetchone()[0] == 0
            assert app.execute("SELECT count(*) FROM pg_namespace WHERE nspname = 'extensions'").fetchone()[0] == 1
            assert app.execute("SELECT id FROM public.knowledge ORDER BY embedding <-> '[1,2,3]'").fetchall() == [(1,)]
