"""Two synthetic probes. No CLI, retries, customer payloads or automatic approvals."""
import json
from dataclasses import replace
from pathlib import Path

from app.companion.memory_v3.mem0_native import NativeEmbedderBridge, NativeWriterAdapter
from app.companion.memory_v3.provider_http import OpenRouterEmbeddingHTTP, OpenRouterHTTP
from app.companion.memory_v3.shared.registry import EMBEDDING_MODEL, Pricing, Registry
from app.companion.memory_v3.shared.spend_guard import RunApproval, SpendGuard
from app.companion.memory_v3.shared.spend_ledger import GLOBAL_BUDGET_KEY, SpendLedger

WRITER = "thinkingmachines/inkling-2-mini"
MODELS = (WRITER, EMBEDDING_MODEL)
MAX_USD = 0.005  # Hard internal limit, below INR 1 even at INR 150 per USD.


def verify(directory: Path, api_key: str, approval: RunApproval) -> dict:
    """Use a new, private directory per approval. Never resume an ambiguous attempt."""
    if (approval.run_id != approval.budget_key or approval.budget_key == GLOBAL_BUDGET_KEY
            or approval.allowed_models != MODELS or not 0 < approval.max_usd <= MAX_USD):
        raise ValueError("Expected isolated billing-check approval")
    directory.mkdir(mode=0o700, exist_ok=True)
    run = directory / approval.run_id
    if not approval.run_id.isidentifier():
        raise ValueError("Invalid run ID")
    run.mkdir(mode=0o700, exist_ok=False)
    ledger = SpendLedger(run / "spending.sqlite3")
    for key in (GLOBAL_BUDGET_KEY, approval.run_id):
        ledger.set_budget(key, approval.max_usd)
    guard = SpendGuard(ledger, budget_key=approval.run_id, approval=approval,
                       expected_run_id=approval.run_id, max_approval_age_seconds=900)
    registry = Registry()
    spec = replace(registry.get(WRITER), max_output_tokens=192, timeout_seconds=30,
                   pricing=Pricing(0.10, 0.40, source="enforced provider price ceiling"))
    writer = NativeWriterAdapter(WRITER, registry=registry.with_spec(spec),
                                 transport=OpenRouterHTTP(api_key, guard), spend_guard=guard)
    embedder = NativeEmbedderBridge(OpenRouterEmbeddingHTTP(api_key, guard), provider="openrouter",
                                    spend_guard=guard, embed_usd_per_1m_tokens=0.20)
    report = {"run": approval.run_id, "writer_ok": False, "embedding_ok": False}
    try:
        answer = writer.generate_response([
            {"role": "system", "content": 'Extract a fact. Return only JSON like {"memory":[{"text":"User likes tea"}]}.'},
            {"role": "user", "content": "I like coffee."},
        ])
        facts = json.loads(answer)["memory"]
        report["writer_ok"] = any("coffee" in f["text"].casefold() for f in facts)
        if not report["writer_ok"] or guard.summary()["halted"]:
            raise RuntimeError("writer_probe_failed")
        vector = embedder.embed_query("Which drink do I like?")
        report["embedding_ok"] = len(vector) == 768
    finally:
        report["billing"] = guard.summary()
        (run / "receipt.json").write_text(json.dumps(report, indent=2))
    return report
