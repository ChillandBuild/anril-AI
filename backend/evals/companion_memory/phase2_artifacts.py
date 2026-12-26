"""Experiment provenance, exclusive execution and crash-safe artifact checks.

The index detects accidental mixing, mutation and partial copies. It does not
authenticate files against an attacker who controls the whole directory.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

# Mem0 can invoke the gateway in its own worker threads.
_ACTIVE: dict[Path, RunFiles] = {}
_REGISTRY_LOCK = threading.RLock()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _replace(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".phase2-tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(name, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def run_lock(root: Path) -> Iterator[None]:
    """The OS releases the exclusive lock even if the process dies."""
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = root / ".phase2.lock"
    if lock.is_symlink():
        raise ValueError("Unsafe experiment lock")
    with lock.open("a+b") as handle:
        try:
            if os.name == "posix":
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Experiment is already locked") from exc
        yield


class RunFiles:
    """Bind every reusable artifact to one immutable execution contract."""

    def __init__(self, root: Path, contract: dict) -> None:
        self.root = root.resolve()
        self.lock = threading.RLock()
        self.index = root / "artifact-index.json"
        manifest = root / "experiment-manifest.json"
        files = set()
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Symlinks are forbidden in a run directory: {path}")
            if path.is_file() and path.name != ".phase2.lock" and not path.name.startswith(".phase2-tmp-"):
                files.add(path.relative_to(root).as_posix())
        if not files:
            metadata = dict(experiment_id=uuid.uuid4().hex, created_utc=datetime.now(timezone.utc).isoformat(),
                            contract=contract)
            _replace(manifest, _encode(metadata))
            self.state = {"manifest": _sha(manifest.read_bytes()), "files": {}}
            self._save()
        else:
            if not manifest.exists() or not self.index.exists():
                raise ValueError("Missing provenance. Choose an empty directory or restore the verified run.")
            self.state = json.loads(self.index.read_bytes())
            metadata = json.loads(manifest.read_bytes())
            if (self.state.get("manifest") != _sha(manifest.read_bytes())
                    or metadata.get("contract") != contract):
                raise ValueError("Experiment contract changed. Refusing incompatible reuse.")
            self._recover()
            expected = set(self.state["files"]) | {manifest.name, self.index.name}
            if files != expected:
                raise ValueError(f"Missing or unexpected run files: {files ^ expected}")
            for rel, digest in self.state["files"].items():
                if _sha((root / rel).read_bytes()) != digest:
                    raise ValueError(f"Invalid artifact checksum: {rel}")
        self.experiment_id = metadata["experiment_id"]

    def _save(self) -> None:
        _replace(self.index, _encode(self.state))

    def _recover(self) -> None:
        # A crash may leave either side of one atomic rename. No other value is valid.
        pending = self.state.pop("pending", None)
        if pending is None:
            return
        rel, after = pending
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise ValueError("Invalid pending artifact path")
        dest = self.root / rel
        current = _sha(dest.read_bytes()) if dest.exists() else None
        if current == after:
            self.state["files"][rel] = after
        elif current != self.state["files"].get(rel):
            raise ValueError(f"Incomplete artifact write: {rel}")
        self._save()

    def write(self, path: Path, data: bytes) -> None:
        rel = path.resolve().relative_to(self.root).as_posix()
        digest = _sha(data)
        with self.lock:
            if "pending" in self.state:
                raise RuntimeError("Interrupted write. Restart after checking the run directory.")
            self.state["pending"] = [rel, digest]
            self._save()
            _replace(path, data)
            self.state["files"][rel] = digest
            self.state.pop("pending")
            self._save()


@contextmanager
def experiment_files(root: Path, contract: dict) -> Iterator[RunFiles]:
    with run_lock(root):
        files = RunFiles(root, contract)
        with _REGISTRY_LOCK:
            _ACTIVE[files.root] = files
        try:
            yield files
        finally:
            with _REGISTRY_LOCK:
                del _ACTIVE[files.root]


def write_json(path: Path, value: Any) -> None:
    with _REGISTRY_LOCK:
        active = next((_ACTIVE[parent] for parent in path.resolve().parents if parent in _ACTIVE), None)
    data = _encode(value)
    if active is None:
        _replace(path, data)
    else:
        active.write(path, data)
