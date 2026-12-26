"""Use genuine Mem0 with the Qdrant connection boundary redirected to a test disk."""
from dataclasses import replace

import pytest

from app.companion.memory_v3.mem0_native import Mem0NativeEngine, NativeEmbedderBridge
from app.companion.memory_v3.mem0_storage import DedicatedQdrantConfig, StorageConfigError, dedicated_vector_store
from app.companion.memory_v3.contracts import Scope
from tests.test_mem0_native_runtime_3b import _fake_embed_768, _make_fake_llm

CONFIG = DedicatedQdrantConfig(url="https://test.invalid:6333", collection_name="test_native")


@pytest.mark.parametrize("url", ["http://unsafe.invalid", "https://user:pwd@test.invalid", "https://test.invalid/?key=123", "https://test.invalid/path"])
def test_insecure_or_ambiguous_endpoint_rejected(monkeypatch, url):
    monkeypatch.setenv("QDRANT_API_KEY", "fake")
    with pytest.raises(StorageConfigError):
        dedicated_vector_store(replace(CONFIG, url=url))


def test_missing_secret_has_no_local_fallback(monkeypatch):
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)
    with pytest.raises(StorageConfigError):
        dedicated_vector_store(CONFIG)


def test_remote_selection_restart_and_delete(tmp_path, monkeypatch):
    pytest.importorskip("mem0")
    from mem0.vector_stores import qdrant
    from qdrant_client import QdrantClient

    calls = []
    def connect(**kw):
        assert kw["url"] == CONFIG.url and kw["https"] is True
        assert kw["api_key"] == "synthetic-key" and "path" not in kw
        calls.append(kw["url"])
        return QdrantClient(path=str(tmp_path / "test-service"))

    monkeypatch.setattr(qdrant, "QdrantClient", connect)
    monkeypatch.setenv("QDRANT_API_KEY", "synthetic-key")
    exercise_storage(tmp_path, CONFIG)
    assert len(calls) >= 2


def exercise_storage(tmp_path, config):
    writer, seen = _make_fake_llm({"coffee": ["User likes coffee"]})
    def start(config=config):
        return Mem0NativeEngine(storage_dir=tmp_path / "history", dedicated_storage=config,
                                embedder=NativeEmbedderBridge(_fake_embed_768), llm_fn=writer)
    a = Scope("tenant1", "u", "p", "agent")
    b = Scope("tenant2", "u", "p", "agent")
    engine = start()
    try:
        for scope in (a,b):
            engine.add_messages(scope, [{"role": "user", "content": "I like coffee"}])
        assert "synthetic-key" not in engine._meta_path.read_text()
        assert not engine.qdrant_dir.exists()
    finally:
        engine.close()
    with pytest.raises(ValueError, match="endpoint_sha256"):
        start(replace(config, url="https://different.invalid"))
    engine = start()
    try:
        assert engine.search(a, "coffee")
        engine.delete_scope(a)
        assert not engine.search(a, "coffee")
        assert engine.search(b, "coffee")
        assert len(seen) == 2
    finally:
        engine.close()


def test_deployment_storage_requires_explicit_environment(tmp_path, monkeypatch):
    from app.companion.memory_v3.mem0_storage import open_dedicated_engine
    monkeypatch.setenv("MEM0_STORAGE_ENV", "staging")
    monkeypatch.setenv("MEM0_HISTORY_ROOT", str(tmp_path))
    with pytest.raises(StorageConfigError):
        open_dedicated_engine(environment="production", embedder=None)
    monkeypatch.setenv("MEM0_STORAGE_ENV", "production")
    with pytest.raises(StorageConfigError):
        open_dedicated_engine(environment="production", embedder=None, llm_fn=lambda: None)
