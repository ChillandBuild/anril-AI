"""Local Memory Lab integration. Run only in a dedicated staging process."""
import json
import os
import secrets
import signal
import subprocess
import tempfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from app.companion import memory_lab as lab

_DRAFT = Path(__file__).resolve().parents[2] / "supabase" / "migrations_draft"
_active = False


@contextmanager
def staging_feed(root: Path, *, retain_key=False):
    """Collect Playground events into a temporary Unix-socket-only database."""
    global _active
    if _active or any(k.startswith("PG") for k in os.environ):
        raise RuntimeError("Use a fresh staging process without PostgreSQL overrides")
    root.mkdir(parents=True, exist_ok=True)
    event_key = secrets.token_hex(32)
    if retain_key:
        key_path = root/".event-key"
        if key_path.exists():
            if key_path.is_symlink() or key_path.stat().st_mode & 0o077:
                raise RuntimeError("Unsafe staging key permissions")
            event_key = key_path.read_text()
        else:
            with os.fdopen(os.open(key_path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as stream:
                stream.write(event_key)
    # macOS limits socket path length. Use a private, short-lived path under /tmp.
    with tempfile.TemporaryDirectory(prefix="anrilpg-", dir="/tmp") as tmp:
        data = str(Path(tmp) / "data")

        def run(*args):
            subprocess.run(args, check=True, capture_output=True, text=True)

        run("initdb", "-D", data, "-A", "trust", "-U", "lab_owner")
        ctl = ("pg_ctl", "-D", data, "-w")
        psql = ("psql", "-X", "-h", tmp, "-d", "postgres", "-U", "lab_owner",
                "-v", "ON_ERROR_STOP=1")
        try:
            run(*ctl, "-o", f"-k {tmp} -c listen_addresses=''", "-l", tmp + "/log", "start")
            run(*psql, "-c", "CREATE ROLE anon; CREATE ROLE authenticated; "
                "CREATE ROLE service_role; CREATE ROLE trusted LOGIN")
            for script in ("DRAFT_mem0_native_runtime.sql", "DRAFT_memory_lab_events.sql"):
                run(*psql, "-f", str(_DRAFT / script))
            run(*psql, "-c", """
                INSERT INTO mem0_native_role_tenants VALUES ('trusted','a');
                GRANT SELECT ON mem0_native_role_tenants TO trusted;
                GRANT SELECT, INSERT (tenant_id,payload) ON anril_memory_lab_events TO trusted;
                GRANT SELECT ON anril_lab_erased TO trusted;
            """)
            config = {
                "MEMORY_LAB_EVENTS": "1",
                "MEMORY_LAB_EVENT_KEY": event_key,
                "MEMORY_LAB_TENANTS": json.dumps({"a": f"host={tmp} dbname=postgres user=trusted"}),
                "MEMORY_LAB_READERS": '{"a":["dev"]}',
                "MEMORY_LAB_CONNECTED_TENANTS": "",
            }
            old = {k: os.getenv(k) for k in config}
            os.environ.update(config)
            try:
                lab.read_page("a", 0, 1)
                _active = True
                yield lab
            finally:
                _active = False
                lab._queue.join()
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        finally:
            if Path(data, "postmaster.pid").exists():
                run(*ctl, "-m", "fast", "stop")


def serve(port=3422):
    """Expose only the two developer reads with a synthetic local sign-in."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routes.developer import get_developer, router

    if not _active:
        raise RuntimeError("The disposable database must be active")
    lab._queue.join()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/developer")
    app.dependency_overrides[get_developer] = lambda: {"user_id": "dev"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            if self.headers.get("Authorization") != "Bearer offline-test-token":
                return self.send_error(401)
            if url.path == "/auth/v1/user":
                status, body = 200, b'{"id":"dev","email":"dev@example.test","role":"authenticated"}'
            elif url.path in {"/api/v1/developer/me", "/api/v1/developer/memory-lab/events"}:
                response = client.get(url.path + "?" + url.query)
                status, body = response.status_code, response.content
            else:
                return self.send_error(404)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def stop(*_):
        raise KeyboardInterrupt

    with TestClient(app) as client, ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        previous = signal.signal(signal.SIGTERM, stop)
        try:
            print(f"Staging feed ready on 127.0.0.1:{port}, PID {os.getpid()}", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            signal.signal(signal.SIGTERM, previous)
