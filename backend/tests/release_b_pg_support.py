"""Throwaway PostgreSQL for the Release B storage tests. Never contacts anything but its own temp cluster.

  pg_cluster      (session)  one cluster on a Unix socket in /tmp, no TCP; the schema is built once, from the
                             DRAFT_release_b_postgres_*.sql files, into a template database
  pg_target       (function) a PgTarget on a fresh database cloned from the template (dropped afterwards)
  release_b_backend          "sqlite" or "postgres". In postgres mode each Release B store built from a file path
                             (or ":memory:") is pointed at its own fresh database instead, so every existing test of a
                             store also runs against the Postgres version.

The cluster is skipped, with the reason, only when no PostgreSQL with pgvector is installed.
"""
from __future__ import annotations

import getpass
import itertools
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

DRAFT_DIR = Path(__file__).resolve().parents[1] / "supabase" / "migrations_draft"
PARTS = sorted(p for p in DRAFT_DIR.glob("DRAFT_release_b_postgres_*.sql") if not p.name.endswith("_rollback.sql"))
ROLLBACKS = [p.with_name(p.stem + "_rollback.sql") for p in reversed(PARTS)]
ENV = {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"}
SUPERUSER = "rbtest"


def find_postgres() -> tuple[Path | None, str]:
    """(bin dir, why-not). Prefers a PostgreSQL that has pgvector."""
    candidates = []
    if os.getenv("ANRIL_TEST_PG_BIN"):
        candidates.append(Path(os.environ["ANRIL_TEST_PG_BIN"]))
    candidates += [Path(f"/opt/homebrew/opt/postgresql@{v}/bin") for v in (18, 17, 16)]
    which = shutil.which("initdb")
    if which:
        candidates.append(Path(which).parent)
    seen, lacking = set(), []
    for b in candidates:
        if b in seen or not all((b / x).exists() for x in ("initdb", "pg_ctl", "psql", "pg_config")):
            continue
        seen.add(b)
        share = subprocess.run([str(b / "pg_config"), "--sharedir"], capture_output=True, text=True).stdout.strip()
        if (Path(share) / "extension" / "vector.control").exists():
            return b, ""
        lacking.append(str(b))
    if lacking:
        return None, f"PostgreSQL found at {lacking[0]} but pgvector is not installed for it (brew install pgvector)"
    return None, "PostgreSQL binaries (initdb, pg_ctl, psql) are not installed"


class PgCluster:
    def __init__(self, bin_dir: Path):
        self.bin = bin_dir
        self.root = tempfile.mkdtemp(prefix="rbpg-", dir="/tmp")
        self._counter = itertools.count(1)
        self.databases: list[str] = []
        data = os.path.join(self.root, "data")
        run = lambda *a: subprocess.run(a, check=True, capture_output=True, text=True, env=ENV)
        run(str(bin_dir / "initdb"), "-D", data, "-U", SUPERUSER, "-A", "trust", "-E", "UTF8", "--no-locale")
        opts = (f"-k {self.root} -c listen_addresses='' -c fsync=off -c synchronous_commit=off "
                "-c full_page_writes=off -c max_connections=300 -c max_prepared_transactions=0")
        started = subprocess.run([str(bin_dir / "pg_ctl"), "-D", data, "-o", opts, "-l", os.path.join(self.root, "log"),
                                  "-w", "start"], capture_output=True, text=True, env=ENV)
        if started.returncode:
            raise RuntimeError(f"throwaway Postgres did not start: {started.stderr[:300]} "
                               f"{Path(self.root, 'log').read_text()[-400:]}")
        self._data = data
        self.template = "rb_template"
        self._admin(f'CREATE DATABASE {self.template}')
        for part in PARTS:
            self.apply(self.template, part)

    def dsn(self, db: str) -> str:
        return f"host={self.root} dbname={db} user={SUPERUSER}"

    def _admin(self, sql: str) -> None:
        self.psql("postgres", "-c", sql)

    def psql(self, db: str, *args: str) -> str:
        done = subprocess.run([str(self.bin / "psql"), "-X", "-q", "-h", self.root, "-U", SUPERUSER, "-d", db,
                               "-v", "ON_ERROR_STOP=1", "-At", *args], capture_output=True, text=True, env=ENV)
        if done.returncode:
            raise RuntimeError(f"psql failed: {done.stderr.strip()[:600]}")
        return done.stdout

    def apply(self, db: str, path: Path) -> None:
        self.psql(db, "-f", str(path))

    def new_database(self) -> str:
        name = f"t{next(self._counter)}_{int(time.time()) % 100000}"
        self._admin(f'CREATE DATABASE {name} TEMPLATE {self.template}')
        self.databases.append(name)
        return name

    def drop(self, name: str) -> None:
        self._admin(f'DROP DATABASE IF EXISTS {name} WITH (FORCE)')

    def stop(self) -> None:
        subprocess.run([str(self.bin / "pg_ctl"), "-D", self._data, "stop", "-m", "immediate"], capture_output=True, env=ENV)
        shutil.rmtree(self.root, ignore_errors=True)


@pytest.fixture(scope="session")
def pg_cluster():
    bin_dir, why = find_postgres()
    if bin_dir is None:
        pytest.skip(why)
    cluster = PgCluster(bin_dir)
    try:
        yield cluster
    finally:
        from app.companion import release_b_pg
        release_b_pg.close_all()
        cluster.stop()


@pytest.fixture
def pg_target(pg_cluster):
    from app.companion import release_b_pg
    name = pg_cluster.new_database()
    target = release_b_pg.PgTarget(pg_cluster.dsn(name))
    try:
        yield target
    finally:
        release_b_pg.close_target(target)
        pg_cluster.drop(name)


# ---- run the existing store tests against Postgres ---------------------------------------------------------------
# "module:Class": the constructor arguments that may hold the file path. In postgres mode a path (or ":memory:",
# or no argument at all) becomes a PgTarget on its own fresh database. The same path inside one test reaches the
# same database, so "close it and reopen the file" tests still mean something.
STORES = {
    "app.companion.gateway.ledger:SpendingLedger": ("db_path", "path"),
    "app.companion.agent_config:AgentConfigStore": ("path",),
    "app.companion.release_b_engines.secrets:EncryptedSecretBackend": ("path",),
    "app.companion.release_b_engines.jobs:JobQueue": ("path",),
    "app.companion.release_b_engines.upkeep:UpkeepStore": ("path",),
    "app.companion.lifecycle.forgetting:ForgettingStore": ("path",),
    "app.companion.lifecycle.sharing:SharingStore": ("path",),
    "app.companion.lifecycle.runtime_router:MemoryPauseTracker": ("path",),
    "app.companion.migration.service:MigrationService": ("path",),
}


class _Databases:
    """The databases one test has opened, keyed by (store class, path); all dropped when the test ends."""

    def __init__(self, cluster: PgCluster):
        self.cluster, self.targets, self.names = cluster, {}, []

    def target(self, cls_name: str, path) -> object:
        from app.companion import release_b_pg
        key = (cls_name, str(path))
        if str(path) == ":memory:" or key not in self.targets:
            name = self.cluster.new_database()
            self.names.append(name)
            made = release_b_pg.PgTarget(self.cluster.dsn(name))
            if str(path) == ":memory:":
                return made
            self.targets[key] = made
        return self.targets[key]

    def dispose(self) -> None:
        from app.companion import release_b_pg
        release_b_pg.close_all()
        for name in self.names:
            self.cluster.drop(name)


def _swap(dbs: _Databases, cls_name: str, argnames: tuple[str, ...], args: tuple, kwargs: dict):
    from app.companion.release_b_pg import PgTarget
    pathlike = lambda v: isinstance(v, (str, os.PathLike))
    if args and (pathlike(args[0]) or args[0] is None):
        return (dbs.target(cls_name, args[0] if args[0] is not None else ":memory:"), *args[1:]), kwargs
    if not args:
        for name in argnames:
            if name in kwargs and not isinstance(kwargs[name], PgTarget):
                return args, {**kwargs, name: dbs.target(cls_name, kwargs[name])}
            if name in kwargs:
                return args, kwargs
        return (dbs.target(cls_name, ":memory:"),), kwargs
    return args, kwargs


@pytest.fixture(autouse=True)
def release_b_backend(request):
    mode = getattr(request, "param", "sqlite")
    if mode == "sqlite":
        yield "sqlite"
        return
    import importlib
    cluster = request.getfixturevalue("pg_cluster")
    dbs, patch = _Databases(cluster), pytest.MonkeyPatch()
    from app.routes import release_b_config
    # A singleton must never outlive the temporary database that backs it.
    patch.setattr(release_b_config, "_store_instance", None)
    patch.setattr(release_b_config, "_migration_service_instance", None)
    for dotted, argnames in STORES.items():
        module, cls_name = dotted.split(":")
        cls = getattr(importlib.import_module(module), cls_name)

        def wrap(original, cls_name=cls_name, argnames=argnames):
            def __init__(self, *args, **kwargs):
                a, k = _swap(dbs, cls_name, argnames, args, kwargs)
                return original(self, *a, **k)
            return __init__
        patch.setattr(cls, "__init__", wrap(cls.__init__))
    try:
        yield "postgres"
    finally:
        patch.undo()
        dbs.dispose()


# ---- real OS processes, started together, for the "two servers at once" tests --------------------------------------
def spawn_racers(code: str, n: int, *args: str, per_process: list[tuple[str, ...]] | None = None,
                 timeout: float = 120.0) -> list[tuple[int, str, str]]:
    """Start n Python processes running `code` (sys.argv[1:] = args, or per_process[i] when given). Each imports its
    modules, prints READY, then waits; once all are READY they are released at the same moment. Returns
    [(returncode, stdout, stderr)] in start order. stdout has the READY line removed."""
    import subprocess as sp
    import sys
    boot = ("import sys\nprint('READY', flush=True)\nsys.stdin.readline()\n")
    # `code` should do its imports first (cheap to hold) and its racing work after this marker:
    program = code.replace("# --- GO ---", boot, 1) if "# --- GO ---" in code else boot + code
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "PYTHONDONTWRITEBYTECODE": "1"}
    procs = [sp.Popen([sys.executable, "-c", program, *(per_process[i] if per_process else args)], stdin=sp.PIPE,
                      stdout=sp.PIPE, stderr=sp.PIPE, text=True, env=env, cwd=str(Path(__file__).resolve().parents[1]))
             for i in range(n)]
    try:
        for proc in procs:
            line = proc.stdout.readline()
            if line.strip() != "READY":
                proc.kill()
                raise RuntimeError(f"racer did not start: {line!r} {proc.stderr.read()[-800:]}")
        for proc in procs:                    # release them together
            proc.stdin.write("go\n")
            proc.stdin.flush()
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=timeout)
            results.append((proc.returncode, out, err))
        return results
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
