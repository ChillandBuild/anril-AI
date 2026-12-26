import asyncio
import logging
import sys
from contextlib import asynccontextmanager, AsyncExitStack
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIASGIMiddleware
from app.dependencies.auth import get_current_user, rate_limit_user_id
from app.services.meta_graph import GRAPH_BASE

import os
from app.config import settings
from app.db.supabase import current_route
from app.routes import chat_actions
from app.routes import webhook, leads, messages, analytics, upload, segments, calls, callers, ai_tune, knowledge, system, follow_ups, numbers, incidents, lead_notes, voice_numbers, app_settings, templates, onboarding, team, media, todos, conversations, operator, chat_handovers, telegram, instagram, facebook, tags, inbound_leads, reengagement, lead_reply_followups, journeys, campaign_followups, notifications, assignment_log, call_scripts, telecalling_upload, assignment_offers, push, subscriptions, catalog, rbac, feedback, ask, consistency
from app.routes.calls import public_router as calls_public_router
from app.routes.intake import public_router as intake_public_router
from app.routes import intake
from app.routes import voice_campaigns, voice_campaign_hooks, voice_ai
from app.routes import call_review
from app.routes import record_files as record_files_routes
from app.routes import template_setup as template_setup_routes
from app.routes import call_translate
from app.routes import call_teams
from app.routes.marketplace_intake import public_router as marketplace_public_router
from app.routes.auto_messages import _client_ip, _SlidingWindow
from app.routes import marketplace_intake
from app.routes import instant_forms
from app.routes import whatsapp_form_designs
from app.routes import deals, business_details, orders
from app.routes import companions, companion_kb, companion_public
from app.routes import brain
from app.routes import brain_sandbox
from app.routes import operator_brain
from app.routes import operator_bugs
from app.routes import operator_mcp, operator_leads, operator_broadcasts, operator_modules, operator_attention
from app.routes import claude_connector
from app.routes import brand_icon
from app.routes import customer_groups
from app.routes import said_stop as said_stop_routes
from app.routes import customer_profile
from app.routes import reports as reports_routes, lead_tags, customer_feedback
from app.routes import call_iq_reports, call_iq_settings, ai_setup, automations, password_help, first_setup
from app.routes import properties as properties_routes
from app.routes import courses as courses_routes
from app.routes import otp as otp_routes
from app.routes import lead_details_share
from app.routes import scheduled_overview
from app.routes import sms, sms_contacts, sms_webhooks, operator_sms
from app.routes import attendance_public, staff_attendance
from app.routes import home
from app.routes import auto_messages
from app.routes import auto_messages_sent
from app.routes import private_send, private_send_keys
from app.routes import ai_teach as ai_teach_routes
from app.routes import situations as situations_routes
from app.routes import otp_overview, connections_overview, my_business
from app.routes import global_search
from app.routes import bookings as bookings_routes, qr_links, google_ads

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# httpx logs every request URL at INFO, query string included. Meta's Graph API takes
# credentials as query params, so that wrote the Meta app secret (inside the
# `{app_id}|{secret}` app access token) and every Page access token into Render's logs
# in plaintext — enough to forge webhook signatures for every tenant. Warnings and
# errors from httpx still come through; our own log lines are unaffected.
logging.getLogger("httpx").setLevel(logging.WARNING)

# Laptop runs (scripts/dev-backend.sh) set OUTBOUND_MODE=dry_run: external sends are logged,
# not delivered. No-op in production (outbound_mode defaults to "live").
from app.services.outbound_guard import install_outbound_guard
install_outbound_guard()

from datetime import datetime, timezone
_startup_time = datetime.now(timezone.utc)
# /ready reads the scheduled-broadcasts heartbeat; the queue task sets it each run.
_heartbeats = {"scheduled-broadcasts": None}


async def _process_scheduled_broadcasts() -> None:
    """Fire scheduled_broadcasts rows whose fire_at has passed (queue task scheduled-broadcasts)."""
    from app.db.supabase import get_supabase
    from app.services.broadcast_executor import execute_broadcast
    db = get_supabase()
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
    rows = (
        db.table("scheduled_broadcasts")
        .select("*")
        .eq("status", "pending")
        .lte("fire_at", now)
        .limit(10)
        .execute()
    )
    for row in (rows.data or []):
        logger.info(f"Scheduled broadcast firing: id={row['id']} tenant={row['tenant_id']}")
        await execute_broadcast(row)


async def _check_token_health() -> None:
    """Validate Meta tokens for all tenants, create incidents if invalid (queue task token-health-check)."""
    import httpx
    from app.db.supabase import get_supabase
    from app.services.incidents import create_token_incident as _create_token_incident, is_token_auth_failure

    db = get_supabase()
    rows = (
        db.table("app_settings")
        .select("tenant_id,key,value")
        .in_("key", [
            "meta_access_token", "meta_phone_number_id",
            "instagram_access_token", "instagram_page_id",
            "facebook_access_token", "facebook_page_id",
        ])
        .not_.is_("value", "null")
        .execute()
    )
    if not rows.data:
        return

    tenant_cfg: dict[str, dict] = {}
    for row in rows.data:
        tid = row["tenant_id"]
        if tid not in tenant_cfg:
            tenant_cfg[tid] = {}
        tenant_cfg[tid][row["key"]] = row["value"]

    async with httpx.AsyncClient(timeout=10.0) as client:
        for tenant_id, cfg in tenant_cfg.items():
            # WhatsApp
            wa_token = cfg.get("meta_access_token")
            wa_phone_id = cfg.get("meta_phone_number_id")
            if wa_token and wa_phone_id:
                try:
                    r = await client.get(
                        f"{GRAPH_BASE}/{wa_phone_id}",
                        params={"fields": "display_phone_number", "access_token": wa_token},
                    )
                    data = r.json()
                    if is_token_auth_failure(data.get("error")):
                        _create_token_incident(db, tenant_id, "whatsapp", data["error"].get("message", "Token invalid"))
                except Exception as e:
                    logger.warning(f"Token health check error tenant={tenant_id} channel=whatsapp: {e}")

            # Instagram
            ig_token = cfg.get("instagram_access_token")
            if ig_token:
                try:
                    r = await client.get(
                        f"{GRAPH_BASE}/me",
                        params={"fields": "id", "access_token": ig_token},
                    )
                    data = r.json()
                    if is_token_auth_failure(data.get("error")):
                        _create_token_incident(db, tenant_id, "instagram", data["error"].get("message", "Token invalid"))
                except Exception as e:
                    logger.warning(f"Token health check error tenant={tenant_id} channel=instagram: {e}")

            # Facebook
            fb_token = cfg.get("facebook_access_token")
            if fb_token:
                try:
                    r = await client.get(
                        f"{GRAPH_BASE}/me",
                        params={"fields": "id", "access_token": fb_token},
                    )
                    data = r.json()
                    if is_token_auth_failure(data.get("error")):
                        _create_token_incident(db, tenant_id, "facebook", data["error"].get("message", "Token invalid"))
                except Exception as e:
                    logger.warning(f"Token health check error tenant={tenant_id} channel=facebook: {e}")

    logger.info(f"Token health check complete for {len(tenant_cfg)} tenant(s)")


async def _prune_scheduler_runs() -> None:
    """Drop scheduler_runs (failure) rows older than 7 days (queue task scheduler-runs-prune)."""
    from datetime import timedelta
    from app.db.supabase import get_supabase
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    get_supabase().table("scheduler_runs").delete().lt("ran_at", cutoff).execute()


# When this process started the queue worker: the "not running" alert measures from here for a
# job that has no successful run yet (scheduler_console.build_jobs).
_scheduler_started_at: datetime | None = None
# The Procrastinate worker (SPEC.md): a task on this event loop.
_queue_worker: asyncio.Task | None = None


async def _run_queue_worker() -> None:
    """Run the queue worker inside the web process. Never blocks startup: a failed connection
    is logged and retried every 30 s, so the site stays up while the queue is unreachable."""
    from app.queue.app import queue_app
    import app.queue.tasks  # noqa: F401  (registers the periodic tasks)

    while True:
        try:
            async with queue_app.open_async():
                # Render sends SIGTERM 30 s before SIGKILL; the rescue task covers anything cut off.
                await queue_app.run_worker_async(install_signal_handlers=False, shutdown_graceful_timeout=20)
        except Exception as e:
            logger.error(f"Queue worker stopped: {e}; retrying in 30 s")
            await asyncio.sleep(30)


# Any sync call left on the event loop (a Supabase query not sent to a thread)
# freezes every request, health checks and the scheduler with it: 35-45 s on 24
# and 26 Oct, CPU idle, nothing in the logs. This makes such a freeze visible;
# the "Slow Supabase" log in db/supabase.py names the query.
_LOOP_LAG_INTERVAL = 0.5
_LOOP_LAG_WARN = 1.0


async def _watch_event_loop_lag() -> None:
    loop = asyncio.get_running_loop()
    while True:
        started = loop.time()
        await asyncio.sleep(_LOOP_LAG_INTERVAL)
        lag = loop.time() - started - _LOOP_LAG_INTERVAL
        if lag >= _LOOP_LAG_WARN:
            logger.warning(f"Event loop blocked for {lag:.1f}s")


# Claude Access (read-only admin MCP). Set at the bottom of this file when MCP_ENABLED is on.
_mcp_server = None
# Anril AI (the client connector). Set at the bottom of this file when MCP_CLIENT_ENABLED is on.
_client_mcp_server = None


@asynccontextmanager
async def _mcp_running():
    """The MCP's session manager has to run inside the host app's lifespan (a mounted app's own
    lifespan never runs)."""
    async with AsyncExitStack() as running:
        for server in (_mcp_server, _client_mcp_server):
            if server is not None:
                await running.enter_async_context(server.session_manager.run())
        yield


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Anril AI backend starting up...")
    logger.info(f"Supabase: {settings.supabase_url}")
    logger.info("Voice: TeleCMI")

    global _scheduler_started_at, _queue_worker
    if not settings.scheduler_enabled:
        logger.warning("LOCAL MODE: SCHEDULER_ENABLED=false — queue worker not started; no scheduled job will run")
    elif not settings.database_url:
        logger.error("DATABASE_URL is not set: queue worker not started; no scheduled job will run")
    else:
        _scheduler_started_at = datetime.now(timezone.utc)
        _queue_worker = asyncio.create_task(_run_queue_worker())
        logger.info("Schedulers started (procrastinate): 27 queue tasks + rescue-stalled(1m) + queue-cleanup(03:45 IST) on queues messages, calls, maintenance, companion")

    lag_watchdog = asyncio.create_task(_watch_event_loop_lag())

    from app.companion.memory_v3 import mem0_host, pilot
    memory_task = pilot.start(settings.scheduler_enabled)
    try:
        mem0_task = mem0_host.start(settings.scheduler_enabled)
    except Exception:
        await pilot.stop(memory_task)
        raise
    from app.companion import release_b_bootstrap
    # Off unless ANRIL_RELEASE_B_RUNTIME_ENABLED=1. Switched on but not fully configured: logged, and Release B
    # stays off (its agents answer "unavailable"); the rest of the backend still starts.
    release_b_bootstrap.start_or_stay_off(settings.scheduler_enabled)
    try:
        async with _mcp_running():
            yield
    finally:
        await release_b_bootstrap.stop()
        await pilot.stop(memory_task)
        await mem0_host.stop(mem0_task)

    lag_watchdog.cancel()
    if _queue_worker:
        _queue_worker.cancel()
        try:
            await _queue_worker
        except asyncio.CancelledError:
            pass
        _queue_worker = None
    logger.info("Anril AI backend shutting down.")


app = FastAPI(
    title="Anril AI",
    version="0.1.0",
    description="B2B SaaS Lead Intelligence Platform for Education Consultancies",
    lifespan=lifespan,
)

# Rate limiting. Webhook routes must always answer 200 even when throttled --
# a 4xx here reads as delivery failure and triggers provider retry storms
# (see .agents/context/security-checklist.md, hard check #2).
# Many logged-in users behind one address (the dashboard's SSR calls from Vercel) each get their
# own bucket, but one address can't mint unlimited buckets from many accounts (sign-in is Google
# OAuth, which creates accounts): past this many user-keyed requests a minute from one IP, its
# users fall back to that IP's shared bucket.
USER_KEYED_PER_IP_PER_MINUTE = 2000
_user_keyed_per_ip = _SlidingWindow(USER_KEYED_PER_IP_PER_MINUTE, 60)


def _rate_limit_key(request: Request) -> str:
    """"user:<id>" for a logged-in user with a proven token, else "ip:<Cloudflare client IP>"
    (_client_ip). Without the user bucket, every dashboard SSR call (lib/serverApi.ts, leaving
    Vercel from a few addresses) shared one 200/minute. Never slowapi's get_remote_address: it
    reads request.client.host, which uvicorn on Render fills from the caller-typed X-Forwarded-For.
    The prefixes keep the two kinds of key from ever colliding."""
    ip_key = f"ip:{_client_ip(request)}"
    if request.scope.get("path", "").startswith(voice_ai.PREFIX) and voice_ai.secret_ok(request.headers.get("authorization")):
        return "voice-ai:worker"  # our AI program: its own bucket, never shared with others on Render's address
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() == "bearer":
        user_id = rate_limit_user_id(token.strip())
        if user_id and _user_keyed_per_ip.allow(ip_key):
            return f"user:{user_id}"
    return ip_key


limiter = Limiter(key_func=_rate_limit_key, default_limits=["200/minute"])
app.state.limiter = limiter


async def _rate_limit_handler(request: Request, exc: RateLimitExceeded):
    if request.url.path.startswith("/webhook/"):
        return Response(status_code=200)
    return JSONResponse(status_code=429, content={"detail": "Too many requests"})


app.add_exception_handler(RateLimitExceeded, _rate_limit_handler)
app.add_middleware(SlowAPIASGIMiddleware)
app.add_middleware(voice_ai.VoiceAiGate)  # outermost of the two: a wrong secret is refused before rate counting


@app.middleware("http")
async def server_error_json_middleware(request: Request, call_next):
    safe_path = voice_campaign_hooks.hide_secret(request.url.path)  # that path carries a secret word
    current_route.set(f"{request.method} {safe_path}")
    try:
        return await call_next(request)
    except RateLimitExceeded:
        raise
    except Exception:
        logger.exception("Unhandled request error: %s %s", request.method, safe_path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
        )


# CORS - allow frontend origins
_allowed = [
    "http://localhost:3000",
    "http://localhost:3001",
    "https://www.anrilaitech.com",
    "https://anrilaitech.com",
    # Legacy host: kept so sessions and links from before the domain move still work.
    "https://www.bloommatrix.in",
    "https://bloommatrix.in",
]
_frontend_url = os.environ.get("FRONTEND_URL", "")
if _frontend_url:
    _allowed.append(_frontend_url)
# No *.vercel.app pattern: anyone can register a project under a matching name.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)




def _format_uptime(uptime_s: int) -> str:
    d, rem = divmod(uptime_s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d}d {h}h {m}m" if d else (f"{h}h {m}m" if h else f"{m}m")


def _base_health_payload(now: datetime) -> dict:
    uptime_s = int((now - _startup_time).total_seconds())
    return {
        "service": "anril-ai",
        "uptime_seconds": uptime_s,
        "uptime_human": _format_uptime(uptime_s),
        "started_at": _startup_time.isoformat(),
        "server_time": now.isoformat(),
    }


def _readiness_payload() -> tuple[dict, bool]:
    now = datetime.now(timezone.utc)

    # 1. Ping the Supabase database
    db_ok = False
    db_error = None
    try:
        from app.db.supabase import get_supabase
        db = get_supabase()
        db.table("app_settings").select("key").limit(1).execute()
        db_ok = True
    except Exception as e:
        db_error = str(e)
        logger.error(f"Health check database ping failed: {db_error}")

    # 2. Check scheduled jobs heartbeats
    now = datetime.now(timezone.utc)
    
    # scheduled-broadcasts (runs every 1 minute)
    sb_heartbeat = _heartbeats["scheduled-broadcasts"]
    sb_ok = False
    if sb_heartbeat is not None:
        if (now - sb_heartbeat).total_seconds() <= 180: # 3 minutes threshold
            sb_ok = True
    else:
        # Grace period since startup
        if (now - _startup_time).total_seconds() <= 180:
            sb_ok = True

    details = {
        "database": "ok" if db_ok else f"error: {db_error}",
        "scheduler_jobs": {
            "scheduled-broadcasts": {
                "status": "healthy" if sb_ok else "unhealthy",
                "last_heartbeat": sb_heartbeat.isoformat() if sb_heartbeat else None,
            }
        }
    }

    base = {**_base_health_payload(now), "details": details}

    ready = db_ok and sb_ok
    return {**base, "status": "healthy" if ready else "unhealthy"}, ready


# Liveness check (no auth, no prefix). Render uses this endpoint, so it must
# answer 200 while the process is alive even if dependencies are degraded.
@app.api_route("/health", methods=["GET", "HEAD"], tags=["system"])
async def health():
    now = datetime.now(timezone.utc)
    return {**_base_health_payload(now), "status": "healthy"}


# Readiness/deep health check (no auth, no prefix). Operator tooling can use
# this for dependency details without letting a DB blip fail Render liveness.
@app.api_route("/ready", methods=["GET", "HEAD"], tags=["system"])
async def ready():
    payload, is_ready = _readiness_payload()
    if is_ready:
        return payload
    return JSONResponse(status_code=503, content=payload)

_auth = [Depends(get_current_user)]

# Webhook routes — no auth (Meta calls directly)
app.include_router(webhook.router, prefix="/webhook/whatsapp", tags=["webhook"])
app.include_router(telegram.router, prefix="/webhook/telegram", tags=["telegram-webhook"])
app.include_router(instagram.router, prefix="/webhook/instagram", tags=["instagram-webhook"])
app.include_router(facebook.router, prefix="/webhook/facebook", tags=["facebook-webhook"])
app.include_router(calls_public_router, prefix="/api/v1/calls", tags=["calls-telecmi"])
app.include_router(intake_public_router, prefix="/api/v1/intake", tags=["intake-webhook"])
# Bulk Calls. The hooks are public (TeleCMI Piopiy cannot sign in; a secret word in the path guards them).
# No clash with the signed-in routes below: hooks paths have three parts after the prefix, theirs at most two.
app.include_router(voice_campaign_hooks.router, prefix="/api/v1/voice-campaigns/hooks", tags=["voice-campaigns-webhook"])
# The AI agent program's door: no sign-in, a bearer secret (VOICE_AI_SECRET) checked in routes/voice_ai.py.
app.include_router(voice_ai.router, prefix="/api/v1/voice-ai", tags=["voice-ai"])
app.include_router(voice_campaigns.router, prefix="/api/v1/voice-campaigns", tags=["voice-campaigns"], dependencies=_auth)
app.include_router(intake.router, prefix="/api/v1/intake", tags=["intake"], dependencies=_auth)
# Authed router MUST come first: its POST /{provider}/token would otherwise be
# swallowed by the public POST /{provider}/{ingest_token}, which reads "token"
# as the ingest token and 401s every "Generate URL" click.
app.include_router(marketplace_intake.router, prefix="/api/v1/marketplace", tags=["marketplace"], dependencies=_auth)
app.include_router(deals.router, prefix="/api/v1/deals", tags=["deals"], dependencies=_auth)
app.include_router(orders.router, prefix="/api/v1/orders", tags=["orders"], dependencies=_auth)
app.include_router(orders.public_router, prefix="/api/v1/public/bills", tags=["bills-public"])
app.include_router(business_details.router, prefix="/api/v1/business-details", tags=["business-details"], dependencies=_auth)
app.include_router(marketplace_public_router, prefix="/api/v1/marketplace", tags=["marketplace-webhook"])
app.include_router(auto_messages.public_router, prefix="/api/v1/auto-messages", tags=["auto-messages-webhook"])
app.include_router(auto_messages.router, prefix="/api/v1/auto-messages", tags=["auto-messages"], dependencies=_auth)
app.include_router(auto_messages_sent.router, prefix="/api/v1/auto-messages", tags=["auto-messages-sent"], dependencies=_auth)
app.include_router(private_send.public_router, prefix="/api/v1/private-send", tags=["private-send"])
app.include_router(private_send_keys.router, prefix="/api/v1/private-send", tags=["private-send-keys"], dependencies=_auth)
app.include_router(otp_routes.public_router, prefix="/api/v1/otp", tags=["otp-api"])
app.include_router(otp_routes.router, prefix="/api/v1/otp-console", tags=["otp"], dependencies=_auth)
app.include_router(otp_overview.router, prefix="/api/v1/otp-overview", tags=["otp-overview"], dependencies=_auth)
app.include_router(connections_overview.router, prefix="/api/v1/connections", tags=["connections"], dependencies=_auth)
app.include_router(my_business.router, prefix="/api/v1/my-business", tags=["my-business"], dependencies=_auth)
app.include_router(global_search.router, prefix="/api/v1/search", tags=["search"], dependencies=_auth)
app.include_router(bookings_routes.router, prefix="/api/v1/bookings", tags=["bookings"], dependencies=_auth)
app.include_router(bookings_routes.public_router, prefix="/api/v1/public/bookings", tags=["bookings-public"])
app.include_router(qr_links.router, prefix="/api/v1/qr-links", tags=["qr-links"], dependencies=_auth)
app.include_router(qr_links.public_router, prefix="/api/v1/public/qr", tags=["qr-public"])
app.include_router(google_ads.router, prefix="/api/v1/google-ads", tags=["google-ads"], dependencies=_auth)
# Legacy prefix. Razorpay's dashboard has /api/v1/expert-handoff/razorpay-webhook
# registered externally; remove these two lines only after updating it there.
app.include_router(intake_public_router, prefix="/api/v1/expert-handoff", tags=["intake-webhook-legacy"])
app.include_router(intake.router, prefix="/api/v1/expert-handoff", tags=["intake-legacy"], dependencies=_auth)
# API routes — all require auth
app.include_router(lead_details_share.router, prefix="/api/v1/leads", tags=["leads"], dependencies=_auth)
app.include_router(scheduled_overview.router, prefix="/api/v1/scheduled-overview", tags=["scheduled-overview"], dependencies=_auth)
app.include_router(leads.router, prefix="/api/v1/leads", tags=["leads"], dependencies=_auth)
app.include_router(customer_groups.router, prefix="/api/v1/customer-groups", tags=["customer-groups"], dependencies=_auth)
app.include_router(said_stop_routes.router, prefix="/api/v1/said-stop", tags=["said-stop"], dependencies=_auth)
app.include_router(customer_profile.router, prefix="/api/v1/customer-profile", tags=["customer-profile"], dependencies=_auth)
app.include_router(lead_tags.router, prefix="/api/v1/lead-tags", tags=["lead-tags"], dependencies=_auth)
app.include_router(customer_feedback.router, prefix="/api/v1/customer-feedback", tags=["customer-feedback"], dependencies=_auth)
app.include_router(reports_routes.router, prefix="/api/v1/reports", tags=["reports"], dependencies=_auth)
app.include_router(call_iq_reports.router, prefix="/api/v1/call-iq", tags=["call-iq"], dependencies=_auth)
app.include_router(call_iq_settings.router, prefix="/api/v1/call-iq-settings", tags=["call-iq"], dependencies=_auth)
app.include_router(ai_setup.router, prefix="/api/v1/ai-setup", tags=["ai-setup"], dependencies=_auth)
app.include_router(automations.router, prefix="/api/v1/automations", tags=["automations"], dependencies=_auth)
# PUBLIC on purpose (the person cannot sign in): rate-limited inside the route, stores a request for the Anril team.
app.include_router(password_help.router, prefix="/api/v1/password-help", tags=["password-help"])
app.include_router(first_setup.router, prefix="/api/v1/first-setup", tags=["first-setup"], dependencies=_auth)
# v9.2 batch 3: "Let the Anril team do it" (+ the operator's list), the knowledge website link and Undo, the after-hours
# message, the WhatsApp-disconnected banner's state, and the error page's report to Anril support.
from app.routes import setup_help as setup_help_routes, knowledge_extras, reply_settings, connection_status, client_errors
app.include_router(setup_help_routes.router, prefix="/api/v1/setup-help", tags=["setup-help"], dependencies=_auth)
app.include_router(setup_help_routes.operator_router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(knowledge_extras.router, prefix="/api/v1/knowledge", tags=["knowledge"], dependencies=_auth)
app.include_router(reply_settings.router, prefix="/api/v1/reply-settings", tags=["reply-settings"], dependencies=_auth)
from app.routes import business_lines as business_lines_routes
app.include_router(business_lines_routes.router, prefix="/api/v1/business-lines", tags=["business-lines"], dependencies=_auth)
app.include_router(connection_status.router, prefix="/api/v1/connection-status", tags=["connection-status"], dependencies=_auth)
app.include_router(client_errors.router, prefix="/api/v1/client-errors", tags=["client-errors"], dependencies=_auth)
app.include_router(properties_routes.router, prefix="/api/v1/properties", tags=["properties"], dependencies=_auth)
app.include_router(courses_routes.router, prefix="/api/v1/courses", tags=["courses"], dependencies=_auth)
app.include_router(messages.router, prefix="/api/v1/messages", tags=["messages"], dependencies=_auth)
app.include_router(analytics.router, prefix="/api/v1/analytics", tags=["analytics"], dependencies=_auth)
app.include_router(home.router, prefix="/api/v1/home", tags=["home"], dependencies=_auth)
app.include_router(ask.router, prefix="/api/v1", tags=["ask"], dependencies=_auth)
app.include_router(upload.router, prefix="/api/v1/upload", tags=["upload"], dependencies=_auth)
app.include_router(segments.router, prefix="/api/v1/segments", tags=["segments"], dependencies=_auth)
app.include_router(calls.router, prefix="/api/v1/calls", tags=["calls"], dependencies=_auth)
app.include_router(callers.router, prefix="/api/v1/callers", tags=["callers"], dependencies=_auth)
app.include_router(ai_tune.router, prefix="/api/v1/ai-tune", tags=["ai-tune"], dependencies=_auth)
app.include_router(knowledge.router, prefix="/api/v1/knowledge", tags=["knowledge"], dependencies=_auth)
app.include_router(consistency.router, prefix="/api/v1/consistency", tags=["consistency"], dependencies=_auth)
app.include_router(brain.router, prefix="/api/v1/brain", tags=["brain"], dependencies=_auth)
app.include_router(brain_sandbox.client_router, prefix="/api/v1/brain", tags=["brain"], dependencies=_auth)
app.include_router(catalog.router, prefix="/api/v1/catalog", tags=["catalog"], dependencies=_auth)
from app.routes import coupons as coupons_routes  # noqa: E402
app.include_router(coupons_routes.router, prefix="/api/v1/coupons", tags=["offers"], dependencies=_auth)
from app.routes import purchases as purchases_routes  # noqa: E402
app.include_router(purchases_routes.router, prefix="/api/v1/purchases", tags=["purchases"], dependencies=_auth)
from app.routes import stock_places as stock_places_routes  # noqa: E402
app.include_router(stock_places_routes.router, prefix="/api/v1/stock", tags=["stock"], dependencies=_auth)
from app.routes import stock_batches as stock_batches_routes  # noqa: E402
app.include_router(stock_batches_routes.router, prefix="/api/v1/stock", tags=["stock"], dependencies=_auth)
from app.routes import barcodes as barcodes_routes  # noqa: E402
app.include_router(barcodes_routes.router, prefix="/api/v1/stock", tags=["stock"], dependencies=_auth)
from app.routes import stock_counts as stock_counts_routes  # noqa: E402
app.include_router(stock_counts_routes.router, prefix="/api/v1/stock", tags=["stock"], dependencies=_auth)
from app.routes import expenses as expenses_routes  # noqa: E402
app.include_router(expenses_routes.router, prefix="/api/v1/expenses", tags=["expenses"], dependencies=_auth)
app.include_router(catalog.public_router, prefix="/api/v1/public/items", tags=["items-public"])
from app.routes import shop_public as shop_public_routes  # noqa: E402
app.include_router(shop_public_routes.public_router, prefix="/api/v1/public/shop", tags=["shop-public"])
from app.routes import shop as shop_routes  # noqa: E402
app.include_router(shop_routes.router, prefix="/api/v1/shop", tags=["shop"], dependencies=_auth)
app.include_router(system.router, prefix="/api/v1/system", tags=["system"], dependencies=_auth)
app.include_router(follow_ups.router, prefix="/api/v1/follow-ups", tags=["follow-ups"], dependencies=_auth)
app.include_router(numbers.router, prefix="/api/v1/numbers", tags=["numbers"], dependencies=_auth)
app.include_router(incidents.router, prefix="/api/v1/incidents", tags=["incidents"], dependencies=_auth)
app.include_router(lead_notes.router, prefix="/api/v1/lead-notes", tags=["lead-notes"], dependencies=_auth)
app.include_router(call_review.router, prefix="/api/v1/call-review", tags=["call-review"], dependencies=_auth)
app.include_router(call_translate.router, prefix="/api/v1/call-translate", tags=["call-translate"], dependencies=_auth)
app.include_router(voice_numbers.router, prefix="/api/v1/voice-numbers", tags=["voice-numbers"], dependencies=_auth)
app.include_router(app_settings.router, prefix="/api/v1/settings", tags=["settings"], dependencies=_auth)
app.include_router(templates.public_router, prefix="/api/v1/templates", tags=["templates-webhook"])
# Before templates.router, so none of its routes reads "setup" as a template id.
app.include_router(template_setup_routes.router, prefix="/api/v1/templates/setup", tags=["templates"], dependencies=_auth)
app.include_router(templates.router, prefix="/api/v1/templates", tags=["templates"], dependencies=_auth)
app.include_router(record_files_routes.router, prefix="/api/v1/customer-files", tags=["customer-files"], dependencies=_auth)
app.include_router(onboarding.router, prefix="/api/v1/onboarding", tags=["onboarding"], dependencies=_auth)
app.include_router(team.router, prefix="/api/v1/team", tags=["team"], dependencies=_auth)
app.include_router(call_teams.router, prefix="/api/v1/call-teams", tags=["call-teams"], dependencies=_auth)
app.include_router(rbac.router, prefix="/api/v1/rbac", tags=["rbac"], dependencies=_auth)
app.include_router(media.router, prefix="/api/v1/leads", tags=["media"], dependencies=_auth)
app.include_router(todos.router, prefix="/api/v1/todos", tags=["todos"], dependencies=_auth)
app.include_router(conversations.router, prefix="/api/v1/conversations", tags=["conversations"], dependencies=_auth)
app.include_router(chat_actions.router, prefix="/api/v1/chats", tags=["chats"], dependencies=_auth)
app.include_router(ai_teach_routes.router, prefix="/api/v1/ai-teach", tags=["ai-teach"], dependencies=_auth)
app.include_router(situations_routes.router, prefix="/api/v1/situations", tags=["situations"], dependencies=_auth)
app.include_router(operator.router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(operator_brain.router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(operator_bugs.router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(operator_sms.router, prefix="/api/v1/operator", tags=["operator-sms"])
# Staff Attendance (all staff, its own menu row): not the telecallers' Team > Attendance.
app.include_router(staff_attendance.operator_router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(staff_attendance.router, prefix="/api/v1/staff-attendance", tags=["staff-attendance"], dependencies=_auth)
app.include_router(attendance_public.router, prefix="/api/v1/public/attendance", tags=["staff-attendance-public"])
# 300 staff arrive at 9:00 on one office address: these pages have their own, roomier limit.
for _route in attendance_public.router.routes:
    limiter.exempt(_route.endpoint)
app.include_router(operator_mcp.router, prefix="/api/v1/operator", tags=["operator"])
# Anril AI (client connector): consent screen + Settings page. Each route checks its own login.
app.include_router(claude_connector.router, prefix="/api/v1/claude", tags=["claude"])
from app.routes import owner_whatsapp as owner_whatsapp_routes  # noqa: E402
app.include_router(owner_whatsapp_routes.router, prefix="/api/v1/owner-whatsapp", tags=["owner-whatsapp"], dependencies=_auth)
# The Anril icon and favicon at the backend's own address (public): the Claude app shows it next to the connector.
app.include_router(brand_icon.public_router)
app.include_router(operator_leads.router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(operator_broadcasts.router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(operator_modules.router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(operator_attention.router, prefix="/api/v1/operator", tags=["operator"])
from app.routes import developer as developer_routes  # noqa: E402
app.include_router(developer_routes.router, prefix="/api/v1/developer", tags=["developer"])
app.include_router(sms.router, prefix="/api/v1/sms", tags=["sms"], dependencies=_auth)
app.include_router(sms_contacts.router, prefix="/api/v1/sms", tags=["sms-contacts"], dependencies=_auth)
app.include_router(sms_webhooks.router, tags=["sms-webhook"])
app.include_router(brain_sandbox.operator_router, prefix="/api/v1/operator", tags=["operator"])
app.include_router(chat_handovers.router, prefix="/api/v1/chat-handovers", tags=["chat-handovers"], dependencies=_auth)
app.include_router(tags.router, prefix="/api/v1/broadcast-tags", tags=["broadcast-tags"], dependencies=_auth)
app.include_router(inbound_leads.router, prefix="/api/v1/inbound-leads", tags=["inbound-leads"], dependencies=_auth)
app.include_router(instant_forms.router, prefix="/api/v1/instant-forms", tags=["instant-forms"], dependencies=_auth)
app.include_router(whatsapp_form_designs.router, prefix="/api/v1/whatsapp-forms", tags=["whatsapp-forms"], dependencies=_auth)
app.include_router(whatsapp_form_designs.public_router, prefix="/api/v1/whatsapp-forms/data", tags=["whatsapp-forms-live"])
app.include_router(reengagement.router, prefix="/api/v1/reengagement", tags=["reengagement"], dependencies=_auth)
app.include_router(lead_reply_followups.router, prefix="/api/v1/lead-reply-followups", tags=["lead-reply-followups"], dependencies=_auth)
app.include_router(journeys.router, prefix="/api/v1/journeys", tags=["journeys"], dependencies=_auth)
app.include_router(campaign_followups.router, prefix="/api/v1/campaign-followups", tags=["campaign-followups"], dependencies=_auth)
app.include_router(notifications.router, prefix="/api/v1/notifications", tags=["notifications"], dependencies=_auth)
app.include_router(assignment_log.router, prefix="/api/v1/assignment-log", tags=["assignment-log"], dependencies=_auth)
from app.routes import dial_lookup as dial_lookup_routes  # v9.2 #231: Dial a number > matching customers
app.include_router(dial_lookup_routes.router, prefix="/api/v1/dial", tags=["dial"], dependencies=_auth)
app.include_router(push.public_router, prefix="/api/v1/push", tags=["push-public"])
app.include_router(push.router, prefix="/api/v1/push", tags=["push"], dependencies=_auth)
app.include_router(call_scripts.router, prefix="/api/v1/call-scripts", tags=["call-scripts"], dependencies=_auth)
app.include_router(telecalling_upload.router, prefix="/api/v1/telecalling-upload", tags=["telecalling-upload"], dependencies=_auth)
app.include_router(assignment_offers.router, prefix="/api/v1/assignment-offers", tags=["assignment-offers"], dependencies=_auth)
app.include_router(subscriptions.router, prefix="/api/v1/subscriptions", tags=["subscriptions"], dependencies=_auth)
app.include_router(feedback.router, prefix="/api/v1/feedback", tags=["feedback"], dependencies=_auth)
from app.routes import release_b_config as release_b_config_routes  # Release B AI & memory config
# Release B screens stay hidden (404) unless their flag is on; off is the production default.
from app.companion import release_b_bootstrap as _rb_boot
app.include_router(release_b_config_routes.operator_ai_policy_router, prefix="/api/v1/operator", tags=["operator"],
                   dependencies=[Depends(_rb_boot.screen_gate(_rb_boot.POLICY_UI_FLAG))])
app.include_router(release_b_config_routes.companion_config_router, prefix="/api/v1/companions", tags=["companions"],
                   dependencies=[Depends(_rb_boot.screen_gate(_rb_boot.SETTINGS_UI_FLAG)), *_auth])
from app.routes import config_changes as config_changes_routes; app.include_router(config_changes_routes.router, prefix="/api/v1/companions", tags=["companions"], dependencies=[Depends(_rb_boot.screen_gate(_rb_boot.SETTINGS_UI_FLAG)), *_auth])  # review, apply, history, restore
from app.routes import playground_setups as playground_setups_routes; app.include_router(playground_setups_routes.router, prefix="/api/v1/companions", tags=["companions"], dependencies=[Depends(_rb_boot.screen_gate(_rb_boot.SETTINGS_UI_FLAG)), *_auth])  # trying other models
app.include_router(companions.router, prefix="/api/v1/companions", tags=["companions"], dependencies=_auth)
app.include_router(companion_kb.router, prefix="/api/v1/companion-kb", tags=["companion-kb"], dependencies=_auth)
# Public companion chat API: secret key or signed user id, checked in each handler (no login).
app.include_router(companion_public.public_router, prefix="/api/v1/companion", tags=["companion-public"])

# Claude Access: the read-only admin MCP at /mcp (docs/specs/anril-admin-mcp.md). A gateway in
# front of the API takes only /mcp and the MCP's sign-in document
# (/.well-known/oauth-protected-resource/mcp); every other path reaches the routes above as before.
# Never app.mount("/") here: a root mount turns the API's slash redirects and 405s into 404s.
# MCP_ENABLED off (the default) = no gateway = /mcp answers 404.
if settings.mcp_enabled and not settings.mcp_oauth_client_id:
    logger.error("MCP_ENABLED is on but MCP_OAUTH_CLIENT_ID is empty: Claude Access NOT started")
elif settings.mcp_enabled:
    from app.admin_mcp.server import (
        McpGateway as _McpGateway, build_app as _build_mcp_app, build_server as _build_mcp_server,
    )

    _mcp_server = _build_mcp_server()
    app.add_middleware(_McpGateway, mcp_app=_build_mcp_app(_mcp_server))
    logger.info("Claude Access (admin MCP) serving at /mcp")

# Anril AI: the client connector at /client/mcp (docs/specs/anril-client-mcp.md), behind its own
# gateway and its own switch. A client's owner signs in; the tools read, edit and send for that
# one client. MCP_CLIENT_ENABLED off (the default) = /client/mcp answers 404.
if settings.mcp_client_enabled:
    from app.services.client_claude import approved_client_ids as _approved_client_apps

    if not _approved_client_apps():
        logger.error("MCP_CLIENT_ENABLED is on but MCP_CLIENT_OAUTH_CLIENT_IDS has no app: Anril AI NOT started")
    else:
        from app.admin_mcp.server import McpGateway as _ClientGateway
        from app.client_mcp import server as _client_mcp

        _client_mcp_server = _client_mcp.build_server()
        app.add_middleware(
            _ClientGateway, mcp_app=_client_mcp.build_app(_client_mcp_server),
            limit_per_minute=_client_mcp.RATE_LIMIT_PER_MINUTE,
            mcp_path=_client_mcp.MCP_PATH, well_known_path=_client_mcp.WELL_KNOWN_PATH,
        )
        logger.info("Anril AI (client MCP) serving at /client/mcp")
