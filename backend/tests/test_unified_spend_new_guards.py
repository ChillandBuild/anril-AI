from concurrent.futures import ThreadPoolExecutor
import pytest
from app.companion.memory_v3.shared.spend_ledger import SpendLedger, BudgetExceededError
from app.companion.memory_v3.mem0_native import NativeEmbedderBridge
from test_shared_spend_integration import _make_ledger_guard


def test_atomic_approval_cap(tmp_path):
    ledger = SpendLedger(tmp_path / 'cap.db')
    ledger.set_budget('global', 10)
    def reserve(i):
        try:
            ledger.reserve(idempotency_key=str(i), budget_key='global', kind='writer', engine='ninai', category='all', provider='openrouter', model_id='model', estimated_usd=0.6, approval_cap_usd=1)
            return True
        except BudgetExceededError:
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(8))) == 1


def test_paid_vector_without_usage_halts(tmp_path):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0)
    bridge = NativeEmbedderBridge(lambda text, task: [0.1] * 768, spend_guard=guard, embed_usd_per_1m_tokens=0.1)
    with pytest.raises(RuntimeError, match='verified usage'):
        bridge.embed_document('hello')
    assert ledger.summary('global')['counts']['unresolved'] == 1


def test_paid_embedding_settles_provider_usage(tmp_path):
    ledger, guard = _make_ledger_guard(tmp_path, cap_usd=1.0)
    bridge = NativeEmbedderBridge(lambda text, task: {'vector': [0.1] * 768, 'usage': {'embedding_tokens': 1}, 'provider': 'google', 'model': 'gemini-embedding-2'}, spend_guard=guard, embed_usd_per_1m_tokens=0.1)
    bridge.embed_document('hello')
    assert ledger.summary('global')['counts']['settled'] == 1


@pytest.mark.parametrize("kind", ["writer", "embedding"])
def test_replayed_reservation_is_not_permission_to_dispatch_twice(tmp_path, kind):
    from tests.test_shared_spend_integration import _make_ledger_guard
    from app.companion.memory_v3.shared.spend_guard import ApprovalRequiredError

    ledger, guard = _make_ledger_guard(tmp_path)
    reserve = guard.reserve_writer if kind == "writer" else guard.reserve_embedding
    extra = {"category": "native"} if kind == "writer" else {}
    args = dict(idempotency_key="same-op", engine="mem0_native", provider="google",
                model_id="model", estimated_usd=0.001, **extra)
    reserve(**args)
    with pytest.raises(ApprovalRequiredError):
        reserve(**args)
