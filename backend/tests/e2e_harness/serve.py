"""Offline backend for the signed-in Release B browser checks. Test-only.

The real app, real JWT verification and real Release B start-up; only the database is the in-memory
FakeSupabase. Every non-loopback connection is refused. Run from backend/:
  python -m tests.e2e_harness.serve
"""
import base64
import os
import socket
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
# mem0ai and qdrant-client come from this worktree's own backend/.venv (requirements-memory-pilot.txt).
# E2E_MEM0_SITE optionally adds one more site-packages folder; nothing outside this checkout is assumed.
MEM0_SITE = os.environ.get("E2E_MEM0_SITE")
JWT_SECRET = os.environ.get("E2E_JWT_SECRET") or "e2e-test-only-jwt-secret-not-used-anywhere-else"
WEB_ORIGIN = os.environ.get("E2E_WEB_ORIGIN") or "http://127.0.0.1:3422"
PORT = int(os.environ.get("E2E_API_PORT") or 8765)

T_A, T_B = "aaaaaaaa-0000-4000-8000-000000000001", "bbbbbbbb-0000-4000-8000-000000000002"
U_ADMIN = "11111111-0000-4000-8000-000000000001"
U_OWNER_A = "22222222-0000-4000-8000-000000000002"
U_OWNER_B = "33333333-0000-4000-8000-000000000003"


def _block_network() -> None:
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and str(address[0]) not in ("127.0.0.1", "::1", "localhost"):
            print(f"E2E-NETWORK-BLOCKED {address[0]}", flush=True)
            raise ConnectionRefusedError("e2e harness: only loopback is allowed")

    def connect(sock, address):
        check(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        check(sock, address)
        return real_connect_ex(sock, address)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex


def _clean_environment() -> Path:
    keep = {k: os.environ[k] for k in ("PATH", "TMPDIR") if k in os.environ}
    os.environ.clear()
    os.environ.update(keep)
    root = Path(tempfile.mkdtemp(prefix="anril-e2e-")).resolve()
    os.environ.update({
        "HOME": str(root), "PYTHONUTF8": "1", "MEM0_DIR": str(root / "mem0-home"),
        "MEM0_TELEMETRY": "False", "HF_HUB_OFFLINE": "1", "ANONYMIZED_TELEMETRY": "False",
        "SUPABASE_URL": "http://127.0.0.1:9", "SUPABASE_SERVICE_KEY": "e2e-dead",
        "SUPABASE_JWT_SECRET": JWT_SECRET, "SCHEDULER_ENABLED": "false", "OUTBOUND_MODE": "dry_run",
        "FRONTEND_URL": WEB_ORIGIN,
        "ANRIL_RELEASE_B_RUNTIME_ENABLED": "1",
        "ANRIL_RELEASE_B_EMBED_USD_PER_1M": "0.20",
        "ANRIL_RELEASE_B_DATA_DIR": str(root / "release-b"),
        "ANRIL_RELEASE_B_SECRET_KEY": base64.b64encode(b"e2e-test-key-32-bytes-long-000000"[:32]).decode(),
    })
    # config.py reads a relative ".env": start from an empty directory so no real one is ever loaded.
    os.chdir(root)
    return root


def _seed():
    from fake_supabase import FakeSupabase

    db = FakeSupabase()
    for tid, name in ((T_A, "Business A Traders"), (T_B, "Business B Clinic")):
        db.add("tenants", id=tid, name=name, business_name=name, status="active",
               created_at="2026-12-01T00:00:00+00:00", onboarding_completed=True)
    for tid, uid, name in ((T_A, U_OWNER_A, "Owner A"), (T_B, U_OWNER_B, "Owner B")):
        db.add("tenant_users", tenant_id=tid, user_id=uid, role="owner", role_id=None, full_name=name)
    for tid in (T_A, T_B):
        # The dashboard only lets a business with an active plan past its home page.
        db.add("tenant_subscriptions", tenant_id=tid, status="active", mrr=0, period_start="2026-12-01",
               period_end="2027-01-01", anchor_day=1)
        db.add("tenant_subscription_items", tenant_id=tid, feature_key="whatsapp", quantity=1, unit_price_snapshot=0)
    db.add("system_admins", user_id=U_ADMIN)
    # SQL functions behind the dashboard home: a new business has no rows.
    from app.db.supabase import READ_ONLY_RPCS
    for rpc_name in READ_ONLY_RPCS:
        db.rpc_handlers.setdefault(rpc_name, lambda params: [])
    return db


def _patch_database(db) -> None:
    for module in list(sys.modules.values()):
        name = getattr(module, "__name__", "")
        if name.startswith("app.") and callable(getattr(module, "get_supabase", None)):
            module.get_supabase = lambda: db


def _harness_routes(app) -> None:
    from fastapi import HTTPException

    from app.companion import release_b_bootstrap
    from app.routes.release_b_config import get_config_store

    seeded = False

    def ready():
        nonlocal seeded
        if release_b_bootstrap.services() is None:
            raise HTTPException(status_code=503, detail="Release B not started")
        if not seeded:
            seed_synthetic_credentials()
            seeded = True
        return {"ready": True}

    def agent_config(tenant: str, agent: str):
        cfg = get_config_store().get_agent_config_internal(tenant, agent)
        return {"config": cfg.to_dict() if cfg else None}

    def policy(tenant: str):
        found = get_config_store().get_policy_internal(tenant)
        return {"policy": found.to_dict() if found else None}

    def seed_agent(tenant: str, kind: str):
        """Test data only: an agent that already exists in a state the screens cannot create."""
        import uuid

        from app.companion.models import CompanionSettings
        from app.db import supabase

        if kind != "legacy":
            # feat/mem0-production: Mem0 OSS Native is the only engine; a Ninai agent cannot exist here.
            from fastapi import HTTPException
            raise HTTPException(status_code=422, detail=f"unsupported seed kind {kind!r}: only 'legacy'")
        agent_id = str(uuid.uuid4())
        name = "Legacy Lakshmi"
        # Every column a character saved by the app has, so the editor renders it like a real one.
        row = CompanionSettings(name=name, status="draft").model_dump(mode="json")
        row.update(id=agent_id, tenant_id=tenant, memory_engine="card", archived_at=None,
                   created_at="2026-12-02T00:00:00+00:00", updated_at="2026-12-02T00:00:00+00:00")
        supabase.get_supabase().table("companions").insert(row).execute()
        return {"agent_id": agent_id, "name": name}

    def seed_synthetic_credentials():
        # Loopback-only fixtures: these values are never sent to an external provider.
        from app.companion.agent_config import Actor

        svc = release_b_bootstrap.services()
        if svc is None:
            raise RuntimeError("Release B services unavailable in test harness")
        actor = Actor(user_id=U_ADMIN, role="system_admin", tenant_id=T_A)
        for tenant in (T_A, T_B):
            for route in ("openrouter", "openrouter_standard", "google_byok", "anthropic_byok"):
                svc.vault.store_credential(tenant_id=tenant, owner_type="anril_managed", provider="openrouter",
                                           route_id=route, plaintext_key="e2e-only-fake-openrouter-key", actor=actor)
            svc.vault.store_credential(tenant_id=tenant, owner_type="anril_managed", provider="google",
                                       route_id="direct_google", plaintext_key="e2e-only-fake-google-key", actor=actor)

    app.add_api_route("/__e2e/ready", ready, methods=["GET"])
    app.add_api_route("/__e2e/agent-config", agent_config, methods=["GET"])
    app.add_api_route("/__e2e/policy", policy, methods=["GET"])
    app.add_api_route("/__e2e/seed-agent", seed_agent, methods=["POST"])


def main() -> None:
    sys.path[:0] = [str(BACKEND), str(BACKEND / "tests")]
    if MEM0_SITE:
        sys.path.append(MEM0_SITE)
    _clean_environment()
    _block_network()

    import uvicorn

    from app.main import app

    _patch_database(_seed())
    _harness_routes(app)
    uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="info")).run()


if __name__ == "__main__":
    main()
