"""Release B start-up and shut-down: builds the real runtime the chat engine uses.

When infrastructure is provisioned, every part is real and durable: settings, spending
ledger (limits synced from the saved policy), credentials, forgetting, pause windows, the memory
job queue, and the real engine (Mem0 OSS Native). A missing part stops start-up: Release B is
never half-running. Agents without Release B settings keep their legacy engine untouched.

Where the data lives: in Postgres (schema release_b, over DATABASE_URL), never on the server's own disk, so a
deploy loses nothing and two server instances can run together. Production REQUIRES Postgres: it refuses to start
when DATABASE_URL is unset, the release_b schema or a component version is missing, or the connection does not run
as the non-owner NOBYPASSRLS role release_b_runtime. It never falls back to a local file. A person applies the
DRAFT_release_b_postgres_*.sql migrations first (see docs/agents/ai-memory-access.md).

Environment (names only; values never logged):
  ANRIL_RELEASE_B_RUNTIME_ENABLED=1      provision worker services once, 0 is an emergency stop
  DATABASE_URL                           the Postgres every Release B store uses (required in production)
  ANRIL_RELEASE_B_PILOT_TENANTS          legacy allowlist until a client policy explicitly overrides it
  ANRIL_RELEASE_B_SECRET_KEY             32-byte base64 key that encrypts saved provider keys
  ANRIL_RELEASE_B_EMBED_USD_PER_1M       embedding price used for reservations (no price = no embeddings)
  ANRIL_RELEASE_B_STORAGE=postgres       keep storage accessible even when workers are stopped
Local development and offline tests only (refused in production; SQLite files and a local Mem0 folder):
  ANRIL_RELEASE_B_DATA_DIR               directory for every local Release B file
  ANRIL_RELEASE_B_CONFIG_DB, ANRIL_RELEASE_B_MIGRATION_DB   local settings / migration journal files
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RUNTIME_FLAG = "ANRIL_RELEASE_B_RUNTIME_ENABLED"
DATA_DIR_ENV = "ANRIL_RELEASE_B_DATA_DIR"
STORAGE_ENV = "ANRIL_RELEASE_B_STORAGE"
PILOT_ENV = "ANRIL_RELEASE_B_PILOT_TENANTS"
WORKER_IDLE_SECONDS = 1.0
UPKEEP_CHECK_SECONDS = 60.0   # how often an idle worker looks for someone due a weekly tidy-up
RETENTION_EVERY_SECONDS = 3600
SPEND_RECOVERY_EVERY_SECONDS = 60


class ReleaseBStartupError(RuntimeError):
    pass


def runtime_enabled() -> bool:
    """Process-level worker provisioning. Storage alone must never start recovery or jobs.

    This grants no client access. The operator controls each client's access via RuntimeAccess.
    """
    return _on(RUNTIME_FLAG)


# Old deployments with these flags may have saved settings. Never use them to grant access.
POLICY_UI_FLAG = "ANRIL_RELEASE_B_POLICY_UI_ENABLED"       # Operator Console: AI & Memory Policy
SETTINGS_UI_FLAG = "ANRIL_RELEASE_B_SETTINGS_UI_ENABLED"   # customer dashboard: AI & Memory Settings


def _on(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def is_production() -> bool:
    env = (os.getenv("ANRIL_ENV") or os.getenv("ENVIRONMENT") or "").strip().lower()
    return env in ("prod", "production") or bool(os.getenv("RENDER"))


def storage_expected() -> bool:
    """Whether Release B may have saved settings here, even while its runtime is switched off. Then a settings
    failure must read as "unavailable", never as "no settings, answer as a legacy agent". In production that is
    any of: the runtime is on, a settings screen is on, or ANRIL_RELEASE_B_STORAGE=postgres is kept set (do keep
    it when you switch the runtime off while agents still have Release B settings)."""
    mode = os.getenv(STORAGE_ENV, "").strip().lower()
    if is_production():
        return runtime_enabled() or _on(POLICY_UI_FLAG) or _on(SETTINGS_UI_FLAG) or mode == "postgres"
    return mode == "postgres" or bool(os.getenv("ANRIL_RELEASE_B_CONFIG_DB", "").strip())


def storage_target():
    """The PgTarget Release B keeps its data in, or None for local files (development and offline tests only).
    Production always answers Postgres and raises when it cannot: no quiet fallback to a file."""
    from app.companion.release_b_pg import PgTarget
    mode = os.getenv(STORAGE_ENV, "").strip().lower()
    if mode not in ("", "postgres", "local"):
        raise ReleaseBStartupError(f"{STORAGE_ENV} must be 'postgres' or 'local', not {mode!r}")
    if is_production():
        if mode == "local":
            raise ReleaseBStartupError("Production keeps Release B in Postgres: local files are refused "
                                       f"({STORAGE_ENV}=local is for development only)")
        return PgTarget.from_settings()
    return PgTarget.from_settings() if mode == "postgres" else None


def ready_storage_target():
    """storage_target(), checked: the schema, its version and the runtime role are right (raises otherwise)."""
    target = storage_target()
    if target is not None:
        from app.companion import release_b_pg
        release_b_pg.check_ready(target)
    return target


def pilot_tenants() -> frozenset[str]:
    raw = os.getenv(PILOT_ENV, "").strip()
    if not raw:
        return frozenset()
    value = json.loads(raw)
    if not isinstance(value, list) or not all(isinstance(t, str) and t for t in value):
        raise ReleaseBStartupError(f"{PILOT_ENV} must be a JSON list of tenant ids")
    return frozenset(value)


@dataclass(frozen=True)
class RuntimeAccess:
    """Shared by the chat and migration paths. Never cache an operator decision across requests."""
    store: Any
    legacy: frozenset[str]

    def __contains__(self, tenant_id: object) -> bool:
        if not isinstance(tenant_id, str) or not tenant_id:
            return False
        policy = self.store.get_policy_internal(tenant_id)
        if policy is None or policy.runtime_enabled is None:
            return tenant_id in self.legacy
        return policy.runtime_enabled is True


@dataclass
class ReleaseBServices:
    data_dir: Path | None       # None when everything lives in Postgres
    config_store: Any
    ledger: Any
    vault: Any
    gateway: Any
    forgetting: Any
    sharing: Any
    pause: Any
    jobs: Any
    engines: dict[str, Any]
    service: Any
    runtime: Any
    pilot: RuntimeAccess
    tasks: list[asyncio.Task] = field(default_factory=list)
    migration: Any = None
    pg: Any = None              # the PgTarget of the Postgres storage (None for local files)

    def close(self) -> None:
        for engine in self.engines.values():
            try:
                engine.close()
            except Exception as exc:
                logger.error("release_b: an engine did not close cleanly (%s)", type(exc).__name__)
        for part in (self.jobs, self.ledger, self.vault._secret_backend, self.migration,
                     getattr(self.service, "upkeep", None)):
            try:
                part.close()
            except Exception:
                pass
        if self.pg is not None:
            from app.companion import release_b_pg
            release_b_pg.close_target(self.pg)


def _data_dir() -> Path:
    """The local data directory (development and offline tests only; production keeps everything in Postgres)."""
    from app.companion import release_b_pg
    release_b_pg.require_local_allowed("Release B data directory")
    raw = os.getenv(DATA_DIR_ENV, "").strip()
    if not raw:
        raise ReleaseBStartupError(f"{DATA_DIR_ENV} must name a directory (local development only)")
    path = Path(raw)
    if not path.is_absolute() or path.is_symlink():
        raise ReleaseBStartupError(f"{DATA_DIR_ENV} must be an absolute, real directory")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _native(name: str) -> str:
    """'mem0.Memory.add' -> 'mem0_memory_add': the Memory Lab's stage-id form."""
    import re
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")[:64] or "unknown"


_WRITE_VERDICT = {"stored": "pass", "nothing_to_store": "pass", "blocked": "fail", "failed": "fail",
                  "uncertain": "inconclusive", "skipped": "not_evaluated"}


def _lab_sink(record: dict) -> None:
    """Memory saves and look-ups of a Memory Lab chat become metadata-only Memory Lab v2 records:
    engine, models, the real native steps (Mem0 function names), counts and cost; never chat text."""
    try:
        from app.companion import memory_lab
        from app.companion.memory_lab_v2 import build_diagnostic_record
        origin, stage = record.get("origin"), record.get("stage")
        if not origin or stage not in ("writer", "retrieval") or record.get("engine") != "mem0_oss":
            return
        outcome = str(record.get("outcome") or "")
        ok = outcome in ("stored", "nothing_to_store", "passed", "no_memory")
        if stage == "writer":
            verdict = _WRITE_VERDICT.get(outcome, "inconclusive")
            verdicts = {"extraction": {"verdict": verdict, "reason_code": record.get("code")},
                        "storage": {"verdict": "pass" if outcome == "stored" else verdict}}
        else:
            verdicts = {"retrieval": {"verdict": "pass" if outcome == "passed" else
                                      "not_evaluated" if outcome == "no_memory" else "fail",
                                      "reason_code": record.get("code")}}
        steps = [{"stage": _native(n), "verdict": "pass" if ok else "inconclusive"}
                 for n in (record.get("trace") or ())]
        meta: dict = {"requested_engine": record["engine"]}
        if stage == "writer":
            ran = set(record.get("ran") or ())
            # which writers were asked for and which ran
            steps += [{"stage": _native(f"writer_{w}"), "verdict": "pass" if w in ran else "not_evaluated"}
                      for w in (record.get("requested") or ())]
            rejected = sum(int(r.get("count") or 0) for r in (record.get("rejected") or ()))
            verdicts["validation"] = {"verdict": "fail" if rejected else "pass",
                                      "reason_code": ",".join(sorted({str(r.get("reason")) for r in
                                                                      record.get("rejected") or ()}))[:64] or None}
            meta["memory_outcomes"] = {"add": int(record.get("stored") or 0), "update": int(record.get("updated") or 0),
                                       "delete": int(record.get("deleted") or 0), "noop": rejected}
            meta["queue_status"] = {"stored": "completed", "nothing_to_store": "completed", "blocked": "deferred",
                                    "failed": "failed", "uncertain": "failed"}.get(outcome, "not_recorded")
            if record.get("writer_mode"):
                meta["writer_mode"] = record["writer_mode"]
            if record.get("funding"):
                meta["credential_owner"] = record["funding"]
        else:
            meta["retrieved_evidence_count"] = int(record.get("kept") or 0)
            meta["retrieved_evidence_ids"] = list(record.get("ids") or ())[:20]
        models = record.get("models") or [None]
        trace_id = origin[2]
        memory_lab.record_release_b_diagnostic(build_diagnostic_record(
            tenant_id=record["tenantId"], trace_id=trace_id, turn_id=f"{trace_id}-{stage}-{uuid.uuid4().hex[:6]}",
            source=origin[1], engine=record["engine"], agent_id=record.get("agentId"),
            conversation_id=record.get("conversationId"),
            # specialised: the requested writer that actually ran (else the first asked for), so a writer the
            # router skipped is never shown as "substituted"
            requested_model=next((m for m in (record.get("requested_models") or ()) if m == models[0]),
                                 (record.get("requested_models") or [None])[0]),
            actual_model=models[0],
            configuration_version=(f"v{record['config_version']}" if record.get("config_version") else None),
            route_id=record.get("route"), funding_source=record.get("funding"),
            stage_verdicts=verdicts, native_stages=steps,
            ledger_status="settled" if record.get("cost_pico") else "not_recorded",
            cost_usd_reference=((record.get("cost_pico") or 0) / 1e12) or None, operation_completed=ok),
            metadata=meta)
    except Exception as exc:
        logger.debug("release_b: lab record dropped (%s)", type(exc).__name__)


def _check_no_double_engine(config_store) -> None:
    """An agent served by the legacy Mem0 host and by Release B would have its memory written twice."""
    raw = os.getenv("ANRIL_MEM0_NATIVE_AGENTS") or "{}"
    try:
        legacy = json.loads(raw)
    except ValueError:
        return
    for tenant, agents in (legacy.items() if isinstance(legacy, dict) else ()):
        for agent in agents or ():
            if config_store.get_agent_config_internal(tenant, agent) is not None:
                raise ReleaseBStartupError("An agent is set for both the legacy Mem0 host and Release B")


def build(*, data_dir: Path | None = None, pg_target=None, http_transports=None,
          engines: dict[str, Any] | None = None, lab_sink=None, clock=None) -> ReleaseBServices:
    """Construct every Release B part. Tests pass fake HTTP transports only; everything else is real.

    Storage: pg_target (or, in production, DATABASE_URL) puts every store in Postgres after check_ready(); a
    data_dir (development and offline tests only) puts them in local SQLite files. Production never uses a file."""
    from app.companion import release_b_runtime
    from app.companion.agent_config import AgentConfigStore
    from app.companion.gateway import CredentialVault, SpendingLedger, UnifiedGateway, budget_sync
    from app.companion.lifecycle.forgetting import ForgettingStore
    from app.companion.lifecycle.runtime_router import MemoryPauseTracker
    from app.companion.lifecycle.sharing import SharingStore
    from app.companion.release_b_engines.jobs import JobQueue
    from app.companion.release_b_engines.service import MemoryService

    from app.companion import release_b_pg
    if pg_target is not None:
        release_b_pg.check_ready(pg_target)
        target = pg_target
    elif data_dir is not None:
        target = None
    else:
        target = ready_storage_target()
    root = None if target is not None else (data_dir or _data_dir())

    def where(name: str):
        return target if target is not None else root / f"{name}.sqlite3"
    # The same store the settings routes open when Release B is off, so a switched-off runtime still knows
    # which agents are Release B agents and refuses to run them on a legacy engine.
    config_store = AgentConfigStore(target if target is not None else (
        os.getenv("ANRIL_RELEASE_B_CONFIG_DB", "").strip() or where("config")))
    ledger = SpendingLedger(where("ledger"), **({"clock": clock} if clock else {}))
    budget_sync.attach(ledger, config_store)
    synced = budget_sync.sync_all(ledger, config_store)
    from app.companion.gateway.adapters import build_http_adapters
    from app.companion.release_b_engines.secrets import EncryptedSecretBackend, load_key
    secrets = EncryptedSecretBackend(where("secrets"), load_key())
    vault = CredentialVault(config_store=config_store, secret_backend=secrets)
    gateway = UnifiedGateway(vault=vault, ledger=ledger, adapters=build_http_adapters(http_transports))
    forgetting = ForgettingStore(where("forgetting"))
    sharing = SharingStore(where("sharing"))
    pause = MemoryPauseTracker(where("pause"))
    jobs = JobQueue(where("jobs"), **({"clock": clock} if clock else {}))
    from app.companion.release_b_engines.upkeep import UpkeepStore
    upkeep = UpkeepStore(where("upkeep"))
    if engines is None:
        engines = _open_engines(root, target)
    _check_no_double_engine(config_store)
    sink = lab_sink or _lab_sink
    service = MemoryService(engines=engines, jobs=jobs, config_store=config_store,
                            gateway=gateway, ledger=ledger, forgetting=forgetting, pause=pause, lab=sink,
                            before_chat_cutoff=turns_before_chat_cutoff, upkeep=upkeep,
                            **({"clock": clock} if clock else {}))
    runtime = release_b_runtime.ReleaseBRuntime(
        config_store=config_store, gateway=gateway, pause_tracker=pause, sharing_store=sharing,
        forgetting_store=forgetting, lab_sink=sink, memory_service=service, auto_dispatch_writers=False,
        spend_checker=ledger.spend_block)
    try:
        if target is not None:
            ledger.start_reservation_ownership()
        held = ledger.recover_on_restart(skip_unowned=target is not None)
    except Exception:
        ledger.close()
        raise
    logger.info("release_b: built (%d budgets synced, %d charges held for review)", synced, len(held or ()))
    return ReleaseBServices(root, config_store, ledger, vault, gateway, forgetting, sharing, pause,
                            jobs, engines, service, runtime, RuntimeAccess(config_store, pilot_tenants()), pg=target)


def _open_engines(root: Path | None, target=None) -> dict[str, Any]:
    from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine

    if target is not None:      # memories (pgvector) and Mem0's change history live in the same Postgres
        mem0 = Mem0ReleaseBEngine.open_production(target)
    else:
        mem0 = Mem0ReleaseBEngine.open_local(root / "mem0")
    return {"mem0_oss": mem0}


_services: ReleaseBServices | None = None


def services() -> ReleaseBServices | None:
    return _services


def _chat_db():
    """Card V1's own database handle, the one the chat and its cutoff live behind."""
    from app.companion import store
    return store.get_supabase()


def turns_before_chat_cutoff(owner, turns: dict[str, str]) -> set[str]:
    """The turns (user message id -> time the exchange was seen) said at or before this person's chat cutoff,
    companion_end_users.chat_read_after, which an owner's memory delete sets. A turn is timed by its saved
    message (the cutoff is on the database's clock too); a turn with no saved message by when it was seen.
    Raises when the database cannot be read, so the save is retried rather than made blind."""

    def ts(v: str) -> datetime:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    if not turns:
        return set()
    db = _chat_db()
    rows = (db.table("companion_end_users").select("chat_read_after").eq("tenant_id", owner.tenant_id)
            .eq("id", owner.user_id).limit(1).execute().data) or []
    edge = rows[0].get("chat_read_after") if rows else None
    if not edge:
        return set()
    said = {str(r["id"]): r["created_at"] for r in (
        db.table("companion_messages").select("id, created_at").eq("tenant_id", owner.tenant_id)
        .eq("end_user_id", owner.user_id).in_("id", list(turns)).execute().data or [])}
    return {t for t, seen in turns.items() if ts(said.get(t, seen)) <= ts(edge)}


def _turn_record_place():
    """Where this machine's save-queue turn record is: the Postgres target, a local file, or None (nothing
    was ever set up here, so nothing was migrated). Cheap: reads settings only, runs no query."""
    from app.companion.release_b_engines import jobs
    if _services is not None:
        return _services.pg if _services.pg is not None else _services.jobs
    if storage_expected():
        target = storage_target()
        if target is not None:
            return target
    raw = os.environ.get(DATA_DIR_ENV, "").strip()
    db = Path(raw) / "jobs.sqlite3" if raw and not is_production() else None
    return db if db is not None and db.exists() else None


def has_turn_records() -> bool:
    """Whether this machine holds a Release B turn record at all (cheap: no query)."""
    return _turn_record_place() is not None


def last_learned_turns(tenant_id: str, agent_id: str, user_id: str | None = None) -> dict[str, float]:
    """Latest successful Release B save time per person for Card V1 search catch-up."""
    from app.companion.release_b_engines.jobs import JobQueue, latest_learned_from
    place = _turn_record_place()
    if isinstance(place, JobQueue):
        return place.latest_learned(tenant_id, agent_id, user_id)
    return latest_learned_from(place, tenant_id, agent_id, user_id) if place is not None else {}


def turns_dealt_with(tenant_id: str, agent_id: str, message_ids: list[str],
                     states: tuple[str, ...] = ("learned", "not_allowed")) -> set[str]:
    """Chat turns (user message ids) that another engine already learned, or that could not be kept when
    said: Card V1's learner must not learn them. Read from the save queue's durable turn record, also before
    start-up has finished (a running app) or when Release B is off on a machine that holds its data. A
    machine with no Release B data never migrated anyone, so nothing is skipped there."""
    ids = [m for m in message_ids if m]
    if not ids:
        return set()
    place = _turn_record_place()
    if place is None:
        return set()
    from app.companion.release_b_engines.jobs import JobQueue, turn_states_from
    found = place.turn_states(tenant_id, agent_id, ids) if isinstance(place, JobQueue) else \
        turn_states_from(place, tenant_id, agent_id, ids)
    return {m for m, st in found.items() if st in states}


async def _worker(svc: ReleaseBServices) -> None:
    worker_id = f"rb-{uuid.uuid4().hex[:8]}"
    next_upkeep_check = 0.0
    while True:
        try:
            result = await asyncio.to_thread(svc.service.run_once, worker_id)
            if result.status != "idle":
                continue
            # Nothing to save: tidy one person's memory whose weekly turn has come (same thread, one at a time).
            if time.monotonic() >= next_upkeep_check:
                tidied = await asyncio.to_thread(functools.partial(svc.service.run_upkeep_once, worker_id,
                                                                   now=datetime.now(timezone.utc)))
                if tidied != "idle":
                    continue
                next_upkeep_check = time.monotonic() + UPKEEP_CHECK_SECONDS
        except Exception as exc:
            logger.error("release_b: memory worker waiting (%s)", type(exc).__name__)
        await asyncio.sleep(WORKER_IDLE_SECONDS)


def _chat_deleter():
    """Deletes old customer chat for good, so it needs both the production server (a laptop shares the live
    database) and an explicit switch. Without them retention only reports which agents are waiting for it."""
    if not is_production() or (os.getenv("ANRIL_RELEASE_B_CHAT_DELETION") or "").strip().lower() != "on":
        return None
    from app.companion.playground_ids import is_test_agent_id
    from app.companion.release_b_engines.retention import delete_old_chat

    def delete(tenant_id: str, agent_id: str, cutoff: datetime) -> int:
        if is_test_agent_id(agent_id):   # not a character id: its chats go with the real character's
            return 0
        return delete_old_chat(_chat_db(), tenant_id, agent_id, cutoff)
    return delete


async def _retention(svc: ReleaseBServices) -> None:
    from app.companion.release_b_engines.retention import run_retention
    while True:
        try:
            await asyncio.to_thread(functools.partial(run_retention, svc, chat_deleter=_chat_deleter()))
        except Exception as exc:
            logger.error("release_b: retention pass failed (%s)", type(exc).__name__)
        await asyncio.sleep(RETENTION_EVERY_SECONDS)


async def _recover_spending(svc: ReleaseBServices) -> None:
    while True:
        await asyncio.sleep(SPEND_RECOVERY_EVERY_SECONDS)
        try:
            held = await asyncio.to_thread(
                svc.ledger.recover_on_restart, skip_unowned=True, skip_locked=True
            )
            if held:
                logger.warning("release_b: periodic recovery held %d charges for review", len(held))
        except Exception as exc:
            logger.error("release_b: periodic spending recovery failed (%s)", type(exc).__name__)


def _recover_cutovers(svc: ReleaseBServices) -> None:
    """A cutover the last process died inside is undone before any chat is served."""
    from app.companion.agent_config import Actor
    from app.companion.migration.service import MigrationService
    from app.routes import release_b_config
    if svc.pg is not None:
        mig = MigrationService(svc.pg)
    else:
        configured = os.getenv("ANRIL_RELEASE_B_MIGRATION_DB", "").strip()
        mig = MigrationService(configured or str(svc.data_dir / "migration.sqlite3"))
    release_b_config.install_migration_service(mig)     # the migration screens use this same journal
    svc.migration = mig
    svc.service.erase_copies = mig.erase_copies         # "forget me" and deletions reach the migration's copies
    mig.repair_copies(svc.jobs.register_owner)
    actor = Actor(user_id="system:release_b_startup", role="system_admin")
    done = mig.cutover_controller.recover_incomplete(svc.config_store, actor)
    if done:
        logger.warning("release_b: undid %d interrupted cutover(s) at start-up", len(done))
    # A live migration a crash left half-switched (or half-rolled-back) goes back to Card V1, with every
    # Mem0 change written back, before any chat. If that cannot finish, start-up stops (fail closed).
    with mig._lock:
        stuck = mig._conn.execute("SELECT COUNT(*) FROM migrations WHERE status IN ('switching', 'rolling_back')"
                                  ).fetchone()[0]
    if stuck:
        recovered = release_b_config._live_runner(svc).recover(actor)
        logger.warning("release_b: put %d interrupted live migration(s) back on Card V1", len(recovered))


def _replay_forgetting(svc: ReleaseBServices) -> None:
    """Every forget-me marker is applied again before any chat is served, so data restored from an
    older backup cannot bring a forgotten memory back. No model or embedding is called; a memory that
    is still there afterwards stops start-up (fail closed)."""
    from app.companion.release_b_backup import replay_forgetting
    report = replay_forgetting(svc)
    if report.get("memories_deleted") or report.get("queued_jobs_deleted"):
        logger.warning("release_b: start-up forgetting replay removed %d memories, %d queued jobs",
                       report.get("memories_deleted", 0), report.get("queued_jobs_deleted", 0))


def _clear_pg_store_caches() -> None:
    from app.companion import memory_lab
    from app.routes import release_b_config

    release_b_config.install_config_store(None)
    memory_lab.configure_release_b_store(None)


def start(scheduler_enabled: bool, **build_kwargs) -> ReleaseBServices | None:
    """Called from the app's lifespan. Raises when switched on but not fully configured."""
    global _services
    if not runtime_enabled():
        return None
    from app.companion import release_b_runtime
    from app.routes import release_b_config

    svc = build(**build_kwargs)
    try:
        release_b_config.install_config_store(svc.config_store)   # routes and runtime share one store
        _recover_cutovers(svc)
        _replay_forgetting(svc)
    except Exception:
        if svc.pg is not None:
            _clear_pg_store_caches()
        svc.close()
        raise
    release_b_runtime.install_runtime(svc.runtime, pilot=svc.pilot)
    if scheduler_enabled:
        svc.tasks = [asyncio.create_task(_worker(svc)), asyncio.create_task(_retention(svc))]
        if svc.pg is not None:
            svc.tasks.append(asyncio.create_task(_recover_spending(svc), name="release-b-spend-recovery"))
    _services = svc
    logger.info("release_b: runtime started (workers %s)", "on" if svc.tasks else "off")
    return svc


def erase_tenant(svc: ReleaseBServices, tenant_id: str) -> int:
    """A deleted client: memories (every engine), queued chat text and its stored keys.
    Spend and audit records stay: they are billing history and hold no chat text or key."""
    removed = svc.service.erase_tenant(tenant_id)
    admin = None
    for ref in svc.config_store.list_credential_refs_internal(tenant_id):
        if ref.status == "active" and not ref.revoked_at:
            from app.companion.agent_config import Actor
            admin = admin or Actor(user_id="system:client_deleted", role="system_admin")
            svc.vault.revoke_credential(tenant_id=tenant_id, cred_id=ref.id, actor=admin)   # deletes the secret
    return removed


def start_or_stay_off(scheduler_enabled: bool) -> ReleaseBServices | None:
    """The lifespan's entry: a Release B start-up problem (missing key or folder, mem0ai not installed on
    this server) must not take the whole backend down for every client. Release B stays off and says so;
    its agents then answer "configuration unavailable" (never a legacy reply) and legacy agents carry on."""
    try:
        return start(scheduler_enabled)
    except Exception as exc:
        from app.companion import release_b_runtime
        from app.routes import release_b_config
        release_b_runtime.install_runtime(None)
        release_b_config.install_migration_service(None)
        logger.error("release_b: NOT started, Release B agents will answer 'unavailable': %s: %s",
                     type(exc).__name__, str(exc)[:300])
        return None


async def stop() -> None:
    global _services
    svc, _services = _services, None
    if svc is None:
        return
    from app.companion import release_b_runtime
    from app.routes import release_b_config
    release_b_runtime.install_runtime(None)
    release_b_config.install_migration_service(None)
    for task in svc.tasks:
        task.cancel()
    for task in svc.tasks:
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    if svc.pg is not None:
        _clear_pg_store_caches()
    await asyncio.to_thread(svc.close)
