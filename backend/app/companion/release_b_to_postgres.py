"""One-time copy: an existing Release B data directory (SQLite files) into the Postgres schema release_b.

    python -m app.companion.release_b_to_postgres --data-dir /path/to/release-b [--dry-run] [--dsn-env DATABASE_URL]

Offline: it only reads the SQLite files (opened read-only) and writes rows into Postgres. It makes no model,
embedding or network call. Rules:
  * Refuses unless the job queue is empty: no job still pending, leased or parked. Copy while the old server is
    stopped and its queue has drained (a half-saved exchange would otherwise be saved twice, or lost).
  * Idempotent: rows go in with ON CONFLICT DO NOTHING, so a second run changes nothing.
  * Reports, per table, how many rows the file has, how many were already in Postgres, how many it added, and
    verifies that every source row (by primary key) is now present. Any mismatch is a failure (exit code 1).
  * --dry-run changes nothing and reports what it would add.
  * Not copied: Mem0's own vector store and change history (a local folder under the data directory). Those are
    re-created from Card V1, or imported by the Release B migration screens; they are listed in the report.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

# file name -> what it holds (for the report); every table found inside is copied to the same-named table.
KNOWN_FILES = ("config.sqlite3", "ledger.sqlite3", "secrets.sqlite3", "forgetting.sqlite3", "sharing.sqlite3",
               "pause.sqlite3", "jobs.sqlite3", "upkeep.sqlite3", "migration.sqlite3")
NOT_COPIED = ("mem0",)                # folders under the data directory that are not rows to copy
UNFINISHED_JOB_STATES = ("pending", "leased", "parked")
# Postgres columns that have no SQLite counterpart: table -> {column: fn(row dict) -> value}. Add one when a
# part of the schema derives a column (e.g. a tenant taken from a reference).
DERIVED: dict[str, dict[str, object]] = {}
# Rows the schema itself puts in, and how to tell one nobody has changed: the old file's row replaces it, else a
# system-wide spending cap set in the old file would silently become "no cap".
SEEDED = {"global_budget_meta": "updated_at = 0"}
CHUNK = 500


class CopyRefused(RuntimeError):
    """The copy must not run (queue not empty, a file with no home in Postgres, schema not ready)."""


@dataclass
class TableReport:
    table: str
    source: str
    in_file: int = 0
    already: int = 0
    added: int = 0
    verified: bool = False


@dataclass
class Report:
    dry_run: bool
    tables: list[TableReport] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(t.verified for t in self.tables) if not self.dry_run else True

    def lines(self) -> list[str]:
        out = [f"{'DRY RUN: ' if self.dry_run else ''}{len(self.tables)} tables"]
        out.append(f"{'table':34} {'source':>8} {'in file':>8} {'already':>8} {'added':>7}  verified")
        for t in self.tables:
            out.append(f"{t.table:34} {t.source:>8} {t.in_file:>8} {t.already:>8} {t.added:>7}  "
                       f"{'yes' if t.verified else ('(dry run)' if self.dry_run else 'NO')}")
        out += [f"not copied: {s}" for s in self.skipped]
        return out


def _sqlite_files(data_dir: Path, config_db: Path | None, migration_db: Path | None) -> list[Path]:
    found = []
    for name in KNOWN_FILES:
        override = config_db if name == "config.sqlite3" else migration_db if name == "migration.sqlite3" else None
        path = override or data_dir / name
        if path.is_file():
            found.append(path)
    return found


def _tables(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _pg_tables(db, schema: str) -> dict[str, dict]:
    """table -> {cols: [copyable column names], identity: [names], pk: [names]} for every table in the schema."""
    out: dict[str, dict] = {}
    for r in db.execute("SELECT table_name, column_name, is_generated, is_identity FROM information_schema.columns "
                        "WHERE table_schema = ? ORDER BY table_name, ordinal_position", (schema,)).fetchall():
        t = out.setdefault(r["table_name"], {"cols": [], "identity": [], "pk": []})
        if r["is_generated"] == "ALWAYS":
            continue                                  # a computed column: Postgres fills it in
        t["cols"].append(r["column_name"])
        if r["is_identity"] == "YES":
            t["identity"].append(r["column_name"])
    for r in db.execute("SELECT c.relname AS t, a.attname AS col FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid "
                        "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey) "
                        "WHERE i.indisprimary AND c.relnamespace = ?::regnamespace "
                        "ORDER BY c.relname, array_position(i.indkey::int2[], a.attnum)", (schema,)).fetchall():
        if r["t"] in out:
            out[r["t"]]["pk"].append(r["col"])
    return out


def _copy_order(db, schema: str, names: list[str]) -> list[str]:
    """Parents before children, by the foreign keys in Postgres (others keep name order)."""
    parents = {n: set() for n in names}
    for r in db.execute("SELECT conrelid::regclass::text AS child, confrelid::regclass::text AS parent FROM pg_constraint "
                        "WHERE contype = 'f' AND connamespace = ?::regnamespace", (schema,)).fetchall():
        child, parent = (x.split(".")[-1].strip('"') for x in (r["child"], r["parent"]))
        if child in parents and parent in parents and child != parent:
            parents[child].add(parent)
    ordered: list[str] = []
    while parents:
        ready = sorted(n for n, p in parents.items() if not p - set(ordered))
        if not ready:
            raise CopyRefused("foreign keys form a cycle; cannot order the copy")
        ordered += ready
        for n in ready:
            del parents[n]
    return ordered


def _count_present(db, schema: str, table: str, pk: list[str], keys: list[tuple]) -> int:
    if not pk:
        return 0
    cols = ", ".join(f'"{c}"' for c in pk)
    found = 0
    for i in range(0, len(keys), CHUNK):
        part = keys[i:i + CHUNK]
        one = "(" + ", ".join("?" * len(pk)) + ")"
        rows = db.execute(f'SELECT COUNT(*) AS n FROM {schema}."{table}" WHERE ({cols}) IN ({", ".join([one] * len(part))})',
                          tuple(v for k in part for v in k)).fetchone()
        found += rows["n"]
    return found


def run(data_dir: Path | str, *, target, dry_run: bool = False, config_db: Path | str | None = None,
        migration_db: Path | str | None = None) -> Report:
    """Copy every table of every SQLite file into Postgres. Raises CopyRefused when it must not run."""
    from app.companion import release_b_pg
    from app.companion.release_b_bootstrap import ReleaseBStartupError
    data_dir = Path(data_dir)
    files = _sqlite_files(data_dir, Path(config_db) if config_db else None,
                          Path(migration_db) if migration_db else None)
    if not files:
        raise CopyRefused(f"no Release B SQLite files found in {data_dir}")
    try:
        db = release_b_pg.check_ready(target)
    except ReleaseBStartupError as exc:
        raise CopyRefused(f"Postgres is not ready: {exc}") from exc
    sources: dict[str, tuple[Path, sqlite3.Connection]] = {}
    try:
        for path in files:
            con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
            con.row_factory = sqlite3.Row
            for table in _tables(con):
                if table in sources:
                    raise CopyRefused(f"table {table!r} is in both {sources[table][0].name} and {path.name}")
                sources[table] = (path, con)
        if "rb_jobs" in sources:
            marks = ",".join("?" * len(UNFINISHED_JOB_STATES))
            busy = sources["rb_jobs"][1].execute(
                f"SELECT COUNT(*) FROM rb_jobs WHERE state IN ({marks})", UNFINISHED_JOB_STATES).fetchone()[0]
            if busy:
                raise CopyRefused(f"the job queue is not empty ({busy} jobs pending, leased or parked): let the old "
                                  "server finish or park them first")
        meta = _pg_tables(db, target.schema)
        missing = sorted(t for t in sources if t not in meta)
        if missing:
            raise CopyRefused(f"no Postgres table for: {', '.join(missing)}")
        report = Report(dry_run=dry_run)
        for sub in NOT_COPIED:
            if (data_dir / sub).exists():
                report.skipped.append(f"{sub}/ (Mem0's own vector store and history; re-imported, not copied)")
        known = {p.name for p in files} | set(KNOWN_FILES)
        for path in sorted(data_dir.glob("*.sqlite*")):
            if path.name not in known and not path.name.endswith(("-wal", "-shm", "-journal")):
                report.skipped.append(f"{path.name} (this tool does not know the file; read it before deleting it)")
        try:
            with db.tx() as tx:         # every table or none: a half copy would start a server with wrong totals
                for table in _copy_order(tx, target.schema, sorted(sources)):
                    report.tables.append(_copy_table(tx, target.schema, table, meta[table], sources[table], dry_run))
                if not report.ok:
                    bad = ", ".join(t.table for t in report.tables if not t.verified)
                    raise CopyRefused(f"rows of {bad} did not arrive (another row holds the same unique value); "
                                      "nothing was copied")
        except sqlite3.IntegrityError as exc:       # release_b_pg raises Postgres's own as this type
            raise CopyRefused("the files clash with rows already in Postgres; nothing was copied") from exc
        return report
    finally:
        for _path, con in {id(c): (p, c) for p, c in sources.values()}.values():
            con.close()


def _copy_table(tx, schema: str, table: str, meta: dict, source: tuple, dry_run: bool) -> TableReport:
    path, con = source
    src_cols = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
    lost = [c for c in src_cols if c not in meta["cols"]]
    if lost:
        raise CopyRefused(f"{table}: file column(s) {', '.join(lost)} have no Postgres column; nothing was copied")
    derived = DERIVED.get(table, {})
    extra = [c for c in meta["cols"] if c not in src_cols and c in derived]
    cols = src_cols + extra
    pk = meta["pk"]
    if not pk or any(c not in cols for c in pk):
        raise CopyRefused(f"{table}: no usable primary key in Postgres, so a repeat run could not be idempotent")
    rows = []
    for r in con.execute(f'SELECT {", ".join(chr(34) + c + chr(34) for c in src_cols)} FROM "{table}"'):
        row = dict(zip(src_cols, tuple(r)))
        row.update({c: derived[c](row) for c in extra})
        rows.append(row)
    keys = [tuple(row[c] for c in pk) for row in rows]
    report = TableReport(table, path.name, in_file=len(rows))
    report.already = _count_present(tx, schema, table, pk, keys)
    if dry_run:
        report.added = len(rows) - report.already
        return report
    if rows:
        sql = (f'INSERT INTO {schema}."{table}" ({", ".join(chr(34) + c + chr(34) for c in cols)}) '
               f'VALUES ({", ".join("?" * len(cols))}) ON CONFLICT ')
        if table in SEEDED:
            sql += (f'({", ".join(pk)}) DO UPDATE SET {", ".join(f"{c} = excluded.{c}" for c in cols if c not in pk)} '
                    f'WHERE {table}.{SEEDED[table]}')
        else:
            sql += "DO NOTHING"
        for i in range(0, len(rows), CHUNK):
            tx.executemany(sql, [tuple(r[c] for c in cols) for r in rows[i:i + CHUNK]])
        if report.already < len(rows):
            for col in meta["identity"]:      # new rows must not reuse a copied number
                tx.execute(f'SELECT setval(pg_get_serial_sequence(?, ?), GREATEST((SELECT COALESCE(MAX("{col}"), 0) '
                           f'FROM {schema}."{table}"), 1))', (f'{schema}."{table}"', col))
    present = _count_present(tx, schema, table, pk, keys)
    report.added = present - report.already
    report.verified = present == len(rows)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.companion.release_b_to_postgres", description=__doc__.split("\n\n")[0])
    parser.add_argument("--data-dir", required=True, help="the old ANRIL_RELEASE_B_DATA_DIR")
    parser.add_argument("--config-db", help="the old ANRIL_RELEASE_B_CONFIG_DB, if it was outside the data directory")
    parser.add_argument("--migration-db", help="the old ANRIL_RELEASE_B_MIGRATION_DB, if it was outside the data directory")
    parser.add_argument("--dsn-env", default="DATABASE_URL", help="environment variable holding the Postgres connection string")
    parser.add_argument("--dry-run", action="store_true", help="report only; change nothing")
    args = parser.parse_args(argv)
    from app.companion import release_b_pg
    dsn = os.environ.get(args.dsn_env, "").strip()
    if not dsn:
        print(f"{args.dsn_env} is not set", file=sys.stderr)
        return 2
    try:
        report = run(args.data_dir, target=release_b_pg.PgTarget(dsn), dry_run=args.dry_run,
                     config_db=args.config_db, migration_db=args.migration_db)
    except CopyRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    finally:
        release_b_pg.close_all()
    print("\n".join(report.lines()))
    if not report.ok:
        print("VERIFICATION FAILED: some rows are not in Postgres", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
