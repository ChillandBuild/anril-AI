import pytest
from app.companion.memory_v3.native_transport import NativeTransport, GeminiEmbeddingTransport
from app.companion.memory_v3.mem0_native import NativeWriterAdapter, NativeEmbedderBridge


def test_all_writer_payloads_forwarded():
    calls = []
    transport = NativeTransport(lambda *args: (calls.append(args) or (200, {'model': 'returned'})))
    for model in NativeWriterAdapter.supported_model_ids():
        writer = NativeWriterAdapter(model, transport=transport)
        payload = writer.build_request([{'role': 'user', 'content': 'hello'}])
        assert transport(writer.provider, payload, 5) == (200, {'model': 'returned'})
        assert calls[-1][1] == payload
        with pytest.raises(ValueError):
            transport('wrong', payload, 5)


def test_embedding_bridge_and_error():
    calls = []
    def request(*args):
        calls.append(args)
        return 200, {'embedding': {'values': [0.1] * 768}, 'model': 'gemini-embedding-2', 'provider': 'google', 'usageMetadata': {'promptTokenCount': 3}}
    bridge = NativeEmbedderBridge(GeminiEmbeddingTransport(request))
    assert len(bridge.embed_query('hi')) == 768
    assert "taskType" not in calls[0][1]
    assert calls[0][1]["content"]["parts"][0]["text"] == "task: search result | query: hi"
    with pytest.raises(RuntimeError):
        GeminiEmbeddingTransport(lambda *args: (500, {}))('hi', 'RETRIEVAL_QUERY')


def test_reserved_output_limit_reaches_transport(tmp_path):
    from tests.test_shared_spend_integration import _make_ledger_guard, _ok_openrouter_body, WRITER_MODEL
    _, guard = _make_ledger_guard(tmp_path)
    payloads = []

    def request(path, body, timeout):
        payloads.append(body)
        return _ok_openrouter_body(WRITER_MODEL)

    writer = NativeWriterAdapter(WRITER_MODEL, transport=NativeTransport(request), spend_guard=guard)
    writer.generate_response([{"role": "user", "content": "hello"}])
    assert payloads[0]["max_tokens"] == 800
