"""Optional, metadata-only Memory Lab events. The chat thread never waits for Postgres."""
from contextlib import contextmanager
from collections import OrderedDict
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import hashlib
import hmac
import json
import logging
import os
import queue
import re
import threading
import time
from uuid import uuid4
from types import SimpleNamespace

from . import playground
from .keys import OWNER_TEST_PREFIX

VERSION = "memory-lab-1"
_log = logging.getLogger(__name__)
_turn = ContextVar("lab_turn", default=None)
_context = ContextVar("lab_origin", default=None)
_recent = OrderedDict()
_recent_lock = threading.Lock()
_note = ContextVar("lab_writer", default=None)
_queue = queue.Queue(maxsize=2048)
_lock = threading.Lock()
_thread = None
_COMMON = set("incoming_message storage reply_context reply_generation reply_validation final_reply".split())
_STAGES = {
    "ninai": _COMMON | set(("retrieval eligibility writer proposals context_assembly evidence_validation "
                            "certainty_validation correction_handling conflict_reconciliation embedding").split()),
    "mem0_oss": _COMMON | {"native_extraction", "native_search", "exact_text_dedup", "advisory_classification"},
}
_REQUIRED = set("tenantId contractVersion engine stage outcome at chatSource traceId".split())
_IDS = {"agentId", "conversationId", "messageId", "memoryId", "traceId"}
FIELDS = _REQUIRED | _IDS | {"configurationVersion", "latencyMs", "modelId", "billingOperationId", "tokens", "error"}
CODES = frozenset("""
empty filler symbols_only unsafe_or_oversized deletion_request eligibility_skipped context_assembly_failed storage_failed
spend_refused writer_rate_limited writer_failed wrong_model_returned truncated_output invalid_response
no_memory_changed certainty_downgraded conflict embedding_failed chart_guard reply_failed empty_reply
native_add_unclear malformed_llm_output search_failed no_memory no_context duplicate no_proposals
reported_about_someone_else permanence_not_stated one_off_request temporary_mood hypothetical joke
trait_not_stated habit_not_event hedge_dropped not_an_object scope_in_model_output delete_needs_trusted_path
writer_deferred unsupported_type restricted_kind missing_field unknown_source not_user_statement
context_only_source quote_not_in_source unsafe_content subject_not_supported direction_reversed
sensitive_inference_requires_evidence unsupported_detail visit_is_not_a_move planned_move_is_not_a_home
negation_reversed unsupported_behaviour rule_must_be_own
reported_by_someone_else about_a_relative third_person third_person_verb
confirmation_evidence_mismatch behaviour_value_too_long privileged_auto_confirm privileged_consent_override
privileged_external_action privileged_payment_auth privileged_permission_change privileged_private_data_access
privileged_system_override privileged_tenant_policy privileged_tool_trigger other_person_preference_as_self
inference_not_stated habit_as_appointment plan_as_completed joke_as_preference mood_as_trait
past_residence_as_current weather_as_climate trivia_as_personal_fact
""".split())
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")
_OPERATION = re.compile(r"[0-9a-f]{32}-[a-zA-Z0-9_-]{1,96}")


def _hash(tenant, name, value):
    key = os.environ["MEMORY_LAB_EVENT_KEY"].encode()
    data = json.dumps([tenant, name, value], separators=(",", ":")).encode()
    return hmac.digest(key, data, "sha256").hex()[:32]


class _Restored(tuple):
    """Trace id from a stored event has already been hashed."""


def erasure_enabled():
    return bool(os.getenv("MEMORY_LAB_TENANTS") or _v2_configured())


def _v2_configured():
    from . import release_b_bootstrap as boot
    return (_release_b_store is not None or os.getenv("MEMORY_LAB_V2_DB")
            or os.getenv(boot.STORAGE_ENV, "").strip().lower() == "postgres"
            or (boot.is_production() and boot.storage_expected()))


def configured(tenant, *, erasing=False):
    if (not erasing and os.getenv("MEMORY_LAB_EVENTS") != "1") or len(os.getenv("MEMORY_LAB_EVENT_KEY", "")) < 32:
        return False
    try:
        tenants = json.loads(os.environ["MEMORY_LAB_TENANTS"])
        return isinstance(tenants, dict) and isinstance(tenants.get(tenant), str) and bool(tenants[tenant])
    except (ValueError, KeyError, TypeError):
        return False


@contextmanager
def chat(tenant, external_user_id):
    origin = None
    if configured(tenant) and isinstance(external_user_id, str) and external_user_id:
        source = "playground" if external_user_id.startswith(OWNER_TEST_PREFIX) else "connected_api"
        if permitted_source(tenant, source):
            origin = (tenant, source, uuid4().hex)
    token = _context.set(origin)
    turn = _turn.set({} if origin else None)
    try:
        yield
    finally:
        _context.reset(token)
        _turn.reset(turn)


def permitted_source(tenant, source):
    return source == "playground" or (
        source == "connected_api" and tenant in os.getenv("MEMORY_LAB_CONNECTED_TENANTS", "").split(",")
    )


def can_read(tenant, user):
    try:
        readers = json.loads(os.environ["MEMORY_LAB_READERS"])[tenant]
        return isinstance(readers, list) and bool(user) and str(user) in readers
    except (KeyError, TypeError, ValueError):
        return False


@contextmanager
def resumed(tenant, saved):
    origin = None
    if (configured(tenant) and isinstance(saved, (tuple, list)) and len(saved) == 3
            and saved[0] == tenant and permitted_source(tenant, saved[1])
            and isinstance(saved[2], str) and len(saved[2]) == 32):
        origin = tuple(saved)
    token = _context.set(origin)
    turn = _turn.set({} if origin else None)
    try:
        yield
    finally:
        _context.reset(token)
        _turn.reset(turn)


def origin_for(tenant):
    if playground.test_agent_id():   # a test setup's turn is never traced
        return None
    origin = _context.get()
    return origin if origin and origin[0] == tenant else None


def emit(scope, engine, stage, outcome, *, origin=None, message=None, latency=None,
         configuration=None, memory=None, code=None, model=None, tokens=None, operation=None,
         conversation_hash=None):
    try:
        if playground.test_agent_id():
            return
        tenant = scope.tenant_id
        origin = origin if origin is not None else origin_for(tenant)
        if not origin or origin[0] != tenant or not configured(tenant):
            return
        if stage not in _STAGES[engine] or outcome not in {"passed", "failed", "warning", "skipped"}:
            return
        if not permitted_source(tenant, origin[1]):
            return
        row = dict(contractVersion=VERSION, tenantId=tenant, engine=engine, stage=stage,
                   outcome=outcome, chatSource=origin[1], at=datetime.now(timezone.utc).isoformat())
        if engine == "ninai":
            row["configurationVersion"] = configuration
        row["traceId"] = origin[2] if isinstance(origin, _Restored) else _hash(tenant, "traceId", origin[2])
        for name, value in (("agentId", scope.agent_id), ("conversationId", scope.conversation_id),
                            ("memoryId", memory), ("messageId", message)):
            if value:
                row[name] = _hash(tenant, name, value)
        if conversation_hash:
            row["conversationId"] = conversation_hash
        if code in CODES:
            row["error"] = {"code": code, "message": code}
        if isinstance(model, str) and _MODEL.fullmatch(model):
            row["modelId"] = model
        if isinstance(operation, str) and _OPERATION.fullmatch(operation):
            row["billingOperationId"] = operation
        if isinstance(tokens, dict):
            counts = {k: v if type(v) is int and v >= 0 else None
                      for k in ("input", "output", "cached") for v in [tokens.get(k)]}
            if any(v is not None for v in counts.values()):
                row["tokens"] = counts
        if latency is not None:
            row["latencyMs"] = max(0, int(latency))
        _check_row(row, tenant)
        if (stage == "final_reply" and configuration == "card_v2" and outcome == "passed"
                and row.get("conversationId") and row.get("messageId")):
            # Bridge the interval until the background event insert commits.
            with _recent_lock:
                key = (tenant, row["agentId"], row["messageId"])
                _recent[key] = (time.monotonic(), row["chatSource"], row["traceId"], row["conversationId"])
                if len(_recent) > 2048:
                    _recent.popitem(last=False)
        _enqueue(row)
    except Exception:
        _log.warning("Memory Lab event dropped")


def bind_turn(tenant, companion, conversation, native):
    state = _turn.get()
    if state is None or not origin_for(tenant) or companion.get("_pilot"):
        return
    if not native:   # only Mem0 turns are recorded; 'ninai' / 'card_v2' rows are history, read only
        return
    state.update(scope=SimpleNamespace(tenant_id=tenant, agent_id=companion["id"],
                                      conversation_id=conversation["id"]),
                 engine="mem0_oss")


def reply_event(stage, outcome, **fields):
    state = _turn.get()
    if state and "scope" in state:
        emit(state["scope"], state["engine"], stage, outcome,
             **fields)


def prompt_memory(ids):
    state = _turn.get()
    if state and state.get("engine") == "mem0_oss":
        state["ids"] = tuple(ids[:20])


def prompt_built(included):
    state = _turn.get()
    if not state or "scope" not in state or state.get("prompt_sent"):
        return
    state["prompt_sent"] = True
    if included:
        for mid in state.get("ids") or (None,):
            reply_event("reply_context", "passed", memory=mid)
    else:
        reply_event("reply_context", "skipped", code="no_context")


@contextmanager
def note_writer(tenant, enabled):
    info = {}
    token = _note.set((tenant, info) if enabled else None)
    try:
        yield info
    finally:
        _note.reset(token)


def note_usage(tenant, purpose, model, usage):
    state = _turn.get()
    note = _note.get()
    try:
        if purpose == "companion_memory" and note and note[0] == tenant:
            target = note[1]
        elif purpose == "companion_reply" and state and origin_for(tenant):
            target = state.setdefault("usage", {})
        else:
            return
        target.update(model=model, tokens={
            "input": usage.get("total_input_tokens"), "output": usage.get("total_output_tokens"),
            "cached": usage.get("total_cached_tokens")})
    except Exception:
        _log.warning("Memory Lab usage unavailable")


def generated(success, latency):
    state = _turn.get()
    if state and "scope" in state:
        reply_event("reply_generation", "passed" if success else "failed", latency=latency,
                    code=None if success else "reply_failed", **state.pop("usage", {}))


def native_stage(stage):
    def decorate(fn):
        @wraps(fn)
        def observed(self, scope, *args, **kwargs):
            if not _context.get():
                return fn(self, scope, *args, **kwargs)
            start = time.monotonic()
            result = None
            _native_usage.set(None)
            try:
                result = fn(self, scope, *args, **kwargs)
                return result
            finally:
                try:
                    elapsed = (time.monotonic() - start) * 1000
                    if stage == "native_search":
                        emit(scope, "mem0_oss", stage, "passed" if result is not None else "failed",
                             latency=elapsed, code="search_failed" if result is None else None)
                    else:
                        _native_result(scope, result or {}, elapsed)
                except Exception:
                    _log.warning("Memory Lab native telemetry dropped")
        return observed
    return decorate


def _enqueue(row):
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_drain, daemon=True, name="memory-lab")
            _thread.start()
    _queue.put_nowait(row)


def _drain():
    while True:
        row = _queue.get()
        try:
            write_event(row)
        except Exception:
            _log.warning("Memory Lab persistence unavailable, event dropped")
        finally:
            _queue.task_done()


@contextmanager
def _db(tenant, *, erasing=False):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    if not configured(tenant, erasing=erasing):
        raise ValueError("Unknown tenant")
    dsn = json.loads(os.environ["MEMORY_LAB_TENANTS"])[tenant]
    params = conninfo_to_dict(dsn)
    if not params.get("host", "").startswith("/") and params.get("sslmode") != "verify-full":
        raise ValueError("Require authenticated TLS")
    with psycopg.connect(dsn, connect_timeout=3, prepare_threshold=None) as db:
        db.execute("SET LOCAL statement_timeout = '2s'")
        db.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        valid = db.execute("""
            SELECT 1 FROM public.mem0_native_role_tenants b
            JOIN pg_catalog.pg_roles r ON r.rolname=b.role_name
            WHERE b.role_name=current_user AND b.tenant_id=%s AND NOT r.rolsuper AND NOT r.rolbypassrls
            AND row_security_active('public.anril_memory_lab_events')""", (tenant,)).fetchone()
        if not valid:
            raise ValueError("Unbound role")
        yield db


def _check_row(row, tenant):
    if (not _REQUIRED <= row.keys() or row.keys() - FIELDS
            or row["tenantId"] != tenant or row["contractVersion"] != VERSION
            or row["stage"] not in _STAGES.get(row["engine"], ())
            or row["outcome"] not in {"passed", "failed", "warning", "skipped"}
            or row["chatSource"] not in {"playground", "connected_api"}
            or any(not re.fullmatch("[a-f0-9]{32}", row[k]) for k in _IDS & row.keys())
            or type(row.get("latencyMs", 0)) is not int or row.get("latencyMs", 0) < 0
            or datetime.fromisoformat(row["at"]).isoformat() != row["at"] or not row["at"].endswith("+00:00")):
        raise ValueError("Invalid Memory Lab event")
    if row["engine"] == "ninai":
        if row.get("configurationVersion") not in {"card_v2", "unified"}:
            raise ValueError("Missing Ninai path")
    elif "configurationVersion" in row:
        raise ValueError("Unexpected path")
    if "error" in row:
        error = row["error"]
        if not isinstance(error, dict) or error.get("code") not in CODES or error != dict.fromkeys(("code", "message"), error["code"]):
            raise ValueError("Unsupported reason")
    if "tokens" in row:
        counts = row["tokens"]
        if (not isinstance(counts, dict) or set(counts) != {"input", "output", "cached"}
                or any(v is not None and (type(v) is not int or v < 0) for v in counts.values())):
            raise ValueError("Invalid usage")
    for field, regex in (("modelId", _MODEL), ("billingOperationId", _OPERATION)):
        if field in row and not regex.fullmatch(row[field]):
            raise ValueError("Invalid identifier")


def write_event(row):
    from psycopg.types.json import Jsonb
    tenant = row["tenantId"]
    _check_row(row, tenant)
    if not permitted_source(tenant, row["chatSource"]):
        return
    with _db(tenant) as db:
        # Serialize allocation and commit for each tenant so a cursor cannot skip a late commit.
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (tenant,))
        # Unscoped children need a committed parent. A deleted or missing parent cannot be replayed.
        if not row.get("agentId"):
            return
        if not row.get("conversationId") and not db.execute("""
            SELECT 1 FROM public.anril_memory_lab_events
            WHERE tenant_id=%s AND payload->>'traceId'=%s AND payload->>'agentId'=%s
            AND payload ? 'conversationId' LIMIT 1""",
            (tenant, row["traceId"], row["agentId"])).fetchone():
            return
        keys = [row.get(k, "") for k in ("conversationId", "traceId", "agentId")]
        if db.execute("""
            SELECT 1 FROM public.anril_lab_erased WHERE tenant_id=%s
            AND (kind='tenant' OR identifier=ANY(%s)) LIMIT 1""", (tenant, keys)).fetchone():
            return
        db.execute("INSERT INTO public.anril_memory_lab_events(tenant_id, payload) VALUES (%s,%s)",
                   (tenant, Jsonb(row)))


def review_key(event):
    """Bind a review to one immutable final event, including tenant, source and trace."""
    payload = {k:v for k,v in event.items() if k not in ("eventId", "verdict")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _attach_reviews(events):
    # Server-owned sidecar for the isolated staging server. MEMORY_LAB_VERDICTS=1 reads the database instead.
    #  No client input, grades in chat events, or work during generation.
    path = os.getenv("MEMORY_LAB_REVIEWS_FILE")
    if not path or not events:
        return
    try:
        with open(path, "rb") as stream:
            raw = stream.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError
        reviews = json.loads(raw)
        if not isinstance(reviews, dict):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        _log.warning("Memory Lab reviews unavailable")
        return
    for event in events:
        if event["stage"] == "final_reply" and event["outcome"] == "passed":
            value = reviews.get(review_key(event))
            if value in ("correct", "incorrect", "inconclusive"):
                event["verdict"] = value


def save_verdicts(tenant, verdicts):
    """For a separate review job, using a reviewer login. All or nothing: {event id: verdict}, one per given answer."""
    if any(v not in ("correct", "incorrect", "inconclusive") for v in verdicts.values()):
        raise ValueError("Unknown verdict")
    with _db(tenant) as db:
        for event_id, verdict in verdicts.items():
            if not db.execute("""
                INSERT INTO public.anril_memory_lab_verdicts (tenant_id,event_id,verdict)
                SELECT tenant_id,id,%s FROM public.anril_memory_lab_events
                WHERE tenant_id=%s AND id=%s AND payload->>'stage'='final_reply' AND payload->>'outcome'='passed'""",
                              (verdict, tenant, int(event_id))).rowcount:
                raise ValueError("Not a delivered answer")


def read_page(tenant, after, limit):
    with _db(tenant) as db:
        rows = db.execute("""
            SELECT id,payload FROM public.anril_memory_lab_events
            WHERE tenant_id=%s AND id>%s AND created_at >= now()-interval '7 days'
            ORDER BY id LIMIT %s""", (tenant, after, limit + 1)).fetchall()
        stored = os.getenv("MEMORY_LAB_VERDICTS") == "1"
        verdicts = dict(db.execute("""
            SELECT event_id,verdict FROM public.anril_memory_lab_verdicts
            WHERE tenant_id=%s AND event_id=ANY(%s)""", (tenant, [i for i, _ in rows])).fetchall()) if stored else {}
    for _, body in rows[:limit]:
        _check_row(body, tenant)
    events = [dict(body, eventId=str(i)) for i, body in rows[:limit]]
    if stored:
        for event in events:
            if int(event["eventId"]) in verdicts:
                event["verdict"] = verdicts[int(event["eventId"])]
    else:
        _attach_reviews(events)
    return dict(contractVersion=VERSION, tenantId=tenant, events=events, hasMore=len(rows) > limit,
                nextCursor=events[-1]["eventId"] if events else str(after))


def lookup_origin(tenant, agent, message):
    """A saved reply is the durable link to its input. Never reconstruct an unknown origin."""
    if not configured(tenant):
        return None
    try:
        with _recent_lock:
            item = _recent.get((tenant, _hash(tenant, "agentId", agent), _hash(tenant, "messageId", message)))
        if item and time.monotonic() - item[0] < 120 and permitted_source(tenant, item[1]):
            return _Restored((tenant, item[1], item[2])), item[3]
        with _db(tenant) as db:
            rows = db.execute("""
                SELECT DISTINCT payload->>'chatSource',payload->>'traceId',payload->>'conversationId'
                FROM public.anril_memory_lab_events
                WHERE tenant_id=%s AND payload->>'messageId'=%s AND payload->>'agentId'=%s
                  AND payload->>'configurationVersion'='card_v2' AND payload->>'stage'='final_reply'
                  AND payload->>'outcome'='passed' AND created_at >= now()-interval '7 days'
                LIMIT 2""", (tenant, _hash(tenant, "messageId", message), _hash(tenant, "agentId", agent))).fetchall()
        if len(rows) == 1:
            source, trace, conversation = rows[0]
            if conversation and permitted_source(tenant, source):
                return _Restored((tenant, source, trace)), conversation
    except Exception:
        _log.warning("Memory Lab origin unavailable")
    return None


class ErasureFailed(RuntimeError):
    pass


def erase(tenant, *, conversations=None, agent=None, tenant_wide=False):
    """Serialize erasure with writes across workers. Keep only opaque suppression keys."""
    if not erasure_enabled():
        return
    try:
        if _v2_configured():
            store = get_release_b_store(erasing=True)
            if store is not None:
                store.erase_scope(tenant, conversations=conversations, agent=agent, tenant_wide=tenant_wide)
        if not os.getenv("MEMORY_LAB_TENANTS"):
            return
        if not configured(tenant, erasing=True):
            if tenant in json.loads(os.environ["MEMORY_LAB_TENANTS"]):
                raise ValueError("Erasure unavailable")
            return
        if tenant_wide:
            kind, ids = "tenant", ["0"*32]
        elif agent:
            kind, ids = "agentId", [_hash(tenant, "agentId", agent)]
        elif conversations:
            kind = "conversationId"
            ids = [_hash(tenant, kind, c) for c in conversations]
        else:
            return
        with _recent_lock:
            for key, (_, _, _, cid) in list(_recent.items()):
                if key[0] == tenant and (tenant_wide or (key[1] in ids if agent else cid in ids)):
                    del _recent[key]
        with _db(tenant, erasing=True) as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (tenant,))
            db.execute("""INSERT INTO public.anril_lab_erased (tenant_id,kind,identifier)
                          SELECT %s,%s,unnest(%s::text[])""", (tenant, kind, ids))
            db.execute("""INSERT INTO public.anril_lab_erased (tenant_id,kind,identifier)
                SELECT DISTINCT tenant_id,'traceId',payload->>'traceId'
                FROM public.anril_memory_lab_events
                WHERE tenant_id=%s AND (%s OR payload->>(%s::text)=ANY(%s))""",
                       (tenant, tenant_wide, kind, ids))
            db.execute("""DELETE FROM public.anril_memory_lab_events e
                WHERE tenant_id=%s AND (%s OR e.payload->>'traceId' IN (
                    SELECT identifier FROM public.anril_lab_erased
                    WHERE tenant_id=%s AND kind='traceId'))""", (tenant, tenant_wide, tenant))
    except Exception as exc:
        _log.error("Memory Lab erasure failed (%s)", type(exc).__name__)
        # The delete must not report success while the Lab still holds the person's events. Every step before
        # and after this can be run again, so the caller simply retries.
        raise ErasureFailed("Memory Lab could not delete its records. Nothing is lost: try the delete again.") from None

_native_usage = ContextVar("lab_native_usage", default=None)


def capture_writer(writer):
    if _context.get():
        try:
            usage = writer.last_usage or {}
            _native_usage.set(dict(model=writer.model_id, tokens={
                k: usage.get(k + "_tokens") for k in ("input", "output", "cached")}))
        except Exception:
            _log.warning("Memory Lab writer metadata unavailable")


def _native_result(scope, result, elapsed):
    status = result.get("native_status")
    outcome, code = ("passed", None) if status in ("ok", "no_memory") else (
        ("failed", "malformed_llm_output") if status == "malformed_llm_output" else ("warning", "native_add_unclear"))
    emit(scope, "mem0_oss", "native_extraction", outcome, latency=elapsed, code=code, **(_native_usage.get() or {}))
    if status == "partial":
        emit(scope, "mem0_oss", "storage", "failed", code="storage_failed")
    elif outcome != "passed":
        return
    items = result.get("results") or []
    if not items:
        emit(scope, "mem0_oss", "storage", "skipped", code="no_memory")
    for item in items:
        mid = item.get("id") or item.get("memory_id") or item.get("native_id")
        emit(scope, "mem0_oss", "storage", "passed", memory=mid)


_release_b_lock = threading.Lock()
_release_b_store = None


def release_b_enabled() -> bool:
    """True when Release B Memory Lab v2 diagnostic recording is explicitly enabled."""
    return os.getenv("MEMORY_LAB_V2") == "1" or os.getenv("MEMORY_LAB_EVENTS") == "1"


def configure_release_b_store(store) -> None:
    """Attach a ReleaseBDiagnosticStore instance for Release B diagnostic persistence."""
    global _release_b_store
    with _release_b_lock:
        _release_b_store = store


def set_release_b_store_for_tests(store) -> None:
    """Test helper to inject or reset the Release B diagnostic store."""
    configure_release_b_store(store)


def get_release_b_store(*, erasing=False):
    """Return the active ReleaseBDiagnosticStore, using PostgreSQL for the deployed runtime."""
    global _release_b_store
    with _release_b_lock:
        if _release_b_store is not None:
            return _release_b_store
        db_path = os.getenv("MEMORY_LAB_V2_DB", "").strip()
        if erasing or release_b_enabled():
            from . import release_b_bootstrap
            from .memory_lab_v2 import ReleaseBDiagnosticStore
            target = release_b_bootstrap.ready_storage_target()
            if target is None and not db_path:
                return None
            _release_b_store = ReleaseBDiagnosticStore(target or db_path)
            return _release_b_store
        return None


def record_release_b_diagnostic(
    record,
    *,
    metadata=None,
    create_blind_batch_id=None,
    assigned_reviewers=None,
) -> bool:
    """Record a metadata-only Release B DiagnosticRecord when Memory Lab v2 is enabled.

    Strictly fail-safe:
    - No-op (returns False) unless explicitly enabled and a store is configured.
    - Never crashes the chat path.
    - Never records plaintext secrets or raw conversational text.
    """
    try:
        if not release_b_enabled():
            return False
        store = get_release_b_store()
        if store is None:
            return False
        from .memory_lab_v2 import DiagnosticRecord, contains_secret_like_text
        if not isinstance(record, DiagnosticRecord):
            _log.warning("Memory Lab v2 diagnostic dropped (invalid record type)")
            return False
        if (os.getenv("MEMORY_LAB_TENANTS")
                and record.source in ("playground", "connected_api")
                and not permitted_source(record.tenant_id, record.source)):
            return False
        serialized = json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":"))
        if contains_secret_like_text(serialized):
            _log.warning("Memory Lab v2 diagnostic dropped (secret-like content)")
            return False
        store.record_turn_diagnostic(
            record,
            metadata=metadata,
            create_blind_batch_id=create_blind_batch_id,
            assigned_reviewers=assigned_reviewers,
        )
        return True
    except Exception:
        _log.warning("Memory Lab v2 diagnostic dropped")
        return False
