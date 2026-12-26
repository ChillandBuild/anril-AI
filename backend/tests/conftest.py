"""Shared fixtures. Nothing here changes what a test sees except state that would otherwise
leak between tests."""
import os

import pytest

os.environ["MEM0_TELEMETRY"] = "false"   # mem0 reads it once, at its first import by any test


@pytest.fixture(autouse=True)
def _clear_brain_headline_cache():
    """The Aira Brain headline is cached per tenant for a minute in-process; tests reuse the
    same tenant ids with different data, so each test starts and ends with an empty cache."""
    from app.services.brain import headline

    headline.clear_cache()
    yield
    headline.clear_cache()


@pytest.fixture(autouse=True)
def _clear_embed_query_cache():
    """embed_query caches per (tenant, text) for a minute in-process; tests reuse tenant ids and texts
    with different fakes, so each test starts and ends with an empty cache."""
    from app.services import embeddings

    embeddings.clear_query_cache()
    yield
    embeddings.clear_query_cache()


@pytest.fixture(autouse=True)
def _clear_home_series_cache():
    """Home sparklines are cached per tenant and day in-process; tests reuse tenant ids."""
    from app.services import home_today

    home_today._SERIES_CACHE.clear()
    yield
    home_today._SERIES_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_live_astro_settings(monkeypatch):
    """"Is this tenant connected to AstroTamil?" is a settings read, which would reach the real
    database from any test that runs the deal flow. Default every test to "not connected"; a test
    about the connection patches astro_bridge.get_setting itself, after this runs."""
    from app.services import astro_bridge

    monkeypatch.setattr(astro_bridge, "get_setting", lambda key, fallback=None, tenant_id=None: fallback)


@pytest.fixture(autouse=True)
def _no_live_sms_sender_list(monkeypatch):
    """Every SMS route and send reads the client's allowed senders, a settings read that would
    reach the real database. Default every test to "no list" (all senders); other keys still go
    through, and a test about the list patches sms_campaigns.get_setting itself."""
    from app.services import sms_campaigns

    real = sms_campaigns.get_setting

    def get_setting(key, fallback=None, tenant_id=None):
        if key == sms_campaigns.ALLOWED_SENDERS_SETTING:
            return fallback
        return real(key, fallback, tenant_id=tenant_id)
    monkeypatch.setattr(sms_campaigns, "get_setting", get_setting)


@pytest.fixture(autouse=True)
def _no_live_order_stages(monkeypatch):
    """Every order screen, bill and move reads the shop's order settings (the work stages), which would reach the
    real database. Default every test to "never set" (one stage, "Working on it"); a test about them patches
    config_dynamic.get_setting itself, after this runs."""
    from app import config_dynamic

    real = config_dynamic.get_setting

    def get_setting(key, fallback=None, tenant_id=None):
        return fallback if key == "orders_settings" else real(key, fallback, tenant_id=tenant_id)
    monkeypatch.setattr(config_dynamic, "get_setting", get_setting)


def fake_embedding(text: str) -> list[float]:
    """A deterministic 768-dim bag-of-words vector: texts sharing words point the same way."""
    import hashlib
    vec = [0.0] * 768
    for word in text.casefold().replace("|", " ").replace(":", " ").split():
        vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % 768] += 1.0
    return vec


@pytest.fixture(autouse=True)
def _no_live_memory_embeddings(monkeypatch):
    """Companion memory search embeds text with the tenant's Gemini/Jina key. Tests never call out:
    embed() gives fake_embedding vectors (a test about embedding failures patches it again)."""
    from app.companion import memory_embed

    async def embed(texts, kind, tenant_id, model=None, retries=True):
        return [fake_embedding(t) for t in texts]
    monkeypatch.setattr(memory_embed, "embed", embed)


@pytest.fixture(autouse=True)
def _no_shared_rewrite(monkeypatch):
    """A reply starts one small rewrite call that both searches share (engine._shared_rewrite). Most
    tests script the LLM answers one by one and are not about that call, so it is off by default; the
    tests about it (test_companion_memory_router.py) switch the real one back on."""
    from app.companion import engine

    monkeypatch.setattr(engine, "_shared_rewrite", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _no_chip_starter_sets(monkeypatch):
    """A reply short of chips asks for the character's starter set: a model call in the background, which would
    take the next scripted LLM answer. Off by default; test_companion_chip_pair.py tests it."""
    from app.companion import chip_pair

    monkeypatch.setattr(chip_pair, "_schedule_seed", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _kb_helper_inline(monkeypatch):
    """The knowledge base reads PDFs in a helper process. Tests fake those reads with closures,
    which cannot cross to another process, so the helper runs inline (in a thread) by default;
    test_companion_kb_helper.py switches the real one back on."""
    from app.companion.kb import helper

    monkeypatch.setattr(helper, "INLINE", True)


@pytest.fixture(autouse=True)
def _no_live_blocked_lookup(monkeypatch):
    """Every WhatsApp / Instagram / Facebook / Telegram / SMS send first asks "is this person blocked?"
    (services/blocked_guard.py), which reads the tenant's blocked leads. Tests never reach the real
    database for that: the lookup sees an empty in-memory one (nobody blocked) unless a test gives
    blocked_guard its own get_supabase. The 60-second caches start and end empty."""
    from app.services import blocked_guard
    from tests.fake_supabase import FakeSupabase

    blocked_guard.invalidate()
    blocked_guard._number_cache.clear()
    monkeypatch.setattr(blocked_guard, "get_supabase", lambda: FakeSupabase())
    yield
    blocked_guard.invalidate()
    blocked_guard._number_cache.clear()


@pytest.fixture(autouse=True)
def _no_live_chat_cutoff_lookup(monkeypatch):
    """Before every Mem0 save, Release B reads the person's chat cutoff (release_b_bootstrap.
    turns_before_chat_cutoff). A test that gives Card V1's store its own database (store.get_supabase) is
    read from it; any other test reads an empty in-memory one (no owner ever deleted a memory)."""
    from app.companion import release_b_bootstrap, store
    from tests.fake_supabase import FakeSupabase

    real, empty = store.get_supabase, FakeSupabase()
    monkeypatch.setattr(release_b_bootstrap, "_chat_db",
                        lambda: empty if store.get_supabase is real else store.get_supabase())


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """Tests never leave the machine. A call nobody faked (301 tests on 2026-11-26 read app_settings
    through the real client) is refused at once, the way an unreachable database fails, with no retry wait: on
    CI those reads retried against an address that does not exist and the run took 4.5 hours, and
    on a laptop they reached the live database. test_supabase_retry.py is unaffected: it hands the
    retry code its own fake transport. Seeing this error in a new test means: fake that call."""
    import httpx

    def refuse(self, request):
        raise httpx.ConnectError("tests never reach the network: fake this call", request=request)

    async def refuse_async(self, request):
        raise httpx.ConnectError("tests never reach the network: fake this call", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse_async)
    monkeypatch.setattr("app.db.supabase._BACKOFF_SECONDS", 0)
    # postgrest 2.34+ (what CI installs; requirements.txt has no upper pin) also retries a failed GET
    # itself, sleeping 1 s, 2 s, 4 s: 14 s per settings read. Its arguments changed between versions.
    monkeypatch.setattr("postgrest._sync.request_builder.get_retry_delay", lambda *a, **k: 0, raising=False)


# ---- Release B stores: every existing store test also runs against a throwaway Postgres ----------------------------
from tests.release_b_pg_support import pg_cluster, pg_target, release_b_backend   # noqa: E402,F401  (fixtures)
from tests.release_b_pg_modules import EXCLUDED_TESTS, PG_MODULES                 # noqa: E402


def pytest_generate_tests(metafunc):
    if metafunc.module.__name__.rsplit(".", 1)[-1] in PG_MODULES and "release_b_backend" in metafunc.fixturenames:
        metafunc.parametrize("release_b_backend", ["sqlite", "postgres"], indirect=True)


def pytest_collection_modifyitems(config, items):
    """Drop the Postgres twin of a test that is about a SQLite file itself (see release_b_pg_modules.EXCLUDED_TESTS)."""
    dropped = [i for i in items if i.nodeid.rsplit("/", 1)[-1] in EXCLUDED_TESTS]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = [i for i in items if i not in dropped]
