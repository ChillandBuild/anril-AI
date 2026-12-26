"""Per-tenant LLM token metering.

Records provider-reported token usage (never estimated) into
tenant_token_usage via the atomic increment_token_usage() RPC
(migration 142), one row per (tenant, IST day, purpose, provider, model).

Same contract as entitlements.meter(): TRACK-ONLY and best-effort — this must
never raise, block, cap, or break the AI call it is metering. Callers must not
branch on it. Called from inside the provider client wrappers
(gemini_client.py) so call sites keep their signatures.
"""
import atexit
import logging
import contextvars
import threading
import time

from app.companion import request_diagnostics

logger = logging.getLogger(__name__)

# Embedding calls share tenant_token_usage but every purpose starts with this,
# so the AI Spend page keeps them out of the LLM totals and shows them apart.
EMBED_PURPOSE_PREFIX = "embed_"


def is_embedding(purpose: str | None) -> bool:
    p = purpose or ""
    if p.startswith(EMBED_PURPOSE_PREFIX):
        return True
    for prefix in ("eval_", "sim_playground_", "sim_"):
        if p.startswith(prefix) and p[len(prefix):].startswith(EMBED_PURPOSE_PREFIX):
            return True
    return False


PRODUCTS = ("sales", "agents", "testing")


def product_of(purpose: str | None) -> str:
    """Which product an LLM purpose belongs to, for the AI Spend page: Anril Agents (the companion
    characters, every purpose "companion_*"), the team's own eval and simulation runs ("eval_*",
    "sim_*"), or Anril Sales (everything else)."""
    p = purpose or ""
    if p.startswith("companion_"):
        return "agents"
    if p.startswith(("eval_", "sim_")):
        return "testing"
    return "sales"


_testing_run = False
_PLAYGROUND_RUN: contextvars.ContextVar[bool] = contextvars.ContextVar("token_playground_run", default=False)


def enter_playground_scope() -> contextvars.Token:
    return _PLAYGROUND_RUN.set(True)


def leave_playground_scope(token: contextvars.Token) -> None:
    _PLAYGROUND_RUN.reset(token)


def mark_process_as_testing() -> None:
    """Called under __main__ by the eval and simulation scripts. They drive the real reply code against
    a real client, so without this their spend would show as that client's Sales or Agents use. From
    now on every LLM call in this process is metered as "eval_<purpose>" (Testing on AI Spend)."""
    global _testing_run
    _testing_run = True


def _metered_purpose(purpose: str | None) -> str | None:
    if _testing_run and product_of(purpose) != "testing":
        return f"eval_{purpose or 'unknown'}"
    if _PLAYGROUND_RUN.get() and product_of(purpose) != "testing":
        return f"sim_playground_{purpose or 'unknown'}"
    return purpose


# Set by app.companion.release_b_aux_spend around one Release B auxiliary call: the raw usage the
# provider reported is appended here (None stays None, never 0), so that call is booked in the ledger.
USAGE_TAP: contextvars.ContextVar[list | None] = contextvars.ContextVar("token_usage_tap", default=None)


def _tap(entry: tuple) -> None:
    tap = USAGE_TAP.get()
    if tap is not None:
        tap.append(entry)


def record_tokens(
    tenant_id: str | None,
    purpose: str,
    provider: str,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
) -> None:
    """Best-effort token metering. Never raises.

    input_tokens/output_tokens come straight from the provider's usage block;
    None (provider omitted the block) still records the call with zero tokens
    so call counts stay trustworthy even if a provider drops the field.
    """
    _tap(("llm", model, input_tokens, output_tokens))
    request_diagnostics.record_usage("llm", input_tokens, output_tokens)
    if not tenant_id:
        return
    try:
        from app.db.supabase import get_supabase

        get_supabase().rpc(
            "increment_token_usage",
            {
                "p_tenant_id": tenant_id,
                "p_purpose": _metered_purpose(purpose),
                "p_provider": provider,
                "p_model": model,
                "p_input_tokens": int(input_tokens or 0),
                "p_output_tokens": int(output_tokens or 0),
            },
        ).execute()
    except Exception as e:
        logger.warning(
            f"token metering failed (tenant={tenant_id}, purpose={purpose}, "
            f"provider={provider}, model={model}): {e}"
        )


def record_embedding_tokens(
    tenant_id: str | None,
    purpose: str,
    provider: str,
    model: str,
    tokens: int | None,
) -> None:
    """Meter one embedding request (input tokens only; embeddings have no output).

    Never touches the database here: calls are added up in memory per (client, IST day,
    purpose, provider, model) and a background thread writes them every few seconds with
    add_token_usage_batch (migration 385). Embeddings run on every reply and in large backfills, so
    one write per call would queue thousands of DB round trips and rewrite one hot row per
    client. The IST day is taken now, at call time. Never raises."""
    _tap(("embedding", model, tokens, 0))
    request_diagnostics.record_usage("embedding", tokens)
    if not tenant_id:
        logger.warning(f"embedding call not metered: no tenant (purpose={purpose}, model={model})")
        return
    try:
        if not is_embedding(purpose):
            purpose = EMBED_PURPOSE_PREFIX + purpose
        purpose = _metered_purpose(purpose) or purpose
        key = (tenant_id, _ist_today(), purpose, provider, model)
        with _lock:
            bucket = _pending.setdefault(key, [0, 0])
            bucket[0] += 1
            bucket[1] += int(tokens or 0)
        _ensure_flusher()
    except Exception as e:
        logger.warning(f"embedding metering failed (tenant={tenant_id}, purpose={purpose}): {e}")


_FLUSH_SECONDS = 5.0
_MAX_PENDING_KEYS = 50_000          # a failing DB must not grow memory forever
_WRITE_BATCH = 500                  # rows per add_token_usage_batch call
_pending: dict[tuple[str, str, str, str, str], list[int]] = {}
_lock = threading.Lock()
_flusher: threading.Thread | None = None


def _ist_today() -> str:
    from app.services.reports_common import today_ist   # lazy: reports_common pulls in FastAPI deps

    return today_ist().isoformat()


def flush_embedding_usage() -> int:
    """Write everything added up so far, _WRITE_BATCH rows per add_token_usage_batch call; returns
    how many rows were sent. A failed call's rows go back into the pending sums (up to
    _MAX_PENDING_KEYS) so the next flush retries them."""
    with _lock:
        batch = list(_pending.items())
        _pending.clear()
    if not batch:
        return 0
    from app.db.supabase import get_supabase

    db = get_supabase()
    for i in range(0, len(batch), _WRITE_BATCH):
        chunk = batch[i:i + _WRITE_BATCH]
        rows = [{"tenant_id": t, "usage_date": d, "purpose": pu, "provider": pr, "model": m,
                 "calls": calls, "input_tokens": tokens, "output_tokens": 0}
                for (t, d, pu, pr, m), (calls, tokens) in chunk]
        try:
            db.rpc("add_token_usage_batch", {"p_rows": rows}).execute()
        except Exception as e:
            logger.warning(f"embedding metering write failed for {len(rows)} row(s): {e}")
            with _lock:
                for key, (calls, tokens) in chunk:
                    if key in _pending or len(_pending) < _MAX_PENDING_KEYS:
                        bucket = _pending.setdefault(key, [0, 0])
                        bucket[0] += calls
                        bucket[1] += tokens
    return len(batch)


def _flush_forever() -> None:
    while True:
        time.sleep(_FLUSH_SECONDS)
        try:
            flush_embedding_usage()
        except Exception as e:  # the thread must never die
            logger.warning(f"embedding metering flush failed: {e}")


def _ensure_flusher() -> None:
    global _flusher
    if _flusher is not None and _flusher.is_alive():
        return
    with _lock:
        if _flusher is not None and _flusher.is_alive():
            return
        _flusher = threading.Thread(target=_flush_forever, name="embedding-meter", daemon=True)
        _flusher.start()


# A deploy stops the process with SIGTERM; uvicorn exits normally, so this writes what is left.
atexit.register(flush_embedding_usage)
