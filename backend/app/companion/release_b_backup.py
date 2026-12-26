"""Coordinated backup, verification and restore of the Release B on-disk state.

``backup`` copies every SQLite file with sqlite3's online backup API (WAL state included) and every other
file as-is, writes a hashed manifest, and fails as a whole if anything cannot be captured. ``restore``
verifies first, keeps every forget marker it can find, and never deletes what it replaces (it is moved
aside). ``replay_forgetting`` then deletes from the engine whatever those markers cover, so a memory
forgotten after the backup was taken does not come back. Run it before any chat or worker is served.

Embedded (local) Mem0: the engine must be closed; its file lock is taken for the whole copy.
Remote (production) Mem0: this module makes no network calls. Pass ``qdrant``, a callable that receives an
empty folder and puts the snapshot file(s) of the Release B collection AND its ``_entities`` collection in
it (for backup), or that receives the backed-up folder and loads it (for restore). ``history.db`` and the
other files are consistent one by one, not with each other or with Qdrant: stop writes for an exact copy.

Never in a backup: the secret-encryption key and the migration snapshot key (environment only).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.companion.lifecycle.forgetting import hash_content, hash_ref
from app.companion.release_b_engines.contract import Owner

try:
    import fcntl
except ImportError:  # pragma: no cover - POSIX only, like the engine's own lock
    fcntl = None

MANIFEST = "manifest.json"
VERSION = 1
REQUIRED_STORES = ("ledger.sqlite3", "secrets.sqlite3", "sharing.sqlite3", "pause.sqlite3", 
                   "jobs.sqlite3", "forgetting.sqlite3")
MIGRATION_SUFFIXES = ("", ".namespaces.sqlite", ".cutover.sqlite", ".live_import.sqlite")
ENGINE_LOCK = ".anril_mem0_native.lock"
_MAGIC = b"SQLite format 3\x00"
_SIDECARS = ("-wal", "-shm", "-journal")
_DB_NAMES = (".sqlite3", ".sqlite", ".db")


class BackupError(RuntimeError):
    pass


class RestoreError(BackupError):
    pass


# --- small file helpers ---------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_sqlite(path: Path) -> bool:
    with open(path, "rb") as fh:
        return fh.read(len(_MAGIC)) == _MAGIC


def _private_dir(path: Path) -> None:
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for folder in reversed(missing):
        folder.mkdir(mode=0o700, exist_ok=True)
        folder.chmod(0o700)


def _copy_one(source: Path, target: Path) -> None:
    """One file, private, by the SQLite online backup API when it is a database."""
    if source.is_symlink() or not source.is_file():
        raise BackupError(f"{source} is not a regular file")
    _private_dir(target.parent)
    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    if _is_sqlite(source):
        with contextlib.closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as src, \
                contextlib.closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise BackupError(f"{source} is damaged (quick_check)")
    elif source.name.endswith(_DB_NAMES) and source.stat().st_size:
        raise BackupError(f"{source} should be a SQLite database and is not")
    else:
        shutil.copyfile(source, target)
    target.chmod(0o600)


def _walk(root: Path) -> tuple[list[Path], list[Path], list[Path]]:
    """(files, folders, skipped) under root. Anything that is not a plain file or folder fails."""
    files, dirs, skipped = [], [], []

    def fail(exc: OSError):
        raise BackupError(f"Cannot read {exc.filename}: {exc.strerror}")
    for base, subdirs, names in os.walk(root, onerror=fail):
        for name in subdirs + names:
            path = Path(base) / name
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise BackupError(f"{path} is not a regular file or folder")
            if path.is_dir():
                dirs.append(path)
            elif name.endswith(_SIDECARS) or name.endswith(".lock"):
                skipped.append(path)   # covered by the backup API, or only a process lock
            else:
                files.append(path)
    return sorted(files), sorted(dirs), sorted(skipped)


@contextlib.contextmanager
def _engine_closed(folders: list[Path], error: type[BackupError]):
    """Hold each engine folder's lock, so no server can be writing it (or start) meanwhile."""
    held = []
    try:
        for folder in folders:
            if not (folder / ENGINE_LOCK).is_file():
                continue
            if fcntl is None:
                raise error("This platform cannot check whether the memory engine is open")
            fh = open(folder / ENGINE_LOCK, "r+")
            held.append(fh)
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise error(f"The memory engine in {folder} is open; stop the server first") from None
        yield
    finally:
        for fh in held:
            fh.close()


def _inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def _paths(data_dir, config_db, migration_db) -> tuple[Path, Path, Path]:
    data = Path(data_dir)
    return data, Path(config_db or data / "config.sqlite3"), Path(migration_db or data / "migration.sqlite3")


# --- backup ----------------------------------------------------------------------------------------

def backup(dest_dir, *, data_dir, config_db=None, migration_db=None, mem0_history_root=None,
           qdrant: Callable[[Path], Any] | None = None) -> dict:
    data, config, migration = _paths(data_dir, config_db, migration_db)
    dest = Path(dest_dir)
    history = Path(mem0_history_root) / "release_b" if mem0_history_root else None
    if not data.is_dir():
        raise BackupError(f"{data} is not a folder")
    if _inside(dest, data) or (history is not None and history.exists() and _inside(dest, history)):
        raise BackupError("The backup destination is inside the data being backed up")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise BackupError(f"{dest} already holds something")
    if history is not None and qdrant is None:
        raise BackupError("Remote Mem0 storage needs a Qdrant snapshot callable, or vectors would be missing")
    if qdrant is not None and history is None:
        raise BackupError("A Qdrant snapshot also needs mem0_history_root, or history.db would be missing")
    if migration_db is not None and not migration.is_file():
        raise BackupError(f"The migration journal {migration} is missing")

    required = [data / name for name in REQUIRED_STORES] + [config]
    if qdrant is None:
        required.append(data / "mem0" / "history.db")
    for path in required:
        if not path.is_file() or not _is_sqlite(path):
            raise BackupError(f"Required store {path} is missing or is not a SQLite database")
    if qdrant is None and not (data / "mem0" / "qdrant").is_dir():
        raise BackupError("No embedded Qdrant folder; for remote storage pass mem0_history_root and qdrant")

    partial = dest.parent / f".{dest.name}.partial-{os.getpid()}"
    locks = [data / "mem0"] if qdrant is None else []
    with _engine_closed(locks, BackupError):
        try:
            _private_dir(partial)
            manifest = _capture(partial, data, config, migration, history, qdrant)
            verify(partial)   # a backup that would be refused at restore time fails now
            if dest.exists():
                dest.rmdir()
            os.rename(partial, dest)
        except BackupError:
            raise
        except Exception as exc:
            raise BackupError(f"Backup failed: {type(exc).__name__}: {exc}") from exc
        finally:
            shutil.rmtree(partial, ignore_errors=True)
    return manifest


def _capture(out: Path, data: Path, config: Path, migration: Path, history: Path | None, qdrant) -> dict:
    files, dirs, skipped = _walk(data)
    jobs: list[tuple[Path, str]] = [(f, f"data/{f.relative_to(data).as_posix()}") for f in files]
    external = {"config": not _inside(config, data), "migration": not _inside(migration, data),
                "history": history is not None and not _inside(history, data)}
    if external["config"]:
        jobs.append((config, "config/config.sqlite3"))
    if external["migration"]:
        for suffix in MIGRATION_SUFFIXES:
            source = migration.with_name(migration.name + suffix)
            if source.exists():
                jobs.append((source, f"migration/journal{suffix}"))
    folders = [f"data/{d.relative_to(data).as_posix()}" for d in dirs]
    if history is not None:
        if not list(history.glob("*/history.db")):
            raise BackupError(f"No history.db under {history}")
        if external["history"]:
            h_files, h_dirs, h_skipped = _walk(history)
            jobs += [(f, f"history/{f.relative_to(history).as_posix()}") for f in h_files]
            folders += [f"history/{d.relative_to(history).as_posix()}" for d in h_dirs]
            skipped += h_skipped
    # Forget markers last: they are then at least as new as every memory copied before them.
    jobs.sort(key=lambda j: j[0].name == "forgetting.sqlite3")

    if qdrant is not None:
        _private_dir(out / "qdrant")
        qdrant(out / "qdrant")
        snapshots = _walk(out / "qdrant")[0]
        if not snapshots or any(not f.stat().st_size for f in snapshots):
            raise BackupError("The Qdrant snapshot callable produced no usable snapshot")
        for snapshot in snapshots:
            snapshot.chmod(0o600)
    for source, rel in jobs:
        _copy_one(source, out / rel)

    listed = _walk(out)[0]
    manifest = {
        "version": VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
        "qdrant": "remote" if qdrant is not None else "embedded", "external": external,
        "files": {f.relative_to(out).as_posix(): {"sha256": _sha256(f), "size": f.stat().st_size} for f in listed},
        "dirs": folders, "skipped": [str(p) for p in skipped],
    }
    target = out / MANIFEST
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        json.dump(manifest, fh, indent=2, sort_keys=True)
    return manifest


# --- verify ----------------------------------------------------------------------------------------

def verify(backup_dir) -> dict:
    """Re-hash everything. Any changed, missing or extra file fails."""
    root = Path(backup_dir)
    try:
        manifest = json.loads((root / MANIFEST).read_text())
        listed, version = dict(manifest["files"]), manifest["version"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BackupError(f"No readable manifest in {root}: {type(exc).__name__}") from exc
    if version != VERSION:
        raise BackupError(f"Unknown backup version {version!r}")
    files, _dirs, skipped = _walk(root)
    present = {f.relative_to(root).as_posix() for f in files + skipped} - {MANIFEST}
    for rel in [*listed, *manifest.get("dirs", [])]:
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise BackupError(f"Unsafe path in manifest: {rel}")
    if present != set(listed):
        raise BackupError(f"Backup files differ from the manifest: missing {sorted(set(listed) - present)}, "
                          f"extra {sorted(present - set(listed))}")
    for rel, expected in listed.items():
        path = root / rel
        if path.stat().st_size != expected["size"] or _sha256(path) != expected["sha256"]:
            raise BackupError(f"{rel} does not match the manifest")
    return manifest


# --- forget markers --------------------------------------------------------------------------------

def _read_markers(path: Path) -> list[dict]:
    if not path.is_file() or not _is_sqlite(path):
        raise RestoreError(f"Forgetting store {path} is missing or is not a SQLite database")
    with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as con:
        con.row_factory = sqlite3.Row
        return [dict(row) for row in con.execute("SELECT * FROM deletion_markers")]


def _add_markers(conn: sqlite3.Connection, markers: list[dict]) -> int:
    """Union by marker_id: a marker is never removed or overwritten."""
    from app.companion.lifecycle.forgetting import ensure_marker_agent_id
    ensure_marker_agent_id(conn)
    added = 0
    for marker in markers:
        columns = ", ".join(marker)
        if not all(c.isidentifier() for c in marker):
            raise RestoreError("Unexpected column name in a forgetting store")
        cur = conn.execute(f"INSERT OR IGNORE INTO deletion_markers ({columns}) "
                           f"VALUES ({', '.join('?' * len(marker))})", list(marker.values()))
        added += cur.rowcount
    return added


# --- restore ---------------------------------------------------------------------------------------

def _occupied(path: Path) -> bool:
    if path.is_dir():
        return any(path.iterdir())
    return any(Path(f"{path}{s}").exists() or Path(f"{path}{s}").is_symlink() for s in ("", *_SIDECARS))


def _stage_tree(backup_root: Path, manifest: dict, prefix: str, stage: Path) -> None:
    _private_dir(stage)
    for rel in manifest["dirs"]:
        if rel.startswith(prefix):
            _private_dir(stage / rel[len(prefix):])
    for rel, expected in manifest["files"].items():
        if rel.startswith(prefix):
            _stage_file(backup_root / rel, stage / rel[len(prefix):], expected)


def _stage_file(source: Path, target: Path, expected: dict) -> None:
    _private_dir(target.parent)
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out, \
            open(source, "rb") as src:
        shutil.copyfileobj(src, out)
        out.flush()
        os.fsync(out.fileno())
    if _sha256(target) != expected["sha256"]:
        raise RestoreError(f"{source} changed while it was being restored")


def restore(backup_dir, *, data_dir, config_db=None, migration_db=None, mem0_history_root=None,
            qdrant: Callable[[Path], Any] | None = None, newer_forgetting_db=None, force: bool = False) -> dict:
    """Put a verified backup in place. Replaced files are moved aside, never deleted.

    Forget markers from the target's own forgetting store and from ``newer_forgetting_db`` are added to the
    restored one. Then start the services and call ``replay_forgetting`` before serving anyone.
    Each folder or file is swapped atomically and a failure undoes the swaps already made (a killed process
    can still leave a mix). The Qdrant loader runs last; if it fails, check Qdrant before serving.
    """
    root = Path(backup_dir)
    try:
        manifest = verify(root)
    except BackupError as exc:
        raise RestoreError(str(exc)) from exc
    data, config, migration = _paths(data_dir, config_db, migration_db)
    external = manifest["external"]
    if external["config"] and config_db is None:
        raise RestoreError("This backup's settings lived outside the data folder: say where with config_db")
    if not external["config"] and config_db is not None and config.resolve() != (data / "config.sqlite3").resolve():
        raise RestoreError("This backup's settings are inside the data folder; config_db cannot move them")
    if external["migration"] and migration_db is None:
        raise RestoreError("This backup's migration journal lived outside the data folder: say migration_db")
    if not external["migration"] and migration_db is not None \
            and migration.resolve() != (data / "migration.sqlite3").resolve():
        raise RestoreError("This backup's migration journal is inside the data folder; migration_db cannot move it")
    if external["history"] and mem0_history_root is None:
        raise RestoreError("This backup holds Mem0 history outside the data folder: say mem0_history_root")
    if manifest["qdrant"] == "remote" and qdrant is None:
        raise RestoreError("This backup holds a remote Qdrant snapshot: pass a qdrant callable that loads it")
    if data.is_symlink() or (data.exists() and (not data.is_dir() or os.path.ismount(data))):
        raise RestoreError(f"{data} must be an ordinary folder (not a symlink or a mount point) so it can be swapped")

    loose: list[tuple[str, Path]] = []   # files that live outside the data folder
    if external["config"]:
        loose.append(("config/config.sqlite3", config))
    if external["migration"]:
        loose += [(f"migration/journal{s}", migration.with_name(migration.name + s)) for s in MIGRATION_SUFFIXES]
    trees: list[tuple[str, Path]] = [("data/", data)]
    history = Path(mem0_history_root) / "release_b" if mem0_history_root else None
    if external["history"]:
        trees.append(("history/", history))
    if not force:
        full = [str(t) for _, t in trees + loose if _occupied(t)]
        if full:
            raise RestoreError(f"Restore target is not empty: {full} (force=True moves it aside)")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    locks = [data / "mem0"]
    if history is not None and history.is_dir():
        locks += [p for p in history.iterdir() if p.is_dir()]
    staged: list[Path] = []
    moved: list[str] = []
    with _engine_closed(locks, RestoreError):
        try:
            # Read what must not be forgotten BEFORE anything is replaced.
            sources = [data / "forgetting.sqlite3"] if (data / "forgetting.sqlite3").exists() else []
            if newer_forgetting_db is not None:
                sources.append(Path(newer_forgetting_db))
            markers = [m for source in sources for m in _read_markers(source)]

            tree_stages = []
            for prefix, target in trees:
                _private_dir(target.parent)
                stage = target.parent / f".{target.name}.restoring-{stamp}"
                staged.append(stage)
                _stage_tree(root, manifest, prefix, stage)
                tree_stages.append((stage, target))
            loose_stages = []
            for rel, target in loose:
                stage = None
                if rel in manifest["files"]:
                    stage = target.parent / f".{target.name}.restoring-{stamp}"
                    staged.append(stage)
                    _stage_file(root / rel, stage, manifest["files"][rel])
                loose_stages.append((stage, target))
            forgetting = tree_stages[0][0] / "forgetting.sqlite3"
            with contextlib.closing(sqlite3.connect(forgetting)) as con, con:
                added = _add_markers(con, markers)
            renames: list[tuple[Path, Path]] = []   # (from, to), so a failure can be undone
            asides: list[Path] = []

            def move(source: Path, target: Path) -> None:
                os.rename(source, target)
                renames.append((source, target))

            try:
                for stage, target in tree_stages:
                    if target.exists():
                        asides.append(target.with_name(f"{target.name}.pre-restore-{stamp}"))
                        move(target, asides[-1])
                    move(stage, target)
                for stage, target in loose_stages:
                    _private_dir(target.parent)
                    # A newer WAL next to an older database would corrupt it or bring data back.
                    for suffix in ("", *_SIDECARS):
                        old = Path(f"{target}{suffix}")
                        if old.exists():
                            asides.append(Path(f"{old}.pre-restore-{stamp}"))
                            move(old, asides[-1])
                    if stage is not None:
                        move(stage, target)
                if manifest["qdrant"] == "remote":
                    qdrant(root / "qdrant")   # last: it cannot be undone from here
            except BaseException:
                for source, target in reversed(renames):
                    os.rename(target, source)
                raise
            for aside in asides:
                if aside.is_dir() and not any(aside.iterdir()):
                    aside.rmdir()
                else:
                    moved.append(str(aside))
        except BackupError:
            raise
        except Exception as exc:
            raise RestoreError(f"Restore failed, targets left as they were: {type(exc).__name__}: {exc}") from exc
        finally:
            for stage in staged:
                if stage.is_dir():
                    shutil.rmtree(stage, ignore_errors=True)
                else:
                    stage.unlink(missing_ok=True)
    return {"restored_files": len(manifest["files"]), "moved_aside": moved, "forget_markers_added": added,
            "backup_created_at": manifest["created_at"], "next_step": "start services, then replay_forgetting"}


# --- replay ----------------------------------------------------------------------------------------

def _not_after(value: str | None, cutoff: datetime) -> bool:
    """Was it there at the cutoff? An unreadable or zoneless time counts as old."""
    try:
        when = datetime.fromisoformat(str(value))
        return when <= cutoff
    except (ValueError, TypeError):
        return True


def _replay_person(svc, tenant_id: str, user_id: str, markers: list[dict], report: dict) -> None:
    text_marks = [m for m in markers if m["action_kind"] in ("forget_fact", "correct")]
    hashes = {m["content_hash"] for m in text_marks} - {None}
    refs = {m["target_ref_hash"] for m in text_marks} - {None}
    erased = [datetime.fromisoformat(m["cutoff_at"]) for m in markers if m["action_kind"] == "erase_all"]
    chat = [datetime.fromisoformat(m["cutoff_at"]) for m in markers
            if m["action_kind"] in ("erase_all", "delete_chat_history")]
    report["suppress_markers_left_to_reply_filter"] += sum(m["action_kind"] == "suppress" for m in markers)

    # Old backups may have pending jobs which predate the newer deletion markers.
    scoped = {}
    for marker in text_marks:
        if marker["action_kind"] == "forget_fact" and (agent_id := marker.get("agent_id")):
            cutoff = datetime.fromisoformat(marker["cutoff_at"])
            scoped[agent_id] = max(scoped.get(agent_id, cutoff), cutoff)
    global_cutoff = max(chat, default=None)
    if global_cutoff or scoped:
        with svc.jobs._tx(tenant_id) as conn:
            rows = conn.execute("SELECT seq, key, agent_id, payload, state FROM rb_jobs WHERE tenant_id=? AND user_id=?",
                                (tenant_id, user_id)).fetchall()
            from app.companion.release_b_engines.jobs import turn_id
            doomed = []
            for row in rows:
                observed = json.loads(row["payload"]).get("observed_at")
                if global_cutoff and _not_after(observed, global_cutoff):
                    doomed.append((row["seq"],))
                elif (row["state"] != "done" and (cutoff := scoped.get(row["agent_id"]))
                        and _not_after(observed, cutoff)):
                    svc.jobs.set_turns(tenant_id, row["agent_id"], user_id, [turn_id(row["key"])], "not_allowed")
                    doomed.append((row["seq"],))
            conn.executemany("DELETE FROM rb_jobs WHERE seq=?", doomed)
        report["queued_jobs_deleted"] += len(doomed)
    if not (hashes or refs or erased):
        return
    upkeep = getattr(svc.service, "upkeep", None)
    if upkeep is not None:   # archived copies of tidied cards are covered by the same markers
        for content_hash in hashes:
            upkeep.forget_text(tenant_id, user_id, content_hash)
        if refs:
            upkeep.forget_refs(tenant_id, user_id, refs)
        if erased:
            upkeep.erase(tenant_id, user_id=user_id, learned_before=max(erased).isoformat())

    agents = {o.agent_id for o, _e in svc.jobs.owners() if o.tenant_id == tenant_id and o.user_id == user_id}
    with svc.config_store._lock:   # migrated memories have settings but may never have been queued
        agents |= {r[0] for r in svc.config_store._conn.execute(
            "SELECT agent_id FROM agent_configs WHERE tenant_id=?", (tenant_id,))}
    for engine in svc.engines.values():
        for agent_id in sorted(agents):
            owner = Owner(tenant_id, agent_id, user_id)
            doomed = [r.record_id for r in engine.list_records(owner)
                      if (erased and _not_after(r.created_at, max(erased)))
                      or hash_content(r.text) in hashes or hash_ref(r.record_id) in refs]
            for record_id in doomed:
                engine.forget_one(owner, record_id)
            if doomed and getattr(svc.service, "upkeep", None) is not None:   # originals merged into them
                svc.service.upkeep.forget_merged(owner, set(doomed))
            if doomed and not engine.verify_absent(owner, doomed):
                raise RestoreError("A forgotten memory is still there after replay; do not serve this data")
            report["memories_deleted"] += len(doomed)


def replay_forgetting(svc, newer_forgetting_db=None) -> dict:
    """Delete from the running engine everything the forget markers cover. Safe to run again.

    ``svc`` is what ``release_b_bootstrap.build`` returns. Markers of every status are applied, with their
    original cutoffs, so what was learnt after a forget-me stays. No model or embedding is called.
    Raises if anything covered is still there.
    """
    store = svc.forgetting
    if newer_forgetting_db is not None:
        markers = _read_markers(Path(newer_forgetting_db))
        with store._tx() as conn:
            _add_markers(conn, markers)
    with store._lock:
        rows = [dict(r) for r in store._conn.execute("SELECT * FROM deletion_markers")]
    people: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        people.setdefault((row["tenant_id"], row["end_user_id"]), []).append(row)
    report = {"markers": len(rows), "people": len(people), "memories_deleted": 0, "queued_jobs_deleted": 0,
              "suppress_markers_left_to_reply_filter": 0}
    for (tenant_id, user_id), markers in sorted(people.items()):
        _replay_person(svc, tenant_id, user_id, markers, report)
    return report
