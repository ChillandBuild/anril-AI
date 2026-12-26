"""Offline, zero-cost planner for the targeted GPT-6 Luna memory reliability rerun.

Strictly read-only: verifies frozen manifest SHA-256 hashes, prints exact deduplicated
prefix checks, verifies revised writer rules length, and computes cached vs uncached
API call and INR cost estimates using verified `long-luna-holdout-01/experiment/ledger.json`
rates. Makes NO network or paid API calls.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.companion.memory_v3.mem0_oss_adapter import (  # noqa: E402
    ANRIL_BOUNDED_CONTEXT_RULES,
    ANRIL_WRITER_RULES,
    VALID_WRITER_MODES,
    format_turn_pair_block,
)

BASELINE_DIR = BACKEND_DIR / "evals/companion_memory/results/private/long-luna-holdout-01"
MODES = {
    "min": {"KT2": 24, "JT1": 24, "JT2": 48},
    "recommended": {"KT1": 48, "KT2": 48, "JT1": 48, "JT2": 48},
}
# Verified rates from long-luna-holdout-01/experiment/ledger.json:
R_IN = 0.05e-6       # openai/gpt-6-luna uncached input ($0.05/1M)
R_CACHE = 0.005e-6   # openai/gpt-6-luna cached input ($0.005/1M)
R_CW = 0.0625e-6     # openai/gpt-6-luna 30m cache write ($0.0625/1M)
R_OUT = 0.25e-6      # openai/gpt-6-luna output incl. reasoning ($0.25/1M)
R_EMB = 0.20e-6      # gemini-embedding-2 input ($0.20/1M)
FX_REPORT = 96.70
FX_GUARD = 100.0
CONV_ORDER = ["KT1", "KT2", "JT1", "JT2"]
FAILING = {"KT2-03", "JT1-03", "JT2-04"}


def verify_manifest(base: Path) -> dict[str, str]:
    manifest = json.loads((base / "manifest.json").read_text())
    for fname, expected in manifest.items():
        actual = hashlib.sha256((base / fname).read_bytes()).hexdigest()
        if actual != expected:
            raise SystemExit(f"Manifest mismatch on {fname}: expected {expected}, got {actual}")
    return manifest


def _tok(usage: dict) -> tuple[int, int, int, int]:
    pd = usage.get("prompt_tokens_details") or {}
    return (
        int(usage.get("prompt_tokens", 0)),
        int(pd.get("cached_tokens", 0)),
        int(pd.get("cache_write_tokens", 0)),
        int(usage.get("completion_tokens", 0)),
    )


def build_plan(
    mode: str = "recommended",
    *,
    writer_mode: str = "bounded_context",
    reuse_query_embeddings: bool = True,
) -> dict:
    if writer_mode not in VALID_WRITER_MODES:
        raise SystemExit(f"Unsupported writer_mode {writer_mode!r}; expected {sorted(VALID_WRITER_MODES)}")
    verify_manifest(BASELINE_DIR)
    inputs = json.loads((BASELINE_DIR / "inputs.json").read_text())
    ledger = json.loads((BASELINE_DIR / "experiment/ledger.json").read_text())
    cutoffs = MODES[mode]

    checks: list[dict] = []
    pair_tokens = 0
    for idx, conv in enumerate(CONV_ORDER):
        max_turn = cutoffs.get(conv, 0)
        if not max_turn:
            continue
        turns = inputs[idx]["turns"]
        prev_msg: dict[str, str] | None = None
        for turn in turns[:max_turn]:
            turn_msg = {"role": turn["role"], "content": turn["content"]}
            if turn["role"] == "user" and writer_mode == "bounded_context":
                # Conservative 3.0 chars/token (Tamil/Tanglish skews shorter chars/token in BPE).
                block = format_turn_pair_block(prev_msg, turn_msg)
                pair_tokens += round(len(block) / 3.0)
            prev_msg = turn_msg
        for cid, cutoff, question in inputs[idx]["probes"]:
            if int(cutoff) <= max_turn:
                checks.append(
                    {
                        "id": cid,
                        "conv": conv,
                        "cutoff": int(cutoff),
                        "is_failure": cid in FAILING,
                        "question": question,
                    }
                )

    writes = [
        r
        for r in ledger
        if r.get("kind") == "write"
        and r.get("state") == "ok"
        and int(r["turn"]) <= cutoffs.get(str(r["id"]).split("-")[0], 0)
    ]
    n_w = len(writes)
    n_probes = len(checks)
    bpt = sum(_tok(r["usage"])[0] for r in writes)
    bct = sum(_tok(r["usage"])[1] for r in writes)
    bcwt = sum(_tok(r["usage"])[2] for r in writes)
    bot = sum(_tok(r["usage"])[3] for r in writes)

    # Static system suffix delta by writer mode (conservative 3.6 chars/tok).
    extra_static_chars = 0
    if writer_mode == "enhanced":
        extra_static_chars = len(ANRIL_WRITER_RULES)
    elif writer_mode == "bounded_context":
        extra_static_chars = len(ANRIL_WRITER_RULES) + len(ANRIL_BOUNDED_CONTEXT_RULES)
    rules_tok = round(extra_static_chars / 3.6)
    base_sys_tok = 7609
    new_pt = bpt + n_w * rules_tok + pair_tokens
    if writer_mode == "baseline":
        new_ct, new_cwt = bct, bcwt
    else:
        new_ct = bct + max(0, n_w - 1) * rules_tok - base_sys_tok
        new_cwt = bcwt + base_sys_tok + rules_tok + pair_tokens
    uncached_rem = max(0, new_pt - new_ct - new_cwt)
    # Calibrated from actual luna-revised-12-v1 run (+32.81 out tok/call, 5,917 emb tok / 95 docs).
    extra_out_per_call = 0 if writer_mode == "baseline" else 35
    new_out = bot + n_w * extra_out_per_call

    avg_doc = 5917 / 95
    avg_q = 10698 / 288
    n_doc = n_w
    n_q_ingest = 0 if reuse_query_embeddings else n_w
    n_q_probes = 0 if reuse_query_embeddings else n_probes
    n_q_total = n_q_ingest + n_q_probes
    emb_tok = round(n_doc * avg_doc + n_q_total * avg_q)

    usd_cached = new_ct * R_CACHE + new_cwt * R_CW + uncached_rem * R_IN + new_out * R_OUT + emb_tok * R_EMB
    usd_uncached = new_pt * R_IN + new_out * R_OUT + emb_tok * R_EMB
    serial_s = n_w * 6.67 + (n_doc + n_q_total) * 0.91
    wall_min = serial_s / 1.96 / 60.0
    cap_inr = 6.0 if mode == "min" else 12.0
    output_dir = (
        f"luna-{writer_mode.replace('_', '-')}-{n_probes}-v1"
        if writer_mode != "baseline"
        else f"luna-baseline-{n_probes}"
    )

    return {
        "mode": mode,
        "output_dir": str(BASELINE_DIR / output_dir),
        "manifest_verified": True,
        "pipeline_flags": {
            "writer_mode": writer_mode,
            "enhance_writer": writer_mode in ("enhanced", "bounded_context"),
            "reuse_query_embeddings": reuse_query_embeddings,
            "model": "openai/gpt-6-luna",
            "embedding_model": "gemini-embedding-2",
            "reply_model": None,
            "paid_grader": None,
        },
        "conversations": len(cutoffs),
        "cutoffs": cutoffs,
        "checks_count": n_probes,
        "check_ids": [c["id"] for c in checks],
        "failing_checks": sorted(c["id"] for c in checks if c["is_failure"]),
        "calls": {
            "writer": n_w,
            "embed_document": n_doc,
            "embed_query_ingest": n_q_ingest,
            "embed_query_probes": n_q_probes,
            "embed_query_reused": n_w + n_probes if reuse_query_embeddings else 0,
            "embed_total": n_doc + n_q_total,
            "total_api_calls": n_w + n_doc + n_q_total,
        },
        "tokens": {
            "writer_rules_chars": extra_static_chars,
            "writer_rules_est_tokens": rules_tok,
            "turn_pair_dynamic_est_tokens": pair_tokens,
            "input_total": new_pt,
            "input_cached": new_ct,
            "input_cache_write": new_cwt,
            "input_other_uncached": uncached_rem,
            "output_total": new_out,
            "embed_total": emb_tok,
        },
        "cost": {
            "cached_usd": round(usd_cached, 6),
            "cached_inr_report_96_70": round(usd_cached * FX_REPORT, 3),
            "cached_inr_guard_100": round(usd_cached * FX_GUARD, 3),
            "uncached_usd": round(usd_uncached, 6),
            "uncached_inr_report_96_70": round(usd_uncached * FX_REPORT, 3),
            "uncached_inr_guard_100": round(usd_uncached * FX_GUARD, 3),
            "recommended_hard_cap_inr": cap_inr,
        },
        "est_wall_minutes": round(wall_min, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=sorted(MODES), default="recommended")
    parser.add_argument("--writer-mode", choices=sorted(VALID_WRITER_MODES), default="bounded_context")
    parser.add_argument("--no-reuse-query-embeddings", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            build_plan(
                args.mode,
                writer_mode=args.writer_mode,
                reuse_query_embeddings=not args.no_reuse_query_embeddings,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
