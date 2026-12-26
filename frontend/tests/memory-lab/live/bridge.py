"""Standalone loopback fixture. Use only in a clean test process with fake settings."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.companion import memory_lab as lab
from app.routes.developer import get_developer, router


def seed():
    os.environ.update(
        MEMORY_LAB_EVENTS="1", MEMORY_LAB_EVENT_KEY="x" * 32,
        MEMORY_LAB_CONNECTED_TENANTS="b",
        MEMORY_LAB_TENANTS='{"a":"mock","b":"mock","empty":"mock"}',
        MEMORY_LAB_READERS='{"a":["dev"],"b":["dev"],"empty":["dev"]}',
    )
    rows = []
    lab._enqueue = rows.append
    scope = SimpleNamespace(tenant_id="a", agent_id="agent", conversation_id="chat")
    with lab.chat("a", "owner-test:sample"):
        for path in ("unified", "card_v2"):
            lab.emit(scope, "ninai", "writer", "passed", configuration=path,
                     latency=12, tokens={"input": 42}, message="sample")
    scope.tenant_id = "b"
    with lab.chat("b", "synthetic"):
        lab.emit(scope, "mem0_oss", "native_search", "warning", code="no_memory")
    assert len(rows) == 3

    def database(tenant):
        db = MagicMock()

        def execute(_, args):
            name, after, limit = args
            assert tenant == name
            result = MagicMock()
            result.fetchall.return_value = [
                (i, row) for i, row in enumerate(rows, 1)
                if row["tenantId"] == tenant and i > after
            ][:limit]
            return result

        db.__enter__.return_value.execute.side_effect = execute
        return db

    lab._db = database


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if self.headers.get("Authorization") != "Bearer offline-test-token":
            return self.send_error(401)
        if path == "/auth/v1/user":
            status, data = 200, {"id": "dev", "email": "dev@example.test", "role": "authenticated"}
        elif path in {"/api/v1/developer/me", "/api/v1/developer/memory-lab/events"}:
            response = client.get(self.path)
            status, data = response.status_code, response.json()
        else:
            return self.send_error(404)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())


if __name__ == "__main__":
    seed()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/developer")
    app.dependency_overrides[get_developer] = lambda: {"user_id": "dev"}
    print("Fixture PID", os.getpid(), flush=True)
    with TestClient(app) as client, ThreadingHTTPServer(("127.0.0.1", 3422), Handler) as server:
        server.serve_forever()
