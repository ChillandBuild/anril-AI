"""Offline provider transports using an explicitly injected request callable."""
from .shared.registry import Registry, EMBEDDING_MODEL, EMBEDDING_DIMS


class NativeTransport:
    def __init__(self, request, registry=None):
        if not callable(request):
            raise TypeError('request must be callable')
        self.request = request
        self.registry = registry or Registry()

    def __call__(self, provider, payload, timeout):
        spec = self.registry.get(payload.get('model'))
        if not spec.enabled or spec.provider != provider:
            raise ValueError('provider_model_mismatch')
        if provider == 'openrouter':
            path = '/api/v1/chat/completions'
        elif provider == 'google':
            path = f'/v1beta/models/{spec.model_id}:generateContent'
        else:
            raise ValueError('unsupported_provider')
        return self.request(path, payload, timeout)


class GeminiEmbeddingTransport:
    def __init__(self, request, timeout=60):
        if not callable(request):
            raise TypeError('request must be callable')
        self.request, self.timeout = request, timeout

    def __call__(self, text, task_type):
        if task_type not in ('RETRIEVAL_DOCUMENT', 'RETRIEVAL_QUERY'):
            raise ValueError('unsupported_embedding_task')
        from .provider_http import embedding_text
        payload = {"model": f"models/{EMBEDDING_MODEL}", "content": {"parts": [
            {"text": embedding_text(text, task_type)}]}, "outputDimensionality": EMBEDDING_DIMS}
        status, body = self.request(f'/v1beta/models/{EMBEDDING_MODEL}:embedContent', payload, self.timeout)
        if status != 200 or not isinstance(body, dict) or body.get('error') is not None:
            raise RuntimeError(f'embedding_provider_error:{status}')
        embedding = body.get('embedding')
        if not isinstance(embedding, dict) or 'values' not in embedding:
            raise RuntimeError('invalid_embedding_response')
        usage = body.get('usageMetadata')
        return {'vector': embedding['values'], 'model': body.get('model'), 'provider': body.get('provider'), 'usage': {'embedding_tokens': usage.get('promptTokenCount') if isinstance(usage, dict) else None}}
