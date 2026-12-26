"""Single-attempt fixed-host HTTPS transports for reserved calls."""
import json
import math

import httpx

from .shared.registry import EMBEDDING_MODEL, EMBEDDING_DIMS
from .shared.spend_guard import SpendGuard


def _post(host, path, headers, payload, timeout):
    # httpx, so the dry-run outbound guard sees it like every other call
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        with client.stream('POST', f'https://{host}{path}', json=payload, headers=headers) as response:
            raw = b''
            for chunk in response.iter_bytes():
                raw += chunk
                if len(raw) > 4_000_000:
                    raise RuntimeError('response_too_large')
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise RuntimeError('invalid_response')
            return response.status_code, body


class _GuardedHTTP:
    def __init__(self, api_key, guard):
        if not isinstance(guard, SpendGuard):
            raise TypeError('guard must be SpendGuard')
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError('api_key required')
        self._key, self._guard = api_key, guard

    def _claim(self, guard, reservation_id, provider, model, kind):
        if guard is not self._guard:
            raise ValueError('guard_mismatch')
        guard.claim_dispatch(reservation_id, provider=provider, model_id=model, kind=kind)


class OpenRouterHTTP(_GuardedHTTP):
    def dispatch_reserved(self, guard, reservation_id, provider, payload, timeout):
        if provider != 'openrouter' or not isinstance(payload, dict):
            raise ValueError('invalid_provider')
        model, settings = payload.get('model'), payload.get('provider')
        if not isinstance(model, str) or not model or not isinstance(settings, dict) or settings.get('allow_fallbacks') is not False:
            raise ValueError('invalid_request')
        if not isinstance(payload.get("max_tokens"), int) or not 0 < payload["max_tokens"] <= 256:
            raise ValueError("A bounded output is mandatory for verification")
        if model != "thinkingmachines/inkling-2-mini":
            raise ValueError("Unpriced billing probe")
        payload = {**payload, "provider": {
            "allow_fallbacks": False, "data_collection": "deny",
            "max_price": {"prompt": 0.10, "completion": 0.40, "request": 0},
        }}
        self._claim(guard, reservation_id, provider, model, 'writer')
        status, body = _post('openrouter.ai', '/api/v1/chat/completions', {'Authorization': 'Bearer ' + self._key, 'Content-Type': 'application/json'}, payload, timeout)
        if status != 200:
            raise RuntimeError(f"unconfirmed_http_{status}")
        if status == 200:
            usage = body.get('usage')
            cost = usage.get('cost') if isinstance(usage, dict) else None
            if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0 or body.get('model') != model:
                raise RuntimeError('unverified_openrouter_billing')
            if 'provider' in body:
                body['upstream_provider'] = body.pop('provider')
        return status, body


class GeminiHTTP(_GuardedHTTP):
    def dispatch_reserved(self, guard, reservation_id, text, task_type):
        if not isinstance(text, str) or task_type not in ('RETRIEVAL_DOCUMENT', 'RETRIEVAL_QUERY'):
            raise ValueError('invalid_embedding_request')
        self._claim(guard, reservation_id, 'google', EMBEDDING_MODEL, 'embedding')
        payload = {"model": f"models/{EMBEDDING_MODEL}", "content": {"parts": [
            {"text": embedding_text(text, task_type)}]}, "outputDimensionality": EMBEDDING_DIMS}
        status, body = _post('generativelanguage.googleapis.com', f'/v1beta/models/{EMBEDDING_MODEL}:embedContent', {'x-goog-api-key': self._key, 'Content-Type': 'application/json'}, payload, 60)
        if status != 200 or body.get('error') is not None:
            raise RuntimeError(f'embedding_provider_error:{status}')
        if body.get("model") not in (None, EMBEDDING_MODEL, "models/" + EMBEDDING_MODEL) or body.get("provider") not in (None, "google"):
            raise RuntimeError("embedding_identity_mismatch")
        usage, embedding = body.get('usageMetadata'), body.get('embedding')
        tokens = usage.get('promptTokenCount') if isinstance(usage, dict) else None
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens <= 0 or not isinstance(embedding, dict) or 'values' not in embedding:
            raise RuntimeError('unverified_embedding_response')
        return {'vector': embedding['values'], 'usage': {'embedding_tokens': tokens}, 'provider': 'google', 'model': EMBEDDING_MODEL, 'identity_provenance': 'configured_google_endpoint', 'reported_model': body.get('model'), 'reported_provider': body.get('provider')}


def embedding_text(text, task_type):
    if task_type == "RETRIEVAL_QUERY":
        return "task: search result | query: " + text
    if task_type == "RETRIEVAL_DOCUMENT":
        return "title: none | text: " + text
    raise ValueError("unsupported embedding task")


class OpenRouterEmbeddingHTTP(_GuardedHTTP):
    """Explicit OpenRouter route for the same fixed embedding model."""

    def dispatch_reserved(self, guard, reservation_id, text, task_type):
        model = "google/" + EMBEDDING_MODEL
        payload = {
            "model": model, "input": embedding_text(text, task_type),
            "dimensions": EMBEDDING_DIMS, "encoding_format": "float",
            "provider": {"allow_fallbacks": False, "data_collection": "deny",
                         "max_price": {"prompt": 0.20, "request": 0}},
        }
        self._claim(guard, reservation_id, "openrouter", EMBEDDING_MODEL, "embedding")
        status, body = _post("openrouter.ai", "/api/v1/embeddings",
                             {"Authorization": "Bearer " + self._key, "Content-Type": "application/json"},
                             payload, 30)
        if status != 200 or body.get("error") or body.get("model") != model:
            raise RuntimeError(f"unverified_embedding_identity_or_status_{status}")
        usage = body.get("usage") or {}
        tokens = usage.get("prompt_tokens")
        cost = usage.get("cost")
        if (type(tokens) is not int or tokens <= 0 or type(cost) not in (int, float)
                or not math.isfinite(cost) or cost < 0 or len(body.get("data", [])) != 1):
            raise RuntimeError("unverified_embedding_charge")
        return {"vector": body["data"][0]["embedding"], "model": EMBEDDING_MODEL,
                "provider": "openrouter", "reported_model": model,
                "usage": {"embedding_tokens": tokens, "cost_usd": cost}}
