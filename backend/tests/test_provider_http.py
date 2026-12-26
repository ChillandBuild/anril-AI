from unittest.mock import Mock
import pytest
from app.companion.memory_v3 import provider_http as http


def guard():
    return Mock(spec=http.SpendGuard)


def test_writer_cost_and_upstream(monkeypatch):
    g = guard()
    transport = http.OpenRouterHTTP('key', g)
    payload = {'max_tokens': 128, 'model': 'thinkingmachines/inkling-2-mini', 'provider': {'allow_fallbacks': False}}
    post = Mock(return_value=(200, {'model': 'thinkingmachines/inkling-2-mini', 'provider': 'upstream', 'usage': {'cost': 0.01}}))
    monkeypatch.setattr(http, '_post', post)
    assert transport.dispatch_reserved(g, 'id', 'openrouter', payload, 5)[1]['upstream_provider'] == 'upstream'
    g.claim_dispatch.assert_called_once_with('id', provider='openrouter', model_id='thinkingmachines/inkling-2-mini', kind='writer')
    assert post.call_args.args[0] == 'openrouter.ai'
    post.return_value = (200, {'model': 'thinkingmachines/inkling-2-mini', 'usage': {}})
    with pytest.raises(RuntimeError):
        transport.dispatch_reserved(g, 'id2', 'openrouter', payload, 5)


def test_guard_and_fallback_rejected(monkeypatch):
    g = guard()
    post = Mock()
    monkeypatch.setattr(http, '_post', post)
    transport = http.OpenRouterHTTP('key', g)
    with pytest.raises(ValueError):
        transport.dispatch_reserved(guard(), 'id', 'openrouter', {'model': 'x', 'provider': {'allow_fallbacks': False}}, 5)
    with pytest.raises(ValueError):
        transport.dispatch_reserved(g, 'id', 'openrouter', {'model': 'x'}, 5)
    post.assert_not_called()


def test_embedding_usage_and_provenance(monkeypatch):
    g = guard()
    post = Mock(return_value=(200, {'embedding': {'values': [1]}}))
    monkeypatch.setattr(http, '_post', post)
    transport = http.GeminiHTTP('key', g)
    with pytest.raises(RuntimeError):
        transport.dispatch_reserved(g, 'id', 'text', 'RETRIEVAL_QUERY')
    post.return_value = (200, {'embedding': {'values': [1]}, 'usageMetadata': {'promptTokenCount': 2}})
    result = transport.dispatch_reserved(g, 'id2', 'text', 'RETRIEVAL_QUERY')
    assert result['identity_provenance'] == 'configured_google_endpoint'
    assert result['reported_model'] is None
    assert post.call_args.args[0] == 'generativelanguage.googleapis.com'


def test_two_probes_one_approval(tmp_path, monkeypatch):
    from tests.test_shared_spend_integration import _approval, _ok_openrouter_body
    from evals.companion_memory.verify_provider_billing import verify, MODELS, MAX_USD
    approval = _approval(run_id="trial", budget_key="trial", max_usd=MAX_USD, allowed_models=MODELS)
    status, body = _ok_openrouter_body(MODELS[0])
    body["usage"]["cost"] = 0.000004
    response = {"data": [{"embedding": [0.1] * 768}], "model": "google/gemini-embedding-2",
                "usage": {"prompt_tokens": 10, "cost": 0.000002}}
    post = Mock(side_effect=[(status, body), (200, response)])
    monkeypatch.setattr(http, "_post", post)
    result = verify(tmp_path, "test", approval)
    assert result["billing"]["counts"]["settled"] == 2
    assert result["billing"]["settled_usd"] == pytest.approx(0.000006)
    assert result["writer_ok"] and result["embedding_ok"]
    with pytest.raises(FileExistsError):
        verify(tmp_path, "test", approval)
    assert post.call_count == 2


def test_missing_cost_stops_before_embedding(tmp_path, monkeypatch):
    from tests.test_shared_spend_integration import _approval, _ok_openrouter_body
    from evals.companion_memory.verify_provider_billing import verify, MODELS, MAX_USD
    from app.companion.memory_v3.shared.spend_ledger import SpendLedger
    approval = _approval(run_id="trial", budget_key="trial", max_usd=MAX_USD, allowed_models=MODELS)
    post = Mock(return_value=_ok_openrouter_body(MODELS[0]))
    monkeypatch.setattr(http, "_post", post)
    with pytest.raises(RuntimeError):
        verify(tmp_path, "test", approval)
    assert post.call_count == 1
    summary = SpendLedger(tmp_path / "trial" / "spending.sqlite3").summary("trial")
    assert summary["halted"] and summary["unresolved_usd"] > 0


def test_live_claim_is_scoped_and_single_use(tmp_path, monkeypatch):
    from tests.test_shared_spend_integration import _approval
    from evals.companion_memory.verify_provider_billing import MODELS, MAX_USD
    from app.companion.memory_v3.shared.spend_guard import ApprovalRequiredError
    from app.companion.memory_v3.shared.spend_ledger import (
        GLOBAL_BUDGET_KEY, IdempotencyConflictError, InvalidRequestError, SpendLedger,
    )

    ledger = SpendLedger(tmp_path / "test.sqlite3")
    for key in (GLOBAL_BUDGET_KEY, "trial"):
        ledger.set_budget(key, MAX_USD)
    approval = _approval(run_id="trial", budget_key="trial", max_usd=MAX_USD, allowed_models=MODELS)
    approved = http.SpendGuard(ledger, budget_key="trial", approval=approval, expected_run_id="trial")
    params = dict(provider="openrouter", model_id=MODELS[0])
    reserved = approved.reserve_writer(idempotency_key="probe", engine="mem0_native",
                                       category="native", estimated_usd=0.0001, **params)
    with pytest.raises(ApprovalRequiredError):
        http.SpendGuard(ledger).claim_dispatch(reserved, kind="writer", **params)
    with pytest.raises(InvalidRequestError):
        approved.claim_dispatch(reserved, kind="embedding", **params)
    with pytest.raises(InvalidRequestError):
        approved.claim_dispatch(reserved, kind="writer", provider="google", model_id=MODELS[0])
    payload = {"model": MODELS[0], "max_tokens": 64, "provider": {"allow_fallbacks": False}}
    post = Mock(return_value=(200, {"model": MODELS[0], "usage": {"cost": 0.00001}}))
    monkeypatch.setattr(http, "_post", post)
    transport = http.OpenRouterHTTP("test", approved)
    transport.dispatch_reserved(approved, reserved, "openrouter", payload, 5)
    with pytest.raises(IdempotencyConflictError):
        transport.dispatch_reserved(approved, reserved, "openrouter", payload, 5)
    post.assert_called_once()
