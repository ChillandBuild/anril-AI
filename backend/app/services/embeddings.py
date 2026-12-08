import asyncio
import logging
import time

import httpx

from app.config_dynamic import require_tenant_setting
from app.services.token_meter import record_embedding_tokens

logger = logging.getLogger(__name__)

_JINA_URL = "https://api.jina.ai/v1/embeddings"
_MODEL = "jina-embeddings-v3"
EMBED_DIM = 512  # Matryoshka-truncated; matches knowledge_chunks.embedding vector(512)
_MAX_BATCH = 100
_METER_PURPOSE = "embed_knowledge"  # AI Spend page: knowledge, situations and catalog search

# Jina task types tune the embedding for its role (asymmetric retrieval).
_TASK_DOCUMENT = "retrieval.passage"
_TASK_QUERY = "retrieval.query"

# Jina's free tier allows 2 concurrent requests per key. Past that it answers 429 and
# retrieval silently fell back to pasting every document into the prompt whenever a
# few leads messaged at once. Queue locally instead, and retry a 429 briefly.
# Per process: with several workers the limit can still be exceeded, hence the retry.
_JINA_CONCURRENCY = 2
_JINA_RETRY_DELAYS = (0.5, 1.5)
_jina_slots = asyncio.Semaphore(_JINA_CONCURRENCY)


class EmbeddingError(RuntimeError):
    """Raised when the embedding provider is unavailable or returns a bad shape."""


async def _post_with_retry(headers: dict, payload: dict) -> httpx.Response:
    """POST to Jina inside the local concurrency limit, retrying only on 429."""
    resp = None
    for delay in (0.0, *_JINA_RETRY_DELAYS):
        if delay:
            await asyncio.sleep(delay)
        async with _jina_slots:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(_JINA_URL, headers=headers, json=payload)
        if resp.status_code != 429:
            return resp
        logger.warning("Jina 429 (concurrency), retrying")
    return resp


async def _call_jina(inputs: list[str], task: str, tenant_id: str | None) -> list[list[float]]:
    """No fallback to a platform key -- every client gets their own jina_api_key, same
    policy as every other AI provider (operator decision, see decisions/log.md)."""
    try:
        api_key = require_tenant_setting("jina_api_key", tenant_id)
    except RuntimeError as e:
        raise EmbeddingError(str(e)) from e
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": _MODEL,
        "task": task,
        "dimensions": EMBED_DIM,
        "input": inputs,
    }
    resp = await _post_with_retry(headers, payload)
    if resp.status_code != 200:
        raise EmbeddingError(f"Jina {resp.status_code}: {resp.text[:300]}")
    body = resp.json() or {}
    record_embedding_tokens(tenant_id, _METER_PURPOSE, "jina", _MODEL, (body.get("usage") or {}).get("total_tokens"))
    rows = body.get("data") or []
    ordered = sorted(rows, key=lambda r: r.get("index", 0))
    vectors = [r["embedding"] for r in ordered]
    if len(vectors) != len(inputs):
        raise EmbeddingError(f"Jina returned {len(vectors)} vectors for {len(inputs)} inputs")
    # Guard against silent dim drift — the DB column is vector(512), so a wrong-dim vector
    # would fail every insert and mask RAG behind the full-text fallback.
    bad = next((len(v) for v in vectors if len(v) != EMBED_DIM), None)
    if bad is not None:
        raise EmbeddingError(f"Jina returned dim {bad}, expected {EMBED_DIM} — check model/dimensions")
    return vectors


async def embed_texts(texts: list[str], input_type: str = "document", tenant_id: str | None = None) -> list[list[float]]:
    """Embed a batch of documents/chunks. Splits into provider-safe batches."""
    clean = [t for t in (s.strip() for s in texts) if t]
    if not clean:
        return []
    task = _TASK_QUERY if input_type == "query" else _TASK_DOCUMENT
    out: list[list[float]] = []
    for i in range(0, len(clean), _MAX_BATCH):
        out.extend(await _call_jina(clean[i : i + _MAX_BATCH], task, tenant_id))
    return out


# One customer message is embedded by knowledge search and again by situation matching in the same
# reply. A short cache, keyed per tenant (each tenant has its own Jina key), makes that one Jina call.
_QUERY_CACHE_TTL = 60.0
_QUERY_CACHE_MAX = 256
_query_cache: dict[tuple[str | None, str], tuple[float, list[float]]] = {}


def clear_query_cache() -> None:
    _query_cache.clear()


async def embed_query(text: str, tenant_id: str | None = None) -> list[float]:
    """Embed a single search query (query task tunes for asymmetric retrieval).
    Successful results are cached for 60 seconds per (tenant, text); failures are never cached."""
    clean = text.strip()
    key = (tenant_id, clean)
    now = time.monotonic()
    hit = _query_cache.get(key)
    if hit and now - hit[0] < _QUERY_CACHE_TTL:
        return list(hit[1])
    vectors = await _call_jina([clean], _TASK_QUERY, tenant_id)
    vector = vectors[0]
    for k in [k for k, (at, _) in _query_cache.items() if now - at >= _QUERY_CACHE_TTL]:
        del _query_cache[k]
    while len(_query_cache) >= _QUERY_CACHE_MAX:
        del _query_cache[next(iter(_query_cache))]   # dicts keep insertion order: oldest first
    _query_cache[key] = (now, list(vector))
    return vector


def to_pgvector(embedding: list[float]) -> str:
    """Serialize a float list to a pgvector literal string for ::vector casts."""
    return "[" + ",".join(repr(float(x)) for x in embedding) + "]"
