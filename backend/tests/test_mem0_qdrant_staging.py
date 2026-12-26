"""Opt-in loopback TLS integration with a temporary Qdrant process and synthetic data."""
import os
from pathlib import Path
import socket
import subprocess
import time

import httpx
import pytest

_HTTP_REQUEST = httpx.HTTPTransport.handle_request

from app.companion.memory_v3.mem0_storage import DedicatedQdrantConfig
from tests.test_mem0_dedicated_storage import exercise_storage


def test_loopback_qdrant_tls(tmp_path, monkeypatch):
    binary = os.getenv("ANRIL_TEST_QDRANT_BINARY")
    if not binary:
        pytest.skip("Set ANRIL_TEST_QDRANT_BINARY to an absolute local Qdrant binary")
    assert Path(binary).is_absolute()
    cert = tmp_path / "cert.pem"
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "key.pem",
        "-out", str(cert), "-days", "1", "-subj", "/CN=localhost", "-addext",
        "subjectAltName=IP:127.0.0.1",
    ], cwd=tmp_path, check=True, capture_output=True)
    with socket.socket() as http, socket.socket() as grpc:
        http.bind(("127.0.0.1", 0))
        grpc.bind(("127.0.0.1", 0))
        addr = http.getsockname()
        grpc_port = grpc.getsockname()[1]
    env = dict(HOME=str(tmp_path), QDRANT__SERVICE__HOST="127.0.0.1",
               QDRANT__SERVICE__HTTP_PORT=str(addr[1]), QDRANT__SERVICE__GRPC_PORT=str(grpc_port),
               QDRANT__SERVICE__API_KEY="synthetic-key", QDRANT__TELEMETRY_DISABLED="true",
               QDRANT__SERVICE__ENABLE_TLS="true", QDRANT__TLS__CERT=str(cert),
               QDRANT__TLS__KEY=str(tmp_path / "key.pem"))
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("QDRANT_API_KEY", "synthetic-key")
    def loopback_only(transport, request):
        if (request.url.scheme, request.url.host, request.url.port) != ("https", *addr):
            raise AssertionError("Unexpected destination in isolated test")
        return _HTTP_REQUEST(transport, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", loopback_only)
    with (tmp_path / "server.log").open("w") as log:
        server = subprocess.Popen([binary], cwd=tmp_path, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                assert server.poll() is None, (tmp_path / "server.log").read_text()[-500:]
                try:
                    with socket.create_connection(addr, timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                pytest.fail("Qdrant failed to start")
            exercise_storage(tmp_path, DedicatedQdrantConfig(
                url=f"https://127.0.0.1:{addr[1]}", collection_name="test_native"))
            from app.companion.memory_v3.mem0_storage import open_dedicated_engine
            from app.companion.memory_v3.mem0_native import NativeEmbedderBridge
            from tests.test_mem0_native_runtime_3b import _fake_embed_768, _make_fake_llm
            from tests.unified_memory_fakes import scope
            monkeypatch.setenv("MEM0_STORAGE_ENV", "staging")
            monkeypatch.setenv("MEM0_HISTORY_ROOT", str(tmp_path))
            monkeypatch.setenv("MEM0_QDRANT_URL", f"https://127.0.0.1:{addr[1]}")
            writer, _ = _make_fake_llm({"coffee": ["User likes coffee"]})
            for first in (True, False):
                engine = open_dedicated_engine(environment="staging",
                                               embedder=NativeEmbedderBridge(_fake_embed_768), llm_fn=writer)
                try:
                    if first:
                        engine.add_messages(scope(), "I like coffee")
                    assert engine.search(scope(), "coffee")
                finally:
                    engine.close()
            # Memory switched off, storage still there: no model may run, and deleting must still work.
            engine = open_dedicated_engine(environment="staging", embedder=None, erase_only=True)
            try:
                assert engine.add_messages(scope(), "I like tea")["native_status"] == "error"
                assert len(engine.get_all(scope())) == 1
                engine.delete_scope(scope())
                assert engine.get_all(scope()) == []
            finally:
                engine.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=8)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
