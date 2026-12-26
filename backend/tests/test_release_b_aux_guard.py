import asyncio
from unittest.mock import AsyncMock, Mock

from app.companion import engine
from app.companion.reply_format import ReplyFormat


# Contract (23 Dec, Option C approved 24 Dec): Release B agents keep knowledge retrieval,
# chips and error chips (reply parity), on their legacy routes. Inside a Release B turn each
# of those calls is also reserved and booked in the client's Release B spending ledger
# (tests/test_release_b_aux_spend.py). A turn the gate refuses (blocked, unverified,
# budget-stopped, halted, a charge held) fails in _live_companion before any of them run:
# see test_release_b_blocked_turn_spends_nothing_on_auxiliaries below and
# tests/test_release_b_spend_stop.py.


def test_release_b_knowledge_searches_like_legacy(monkeypatch):
    result = object()
    search = AsyncMock(return_value=result)
    monkeypatch.setattr(engine.kb_search, 'search', search)
    companion = {'id': 'c', 'knowledge_collection_id': 'k', '_release_b': object()}
    assert asyncio.run(engine._knowledge('t', companion, 'hello', [])) is result
    search.assert_awaited_once()


def test_release_b_chips_use_the_same_chip_model_as_legacy(monkeypatch):
    two = AsyncMock(return_value=['a', 'b'])
    monkeypatch.setattr(engine.chip_pair, 'two', two)
    monkeypatch.setattr(engine.chip_pair, 'remember', Mock())
    companion = {'id': 'c', '_release_b': object(), 'language': 'en'}
    asyncio.run(engine._shaped('t', 'hello', None, None, None, companion, ReplyFormat(), 'hello'))
    two.assert_awaited_once()


def test_release_b_prefetches_chip_embeddings_like_legacy(monkeypatch):
    prefetch = Mock()
    monkeypatch.setattr(engine.chip_repeats, 'prefetch', prefetch)
    engine._prefetch_asked('t', ReplyFormat(), 'hello', {'_release_b': object()})
    engine._prefetch_asked('t', ReplyFormat(), 'hello', {})
    assert prefetch.call_count == 2


def test_release_b_blocked_turn_spends_nothing_on_auxiliaries(monkeypatch):
    import pytest
    from app.companion import release_b_runtime as rbr

    search = AsyncMock(side_effect=AssertionError('knowledge search on a refused turn'))
    two = AsyncMock(side_effect=AssertionError('chip call on a refused turn'))
    monkeypatch.setattr(engine.kb_search, 'search', search)
    monkeypatch.setattr(engine.chip_pair, 'two', two)
    monkeypatch.setattr(engine.store, 'get_companion', AsyncMock(return_value={'id': 'c', 'status': 'live'}))
    monkeypatch.setattr(engine, '_release_b_effective', lambda *a, **k: Mock(reply_route='openrouter'))

    class _Blocked:
        def ensure_dispatch_allowed(self, eff):
            raise rbr.ReleaseBDispatchBlockedError('budget', tenant_id='t', agent_id='c',
                                                   engine='mem0_oss', reasons=('budget_stopped',))
    monkeypatch.setattr(rbr, 'get_runtime', lambda: _Blocked())
    with pytest.raises(engine.ReleaseBNotAvailable):
        asyncio.run(engine._live_companion('t', 'c'))
    search.assert_not_called()
    two.assert_not_called()


def test_legacy_knowledge_still_searches(monkeypatch):
    result = object()
    search = AsyncMock(return_value=result)
    monkeypatch.setattr(engine.kb_search, 'search', search)
    companion = {'id': 'c', 'knowledge_collection_id': 'k'}
    assert asyncio.run(engine._knowledge('t', companion, 'hello', [])) is result
    search.assert_awaited_once()


def test_release_b_agentic_path_fails_closed(monkeypatch):
    import pytest

    llm = AsyncMock()
    monkeypatch.setattr(engine.ai_reply, '_llm_chat_with_tools', llm)
    with pytest.raises(engine.ReleaseBNotAvailable):
        asyncio.run(engine._agentic({'_release_b': object()}, 'provider', 't', {}, {}, 'hello', [], '',
                                    'calm', [], 0, None, Mock(sources='all'), clock='now'))
    llm.assert_not_called()
