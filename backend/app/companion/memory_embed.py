"""Embeddings for companion long-term memory search (companion_memory_chunks.embedding, vector(768)).

Two providers, picked by the bake-off in backend/evals/companion_memory/ (decisions log 2026-11-11):
- "gemini": Gemini Embedding 2 with the tenant's gemini_api_key. No task parameter: the text carries
  it ("task: search result | query: …" for a question, "title: none | text: …" for a stored piece).
- "jina": jina-embeddings-v5-text-small with the tenant's jina_api_key (task retrieval.query/passage).
Both give 768 dimensions. Changing MODEL means re-embedding every chunk (the backfill job does it).
A failed call returns None for those texts; the chunk is stored without a vector and the trigram
half of the search still finds it; the hourly job fills the vector in later. Text is never logged.
"""
import asyncio
import logging

import httpx

from app.config_dynamic import require_tenant_setting
from app.services.token_meter import record_embedding_tokens

logger = logging.getLogger(__name__)

MODEL = "gemini"            # bake-off 2026-11-11: gemini 0.882 vs jina 0.816 (best fusion each)
DIM = 768
_GEMINI_MODEL = "gemini-embedding-2"
_GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{_GEMINI_MODEL}:batchEmbedContents"
_JINA_MODEL = "jina-embeddings-v5-text-small"
_JINA_URL = "https://api.jina.ai/v1/embeddings"
_BATCH = 50
_METER_PURPOSE = "embed_companion"  # AI Spend page: companion memory and knowledge
_RETRY_DELAYS = (0.0, 1.0, 3.0)
_slots = asyncio.Semaphore(4)   # per process, so a backfill can't starve the reply path's queries


class MemoryEmbedError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code     # the provider's HTTP status, when it answered


def _gemini_text(text: str, kind: str) -> str:
    return f"task: search result | query: {text}" if kind == "query" else f"title: none | text: {text}"


async def _post(url: str, headers: dict, payload: dict, retries: bool = True) -> dict:
    resp = None
    for delay in (_RETRY_DELAYS if retries else _RETRY_DELAYS[:1]):
        if delay:
            await asyncio.sleep(delay)
        async with _slots:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code not in (429, 500, 502, 503, 504):
            break
    if resp is None or resp.status_code != 200:
        raise MemoryEmbedError(f"embedding HTTP {resp.status_code if resp is not None else 'none'}",
                               resp.status_code if resp is not None else None)
    return resp.json() or {}


async def _gemini(texts: list[str], kind: str, tenant_id: str, retries: bool = True) -> list[list[float]]:
    key = require_tenant_setting("gemini_api_key", tenant_id)
    payload = {"requests": [{"model": f"models/{_GEMINI_MODEL}",
                             "content": {"parts": [{"text": _gemini_text(t, kind)}]},
                             "outputDimensionality": DIM} for t in texts]}
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
    from app.companion import release_b_aux_spend
    if release_b_aux_spend._active(tenant_id) is None:
        data = await _post(_GEMINI_URL, headers, payload, retries)
        record_embedding_tokens(tenant_id, _METER_PURPOSE, "gemini", _GEMINI_MODEL,
                                (data.get("usageMetadata") or {}).get("promptTokenCount"))
    else:
        data = await _booked_attempts(tenant_id, [_gemini_text(t, kind) for t in texts], headers, payload, retries)
    return [e.get("values") or [] for e in data.get("embeddings") or []]


async def _booked_attempts(tenant_id: str, texts: list[str], headers: dict, payload: dict, retries: bool) -> dict:
    """Inside a Release B turn: every HTTP attempt is its own reservation, booked from Google's count, so a
    500 then a 200 books both, a 429 is released, and a 5xx stays held (and stops the retries)."""
    from app.companion import release_b_aux_spend

    async def one() -> dict:
        async with _slots:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(_GEMINI_URL, headers=headers, json=payload)
        if resp.status_code != 200:
            raise MemoryEmbedError(f"embedding HTTP {resp.status_code}", resp.status_code)
        data = resp.json() or {}
        record_embedding_tokens(tenant_id, _METER_PURPOSE, "gemini", _GEMINI_MODEL,
                                (data.get("usageMetadata") or {}).get("promptTokenCount"))
        return data

    last: MemoryEmbedError | None = None
    for delay in (_RETRY_DELAYS if retries else _RETRY_DELAYS[:1]):
        if delay:
            await asyncio.sleep(delay)
        try:
            return await release_b_aux_spend.embedding(tenant_id, _GEMINI_MODEL, texts, 1, one)
        except MemoryEmbedError as exc:
            if exc.status_code not in (429, 500, 502, 503, 504):
                raise
            last = exc
    raise last or MemoryEmbedError("embedding HTTP none")


async def _jina(texts: list[str], kind: str, tenant_id: str, retries: bool = True) -> list[list[float]]:
    from app.companion import release_b_aux_spend
    if release_b_aux_spend._active(tenant_id) is not None:      # no checked Jina price: refused, never free
        release_b_aux_spend._TURN.get().refused.append("pricing_unavailable:jina")
        raise release_b_aux_spend.AuxSpendRefused("pricing_unavailable")
    key = require_tenant_setting("jina_api_key", tenant_id)
    payload = {"model": _JINA_MODEL, "task": "retrieval.query" if kind == "query" else "retrieval.passage",
               "dimensions": DIM, "input": texts}
    data = await _post(_JINA_URL, {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                       payload, retries)
    record_embedding_tokens(tenant_id, _METER_PURPOSE, "jina", _JINA_MODEL, (data.get("usage") or {}).get("total_tokens"))
    return [r.get("embedding") or [] for r in sorted(data.get("data") or [], key=lambda r: r.get("index", 0))]


async def embed(texts: list[str], kind: str, tenant_id: str, model: str | None = None,
                retries: bool = True) -> list[list[float] | None]:
    """kind "query" or "document". One vector (or None on failure) per input text, same order.
    retries=False (the reply path): one attempt, so a struggling API fails fast."""
    call = _jina if (model or MODEL) == "jina" else _gemini
    out: list[list[float] | None] = []
    for i in range(0, len(texts), _BATCH):
        batch = texts[i:i + _BATCH]
        try:
            vectors = await call(batch, kind, tenant_id, retries)
            if len(vectors) != len(batch) or any(len(v) != DIM for v in vectors):
                raise MemoryEmbedError("wrong shape")
            out.extend(vectors)
        except Exception as exc:
            logger.warning("companion memory: embedding failed for %d text(s) (%s)", len(batch),
                           type(exc).__name__)
            out.extend([None] * len(batch))
    return out
