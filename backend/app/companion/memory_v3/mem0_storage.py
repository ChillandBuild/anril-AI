"""Production storage configuration & safety validation for Mem0 Native runtime.

Offline-only preparation (Rs 0, no network connections, no real credentials).
Generates exact Mem0 OSS 2.2.1 ``vector_store`` config dicts validated against
``mem0.configs.vector_stores.qdrant.QdrantConfig`` and
``mem0.configs.vector_stores.pgvector.PGVectorConfig`` (zero extra fields).
"""

from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from .contracts import Scope

LOCKED_EMBEDDING_MODEL = "gemini-embedding-2"
LOCKED_EMBEDDING_DIMS = 768

_PRODUCTION_ENVS = frozenset({"production", "prod", "staging"})
_SAFE_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")


class StorageConfigError(ValueError):
    """Raised when a Mem0 storage configuration is invalid or unsafe for its environment."""


# ---------------------------------------------------------------------------
# Storage backend protocol & offline test storage descriptor
# ---------------------------------------------------------------------------


@runtime_checkable
class StorageBackendProtocol(Protocol):
    """Abstract contract for persistent multi-worker Mem0 storage backends."""

    def health_check(self) -> dict[str, Any]: ...

    def describe(self) -> dict[str, Any]: ...

    def verify_isolation(self, scope: Scope) -> bool: ...

    def hard_delete_scope(self, scope: Scope, *, user_level: bool = False) -> dict[str, Any]: ...


@dataclass(frozen=True)
class LocalTestStorageInfo:
    """Honest descriptor of offline single-process embedded Qdrant + SQLite test storage."""

    storage_dir: str
    qdrant_dir: str
    history_db_path: str
    lock_file: str
    meta_file: str
    backend: str = "local_embedded_qdrant_plus_sqlite"
    single_process_only: bool = True
    multi_worker_safe: bool = False
    production_safe: bool = False


# ---------------------------------------------------------------------------
# Production & test storage configuration dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LocalEmbeddedQdrantConfig:
    """Offline/dev-only embedded Qdrant local path storage (REFUSED in production/staging)."""

    storage_dir: str
    collection_name: str = "anril_mem0_native"
    embedding_model: str = LOCKED_EMBEDDING_MODEL
    embedding_dims: int = LOCKED_EMBEDDING_DIMS
    on_disk: bool = True
    history_db_filename: str = "history.db"
    is_ephemeral: bool = True


@dataclass(frozen=True)
class DedicatedQdrantConfig:
    """Dedicated Qdrant server or managed cluster config using env-var secret placeholders."""

    collection_name: str = "anril_mem0_native"
    embedding_model: str = LOCKED_EMBEDDING_MODEL
    embedding_dims: int = LOCKED_EMBEDDING_DIMS
    url: str | None = None
    host: str | None = None
    port: int | None = None
    https: bool = True
    api_key_env: str | None = "QDRANT_API_KEY"
    on_disk: bool = True


@dataclass(frozen=True)
class PostgresPgvectorConfig:
    """PostgreSQL + pgvector config using env-var secret placeholders."""

    collection_name: str = "anril_mem0_native"
    embedding_model: str = LOCKED_EMBEDDING_MODEL
    embedding_dims: int = LOCKED_EMBEDDING_DIMS
    dbname: str = "postgres"
    host: str | None = None
    port: int = 5432
    user_env: str | None = "PGVECTOR_USER"
    password_env: str | None = "PGVECTOR_PASSWORD"
    connection_string_env: str | None = "PGVECTOR_DATABASE_URL"
    sslmode: str = "require"
    hnsw: bool = True
    diskann: bool = False
    minconn: int = 1
    maxconn: int = 5


StorageConfig = LocalEmbeddedQdrantConfig | DedicatedQdrantConfig | PostgresPgvectorConfig


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _validate_common(cfg: StorageConfig) -> None:
    if not isinstance(cfg.collection_name, str) or not cfg.collection_name.strip():
        raise StorageConfigError("collection_name must be a non-empty string.")
    if cfg.embedding_model != LOCKED_EMBEDDING_MODEL:
        raise StorageConfigError(
            f"Fixed embedding model required: {LOCKED_EMBEDDING_MODEL!r}, got {cfg.embedding_model!r}."
        )
    if cfg.embedding_dims != LOCKED_EMBEDDING_DIMS:
        raise StorageConfigError(
            f"Fixed embedding dimensions required: {LOCKED_EMBEDDING_DIMS}, got {cfg.embedding_dims!r}."
        )


def _require_env_placeholder(field_name: str, env_name: str | None) -> str:
    if not isinstance(env_name, str) or not _ENV_NAME_RE.match(env_name):
        raise StorageConfigError(
            f"{field_name} must be an uppercase environment variable placeholder name "
            f"(e.g. 'QDRANT_API_KEY'), never a raw credential; got {env_name!r}."
        )
    return env_name


def validate_production_storage_config(
    cfg: StorageConfig,
    *,
    environment: str = "production",
) -> dict[str, Any]:
    """Validate storage config for ``environment``; REFUSE ephemeral local Qdrant in production."""
    env = str(environment or "").strip().lower()
    if not env:
        raise StorageConfigError("environment must be a non-empty string.")
    is_prod_like = env in _PRODUCTION_ENVS

    if isinstance(cfg, LocalEmbeddedQdrantConfig):
        _validate_common(cfg)
        if not isinstance(cfg.storage_dir, str) or not cfg.storage_dir.strip():
            raise StorageConfigError("LocalEmbeddedQdrantConfig.storage_dir must be non-empty.")
        if is_prod_like:
            raise StorageConfigError(
                f"Refusing LocalEmbeddedQdrantConfig in environment={env!r}: "
                "ephemeral local filesystem Qdrant is single-process only and loses data on "
                "container restarts/redeploys. Use DedicatedQdrantConfig or PostgresPgvectorConfig."
            )
        return {
            "ok": True,
            "provider": "qdrant_local",
            "environment": env,
            "production_safe": False,
            "multi_worker_safe": False,
            "ephemeral": bool(cfg.is_ephemeral),
            "collection_name": cfg.collection_name,
            "embedding_model": cfg.embedding_model,
            "embedding_dims": cfg.embedding_dims,
            "warnings": (
                "Local embedded Qdrant is for offline tests/single-process dev only.",
            ),
        }

    if isinstance(cfg, DedicatedQdrantConfig):
        _validate_common(cfg)
        has_url = bool(isinstance(cfg.url, str) and cfg.url.strip())
        has_host_port = bool(isinstance(cfg.host, str) and cfg.host.strip() and cfg.port)
        if not has_url and not has_host_port:
            raise StorageConfigError(
                "DedicatedQdrantConfig requires either 'url' or both 'host' and 'port'."
            )
        if has_url and cfg.api_key_env is None:
            raise StorageConfigError(
                "DedicatedQdrantConfig with 'url' requires api_key_env placeholder for Mem0 QdrantConfig."
            )
        if cfg.api_key_env is not None:
            _require_env_placeholder("api_key_env", cfg.api_key_env)
        if has_host_port and (not isinstance(cfg.port, int) or not (1 <= cfg.port <= 65535)):
            raise StorageConfigError(f"Invalid Qdrant port: {cfg.port!r}")
        if is_prod_like:
            if has_url and not str(cfg.url).strip().lower().startswith("https://"):
                raise StorageConfigError(
                    "DedicatedQdrantConfig.url must use https:// in production/staging."
                )
            if not has_url and not cfg.https:
                raise StorageConfigError(
                    "DedicatedQdrantConfig.https must be True in production/staging."
                )
            if cfg.api_key_env is None:
                raise StorageConfigError(
                    "DedicatedQdrantConfig.api_key_env placeholder is required in production/staging."
                )
        return {
            "ok": True,
            "provider": "qdrant_server",
            "environment": env,
            "production_safe": True,
            "multi_worker_safe": True,
            "ephemeral": False,
            "collection_name": cfg.collection_name,
            "embedding_model": cfg.embedding_model,
            "embedding_dims": cfg.embedding_dims,
            "warnings": (),
        }

    if isinstance(cfg, PostgresPgvectorConfig):
        _validate_common(cfg)
        has_conn_str = bool(cfg.connection_string_env)
        has_parts = bool(isinstance(cfg.host, str) and cfg.host.strip() and cfg.port)
        if not has_conn_str and not has_parts:
            raise StorageConfigError(
                "PostgresPgvectorConfig requires either connection_string_env or both host and port."
            )
        if has_conn_str:
            _require_env_placeholder("connection_string_env", cfg.connection_string_env)
        else:
            _require_env_placeholder("user_env", cfg.user_env)
            _require_env_placeholder("password_env", cfg.password_env)
            if not isinstance(cfg.port, int) or not (1 <= cfg.port <= 65535):
                raise StorageConfigError(f"Invalid Postgres port: {cfg.port!r}")
        if not isinstance(cfg.minconn, int) or not isinstance(cfg.maxconn, int) or cfg.minconn < 1 or cfg.maxconn < cfg.minconn:
            raise StorageConfigError(
                f"Invalid connection pool bounds: minconn={cfg.minconn!r}, maxconn={cfg.maxconn!r}."
            )
        if is_prod_like and cfg.sslmode not in _SAFE_SSLMODES:
            raise StorageConfigError(
                f"PostgresPgvectorConfig.sslmode must be one of {sorted(_SAFE_SSLMODES)} "
                f"in production/staging, got {cfg.sslmode!r}."
            )
        return {
            "ok": True,
            "provider": "pgvector",
            "environment": env,
            "production_safe": True,
            "multi_worker_safe": True,
            "ephemeral": False,
            "collection_name": cfg.collection_name,
            "embedding_model": cfg.embedding_model,
            "embedding_dims": cfg.embedding_dims,
            "warnings": (),
        }

    raise StorageConfigError(f"Unsupported storage config type: {type(cfg).__name__}")


def build_mem0_vector_store_config(cfg: StorageConfig) -> dict[str, Any]:
    """Build exact Mem0 OSS 2.2.1 ``vector_store`` dict (zero extra fields, no real secrets)."""
    if isinstance(cfg, LocalEmbeddedQdrantConfig):
        validate_production_storage_config(cfg, environment="offline")
        qdrant_path = str(pathlib.Path(cfg.storage_dir) / "qdrant")
        return {
            "provider": "qdrant",
            "config": {
                "collection_name": cfg.collection_name,
                "embedding_model_dims": cfg.embedding_dims,
                "path": qdrant_path,
                "on_disk": bool(cfg.on_disk),
            },
        }

    if isinstance(cfg, DedicatedQdrantConfig):
        validate_production_storage_config(cfg, environment="development")
        inner: dict[str, Any] = {
            "collection_name": cfg.collection_name,
            "embedding_model_dims": cfg.embedding_dims,
            "https": bool(cfg.https),
            "on_disk": bool(cfg.on_disk),
        }
        if cfg.url is not None and cfg.url.strip():
            inner["url"] = cfg.url.strip()
        else:
            inner["host"] = str(cfg.host).strip()
            inner["port"] = int(cfg.port)  # type: ignore[arg-type]
        if cfg.api_key_env is not None:
            inner["api_key"] = f"${{{cfg.api_key_env}}}"
        return {"provider": "qdrant", "config": inner}

    if isinstance(cfg, PostgresPgvectorConfig):
        validate_production_storage_config(cfg, environment="development")
        inner = {
            "dbname": cfg.dbname,
            "collection_name": cfg.collection_name,
            "embedding_model_dims": cfg.embedding_dims,
            "diskann": bool(cfg.diskann),
            "hnsw": bool(cfg.hnsw),
            "minconn": int(cfg.minconn),
            "maxconn": int(cfg.maxconn),
            "sslmode": cfg.sslmode,
        }
        if cfg.connection_string_env:
            inner["connection_string"] = f"${{{cfg.connection_string_env}}}"
        else:
            inner["host"] = str(cfg.host).strip()
            inner["port"] = int(cfg.port)
            inner["user"] = f"${{{cfg.user_env}}}"
            inner["password"] = f"${{{cfg.password_env}}}"
        return {"provider": "pgvector", "config": inner}

    raise StorageConfigError(f"Unsupported storage config type: {type(cfg).__name__}")


def describe_local_test_storage(storage_dir: str | pathlib.Path) -> LocalTestStorageInfo:
    """Return honest metadata describing an offline local embedded test store."""
    base = pathlib.Path(storage_dir)
    return LocalTestStorageInfo(
        storage_dir=str(base),
        qdrant_dir=str(base / "qdrant"),
        history_db_path=str(base / "history.db"),
        lock_file=str(base / ".anril_mem0_native.lock"),
        meta_file=str(base / ".anril_mem0_native.meta.json"),
    )


# ---------------------------------------------------------------------------
# Production storage readiness checklist
# ---------------------------------------------------------------------------

PRODUCTION_STORAGE_CHECKLIST: dict[str, dict[str, Any]] = {
    "backup": {
        "required": True,
        "summary": (
            "Schedule automated snapshots for vector store (Qdrant collection snapshots or "
            "Postgres WAL/PITR) and sidecar metadata/audit tables together."
        ),
        "invariant": "Restored backups must not resurrect hard-deleted records; maintain a separate deletion tombstone log.",
    },
    "recovery": {
        "required": True,
        "summary": (
            "Verify restore drills in staging before production cutover; validate collection "
            "embedding_model='gemini-embedding-2' and embedding_dims=768 after restore."
        ),
        "invariant": "After recovery, replay any post-snapshot erasure tombstones before re-enabling reads.",
    },
    "concurrent_workers": {
        "required": True,
        "summary": (
            "Use a network-backed vector store (Dedicated Qdrant or Postgres+pgvector) and "
            "row-level lease locking (`FOR UPDATE SKIP LOCKED`) in `mem0_native_ingest_queue`."
        ),
        "invariant": "Never run multi-worker uvicorn/gunicorn or multiple replicas against LocalEmbeddedQdrantConfig.",
    },
    "idempotency": {
        "required": True,
        "summary": (
            "Enforce UNIQUE idempotency constraint across (environment, tenant_id, client_id, "
            "user_id, profile_id, agent_id, conversation_id_key, engine, external_message_id)."
        ),
        "invariant": "Reused external message IDs across distinct conversations must never collide or suppress each other.",
    },
    "tenant_isolation": {
        "required": True,
        "summary": (
            "Enable Postgres RLS on all sidecar, audit, queue, preference, and spend-ref tables; "
            "keep trusted scope metadata verification on every vector read, update, and delete."
        ),
        "invariant": "Cross-tenant, cross-user, cross-profile, cross-agent, cross-client, and cross-env reads must fail closed.",
    },
    "deletion_and_history_scrubbing": {
        "required": True,
        "summary": (
            "Hard deletes must remove vector points, scrub plaintext `old_text`/`new_text` in "
            "`mem0_native_history_audit`, wipe queued payloads in `mem0_native_ingest_queue`, "
            "and remove linked preferences atomically."
        ),
        "invariant": "Verify zero plaintext rows remain after delete/forget; prevent stale workers from re-inserting deleted turns.",
    },
    "embedding_contract": {
        "required": True,
        "summary": "Lock collection to gemini-embedding-2 with 768 dimensions; forbid silent model/dim changes.",
        "invariant": "Reject mismatched model or dimension at startup instead of mixing vectors.",
    },
    "secrets_and_tls": {
        "required": True,
        "summary": (
            "Reference credentials exclusively via environment-variable placeholders; enforce "
            "HTTPS (Qdrant) or sslmode in {'require','verify-ca','verify-full'} (Postgres)."
        ),
        "invariant": "Zero real API keys or DB passwords stored in code, configs, or SQL drafts.",
    },
}


def dedicated_vector_store(cfg: DedicatedQdrantConfig) -> tuple[dict[str, Any], str]:
    """Resolve a trusted deployment config, returning only a digest for disk metadata."""
    import hashlib
    import os
    from urllib.parse import urlsplit

    if not isinstance(cfg, DedicatedQdrantConfig):
        raise StorageConfigError("Native storage requires a dedicated Qdrant configuration")
    validate_production_storage_config(cfg, environment="production")
    if not cfg.url or cfg.host is not None or cfg.port is not None or not cfg.https:
        raise StorageConfigError("Set one explicit HTTPS Qdrant URL")
    url = urlsplit(cfg.url)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.path not in ("", "/") or url.query or url.fragment
            or not re.fullmatch(r"[A-Za-z0-9.-]+", url.hostname) or url.port == 0):
        raise StorageConfigError("Expected an HTTPS origin without credentials, query or path")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", cfg.collection_name):
        raise StorageConfigError("Invalid collection name")
    key = os.environ.get(cfg.api_key_env or "", "").strip()
    if not key or key.startswith("${") or not cfg.on_disk:
        raise StorageConfigError("Dedicated storage requires credentials and persistent vectors")
    settings = build_mem0_vector_store_config(cfg)
    settings["config"]["api_key"] = key
    return settings, hashlib.sha256(cfg.url.rstrip("/").encode()).hexdigest()


def open_dedicated_engine(*, environment, embedder, writer=None, llm_fn=None, erase_only=False):
    """Host-only single-owner factory. Does not turn on chat routing or provider calls.
    ``erase_only`` opens stored memories with no models, so they can still be deleted."""
    import os
    from .mem0_native import Mem0NativeEngine

    if environment not in ("staging", "production") or os.getenv("MEM0_STORAGE_ENV") != environment:
        raise StorageConfigError("Storage environment is not explicitly configured")
    if erase_only:
        from .mem0_native import NativeEmbedderBridge

        def llm_fn(*_args, **_kwargs):
            raise StorageConfigError("Opened for deletion only")

        embedder, writer = NativeEmbedderBridge(llm_fn), None
    elif environment == "production" and (llm_fn is not None or writer is None):
        raise StorageConfigError("Production requires a configured writer adapter")
    root = pathlib.Path(os.environ.get("MEM0_HISTORY_ROOT", ""))
    if not root.is_absolute() or not root.is_dir() or root.is_symlink():
        raise StorageConfigError("Provision an absolute persistent history volume first")
    directory = root / environment
    if directory.is_symlink():
        raise StorageConfigError("Invalid history directory")
    config = DedicatedQdrantConfig(url=os.getenv("MEM0_QDRANT_URL"),
                                    collection_name=f"anril_mem0_native_{environment}")
    return Mem0NativeEngine(storage_dir=directory, dedicated_storage=config,
                            embedder=embedder, writer=writer, llm_fn=llm_fn)
