"""Admin-set cost rates per (provider, model) -- migration 143. Anril funds
every provider account (not the tenant), so cost estimation reads a rate the
admin has entered, never a hardcoded/guessed public price list. A (provider,
model) pair with no configured rate must surface as "unknown", never as ₹0 --
silently zeroing it would understate spend without any indication.

A price change is a row of its own with a start date (migration 396), so old
usage keeps the price of its day: gemini-3.8-flash is ₹0.0725 in to 31 Dec 2026
and ₹0.1451 from 1 Jan 2027."""
from datetime import date

from supabase import Client

RATE_CHANGES = "provider_model_rate_changes"


def get_rate_changes(db: Client) -> dict[tuple[str, str], list[dict]]:
    """{(provider, model): [{"effective_from": "2027-01-01", "input_rate_per_1k_inr", "output_rate_per_1k_inr"}]},
    earliest first."""
    out: dict[tuple[str, str], list[dict]] = {}
    rows = db.table(RATE_CHANGES).select(
        "provider, model, effective_from, input_rate_per_1k_inr, output_rate_per_1k_inr"
    ).execute().data or []
    for r in sorted(rows, key=lambda r: r["effective_from"]):
        out.setdefault((r["provider"], r["model"]), []).append({
            "effective_from": r["effective_from"],
            "input_rate_per_1k_inr": float(r["input_rate_per_1k_inr"]),
            "output_rate_per_1k_inr": float(r["output_rate_per_1k_inr"]),
        })
    return out


def get_rates(db: Client) -> dict[tuple[str, str], dict]:
    """Returns {(provider, model): {"input_rate_per_1k_inr": float, "output_rate_per_1k_inr": float,
    "changes": [dated rates, earliest first]}}. The outer rate is the price before the first change."""
    rows = db.table("provider_model_rates").select(
        "provider, model, input_rate_per_1k_inr, output_rate_per_1k_inr"
    ).execute().data or []
    changes = get_rate_changes(db)
    return {
        (r["provider"], r["model"]): {
            "input_rate_per_1k_inr": float(r["input_rate_per_1k_inr"]),
            "output_rate_per_1k_inr": float(r["output_rate_per_1k_inr"]),
            "changes": changes.get((r["provider"], r["model"]), []),
        }
        for r in rows
    }


def estimate_cost(
    rates: dict[tuple[str, str], dict],
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    on: str | None = None,
) -> float | None:
    """None means no rate configured for this (provider, model) -- callers must
    treat this as "unknown", not zero, and flag it rather than silently summing
    it in as if it cost nothing.
    on: the usage's IST day ("2027-01-03"), or token_usage_rollup's rate_from. None = the first price."""
    rate = rates.get((provider, model))
    if rate is None:
        return None
    if on:
        rate = next((c for c in reversed(rate.get("changes") or []) if c["effective_from"] <= on), rate)
    return (
        (input_tokens / 1000) * rate["input_rate_per_1k_inr"]
        + (output_tokens / 1000) * rate["output_rate_per_1k_inr"]
    )


def upsert_rate(db: Client, provider: str, model: str, input_rate_per_1k_inr: float, output_rate_per_1k_inr: float,
                effective_from: date | None = None) -> None:
    """Save a model's first price, or with effective_from its price from that IST day on."""
    row = {
        "provider": provider,
        "model": model,
        "input_rate_per_1k_inr": input_rate_per_1k_inr,
        "output_rate_per_1k_inr": output_rate_per_1k_inr,
    }
    if effective_from is None:
        db.table("provider_model_rates").upsert(row, on_conflict="provider,model").execute()
    else:
        db.table(RATE_CHANGES).upsert({**row, "effective_from": effective_from.isoformat()},
                                      on_conflict="provider,model,effective_from").execute()
