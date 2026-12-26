"""serve.py plus Memory Lab v2 for the Release B screenshot checks. Test-only, fully offline.

The only fake beyond serve.py is the model provider: Release B's HTTP adapters get scripted answers, so the
real Mem0 engine, gateway, ledger, test-chat route and Memory Lab recording all run. Run from backend/:
  python -m tests.e2e_harness.serve_memory_lab
"""
import json
import os
import socket
import sys

from tests.e2e_harness import serve

DEVELOPER = serve.U_ADMIN
TEST_PERSON = f"owner-test:{serve.U_OWNER_A}"   # who the dashboard test chat talks as
ANSWER = "Filter coffee, no sugar."


def _lab_environment(root) -> None:
    from app.companion import config_catalog as catalog

    os.environ.update({
        "MEMORY_LAB_V2": "1", "MEMORY_LAB_EVENTS": "1", "MEMORY_LAB_EVENT_KEY": "e2e-lab-" * 5,
        # A dead loopback address: the older Postgres event log is not under test and must reach nothing.
        "MEMORY_LAB_TENANTS": json.dumps({serve.T_A: "postgresql://x@127.0.0.1:9/x?sslmode=verify-full"}),
        "MEMORY_LAB_READERS": json.dumps({serve.T_A: [DEVELOPER]}),
        "MEMORY_LAB_V2_DB": str(root / "memory-lab-v2.sqlite3"),
        "ANRIL_RELEASE_B_EMBED_USD_PER_1M": str(catalog.EMBEDDING_TEXT_USD_PER_1M),
        "ANRIL_RELEASE_B_PILOT_TENANTS": json.dumps([serve.T_A]),
    })


def _block_name_lookups() -> None:
    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if host not in (None, "127.0.0.1", "::1", "localhost"):
            print(f"E2E-NETWORK-BLOCKED lookup {host}", flush=True)
            raise socket.gaierror("e2e harness: only loopback is allowed")
        return real(host, *args, **kwargs)

    socket.getaddrinfo = getaddrinfo


def _scripted_provider():
    import httpx

    from tests.test_release_b_startup import Network

    class Provider(Network):
        """The test writer replies, plus a plain sentence for reply calls."""

        def handler(self, req):
            if ":embedContent" in str(req.url):
                return super().handler(req)
            body = json.loads(req.content)
            answered = super().handler(req)
            if "embeddings" in str(req.url):
                return answered
            messages = body["messages"]
            is_mem0_writer = "## New Messages" in str(messages[-1]["content"])
            if is_mem0_writer:
                return answered
            data = answered.json()
            data["choices"][0]["message"]["content"] = ANSWER
            return httpx.Response(200, json=data)

    return Provider()


def _lab_routes(app) -> None:
    from app.companion import memory_lab, release_b_bootstrap, store
    from app.companion.models import CompanionSettings
    from app.db import supabase
    from tests.test_release_b_gateway import ADMIN, OWNER_A, _policy
    from app.companion.agent_config import UNITS_PER_USD, Actor

    async def setup():
        """One synthetic business with a Mem0 character, ready to remember."""
        import uuid

        svc = release_b_bootstrap.services()
        tenant = serve.T_A
        svc.config_store.put_policy(_policy(tenant, daily_limit_usd_pico=2 * UNITS_PER_USD), ADMIN)
        for route in ("openrouter", "openrouter_standard", "google_byok"):
            svc.vault.store_credential(tenant_id=tenant, owner_type="anril_managed", provider="openrouter",
                                       route_id=route, plaintext_key="sk-or-test-only-1234", actor=ADMIN)
        # Embeddings use the fixed direct_google route (config_catalog.FIXED_EMBEDDING_DEFAULT_ROUTE): a fake key,
        # as tests/test_release_b_startup.py::_register_keys does. Without it every reply fails closed with 400.
        svc.vault.store_credential(tenant_id=tenant, owner_type="anril_managed", provider="google",
                                   route_id="direct_google", plaintext_key="google-direct-test-only-5678", actor=ADMIN)
        await store.find_or_create_end_user(tenant, TEST_PERSON)
        owner = Actor(user_id=serve.U_OWNER_A, role=OWNER_A.role, tenant_id=tenant)
        agents = {}
        for engine, name in (("mem0_oss", "Mem0 Meena"),):
            agent_id = str(uuid.uuid4())
            row = CompanionSettings(name=name, status="draft").model_dump(mode="json")
            row.update(id=agent_id, tenant_id=tenant, memory_engine="card", archived_at=None,
                       created_at="2026-12-02T00:00:00+00:00", updated_at="2026-12-02T00:00:00+00:00")
            supabase.get_supabase().table("companions").insert(row).execute()
            svc.config_store.create_agent_config(tenant, agent_id, owner, overrides={
                "engine": engine, "writer_model_id": "openai/gpt-6-luna",
                "reply_model_id": "deepseek/deepseek-v4.1-flash-1214"})
            agents[engine] = agent_id
        return agents

    def run_writer():
        """The scheduler is off here, so run the queued memory saves the way the worker does."""
        svc = release_b_bootstrap.services()
        done = []
        for _ in range(10):
            result = svc.service.run_once("w-lab")
            if result.status == "idle":
                break
            done.append({"status": result.status, "code": getattr(result, "code", None)})
        return {"runs": done}

    def records():
        return {"items": memory_lab.get_release_b_store().list_diagnostics(tenant_id=serve.T_A, limit=200)}

    app.add_api_route("/__e2e/lab/setup", setup, methods=["POST"])
    app.add_api_route("/__e2e/lab/run-writer", run_writer, methods=["POST"])
    app.add_api_route("/__e2e/lab/records", records, methods=["GET"])


def main() -> None:
    sys.path[:0] = [str(serve.BACKEND), str(serve.BACKEND / "tests")]
    if serve.MEM0_SITE:
        sys.path.append(serve.MEM0_SITE)
    root = serve._clean_environment()
    _lab_environment(root)
    serve._block_network()
    _block_name_lookups()

    import httpx
    import uvicorn

    from app.companion import release_b_bootstrap
    from app.main import app
    from app.services import outbound_guard

    provider = _scripted_provider()
    real_build = release_b_bootstrap.build

    def build(**kwargs):
        kwargs["http_transports"] = {
            "openrouter": httpx.MockTransport(provider.handler),
            "google": httpx.MockTransport(provider.handler),
        }
        return real_build(**kwargs)

    release_b_bootstrap.build = build
    # Dry-run would swallow the model calls before they reach the scripted transport. Allow these hosts in
    # this process only: no real transport can reach it (sockets and name lookups are loopback-only).
    outbound_guard._SAFE_HOSTS = outbound_guard._SAFE_HOSTS | {"openrouter.ai", "generativelanguage.googleapis.com"}

    db = serve._seed()
    db.add("developers", user_id=DEVELOPER)
    serve._patch_database(db)
    serve._harness_routes(app)
    _lab_routes(app)
    uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=serve.PORT, log_level="info")).run()


if __name__ == "__main__":
    main()
