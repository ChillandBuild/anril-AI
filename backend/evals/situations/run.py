"""Situations matching eval: which cut-offs pick the right WHEN -> DO card for a customer message.

    cd backend && python -m evals.situations.run --key-tenant <tenant_uuid> [--cache <file>] [--out <file>]

Cards (cards.jsonl: 2 real cards plus synthetic ones for an astrology app and a companionship app)
and messages (fixture.jsonl: English, Tamil script and Tanglish, some expecting no card) are matched
the way production does it (services/situations.py):
  semantic  Jina WHEN embeddings (passage task) vs the message embedding (query task), cosine,
            the TOP_N best at or above MIN_SIMILARITY (computed here, not through match_situations).
  keyword   situations.keyword_score, the TOP_N best above 0 and at or above KEYWORD_CUTOFF.
  combined  semantic, and keyword when semantic finds nothing (what select_cards does).
Each message is matched only against its own business's cards. The key tenant supplies the Jina key.

Per row: hit = the expected card is among those chosen; miss = it is not; wrong = any OTHER card
was chosen too (production sends every chosen card, so a wrong extra card counts even next to the
right one: a row can be hit + wrong); false = a card chosen for a message that expects none.
"False hits" = wrong + false rows. A cut-off is chosen with zero false hits and the most hits.

Nothing is written to the database. --cache keeps the embeddings (no client text) so a re-run is free.
"""
import argparse
import asyncio
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent.parent))

from app.services import embeddings  # noqa: E402
from app.services import situations  # noqa: E402

CUTOFFS = [round(0.30 + 0.05 * i, 2) for i in range(9)]   # 0.30 .. 0.70
LANGS = ("en", "ta", "tanglish")


def load(name: str) -> list[dict]:
    return [json.loads(line) for line in (HERE / name).read_text().splitlines() if line.strip()]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


async def embed_all(cards: list[dict], rows: list[dict], key_tenant: str, cache: Path | None) -> tuple[list, list]:
    whens = [c["when"] for c in cards]
    messages = [r["message"] for r in rows]
    if cache and cache.exists():
        saved = json.loads(cache.read_text())
        if saved.get("whens") == whens and saved.get("messages") == messages:
            print("Embeddings from cache: no Jina calls.")
            return saved["card_vectors"], saved["message_vectors"]
    print(f"Jina calls: 1 batch of {len(whens)} WHEN lines + {len(messages)} single queries "
          f"(~{sum(len(t) for t in whens + messages) // 4:,} tokens). Estimated cost: under Rs 1.")
    card_vectors = await embeddings.embed_texts(whens, input_type="document", tenant_id=key_tenant)
    message_vectors = [await embeddings.embed_query(m, tenant_id=key_tenant) for m in messages]
    if cache:
        cache.write_text(json.dumps({"whens": whens, "messages": messages,
                                     "card_vectors": card_vectors, "message_vectors": message_vectors}))
    return card_vectors, message_vectors


def top(scored: list[tuple[float, int]], cutoff: float) -> list[int]:
    """Card indexes chosen: score above 0 and at or above the cut-off, best first, at most TOP_N."""
    best = sorted((t for t in scored if t[0] > 0 and t[0] >= cutoff), key=lambda t: (-t[0], t[1]))
    return [i for _, i in best[:situations.TOP_N]]


def outcome(chosen: list[int], expected: int | None) -> list[str]:
    """Labels for one row: hit or miss (plus wrong if any other card was chosen), or false / none_ok."""
    if expected is None:
        return ["false" if chosen else "none_ok"]
    labels = ["hit" if expected in chosen else "miss"]
    if any(i != expected for i in chosen):
        labels.append("wrong")
    return labels


def tally(outcomes: list[tuple[str, list[str]]]) -> dict:
    """{lang: {hit, wrong, miss, false, none_ok}} plus "all" (row counts per label)."""
    out = {lang: dict.fromkeys(("hit", "wrong", "miss", "false", "none_ok"), 0) for lang in (*LANGS, "all")}
    for lang, labels in outcomes:
        for label in labels:
            out[lang][label] += 1
            out["all"][label] += 1
    return out


def false_hits(t: dict) -> int:
    return t["all"]["wrong"] + t["all"]["false"]


def choose(sweep: dict) -> tuple[float, bool]:
    """(cut-off, clean): zero false hits and the most hits; ties take the middle of the tied run.
    clean=False when no cut-off has zero false hits (then the fewest false hits, most hits)."""
    clean = [c for c in CUTOFFS if false_hits(sweep[c]) == 0]
    pool = clean or sorted(CUTOFFS, key=lambda c: false_hits(sweep[c]))[:1]
    best = max(sweep[c]["all"]["hit"] for c in pool)
    tied = [c for c in pool if sweep[c]["all"]["hit"] == best]
    return tied[len(tied) // 2], bool(clean)


def print_sweep(name: str, sweep: dict) -> None:
    print(f"\n{name}: hits / false hits (rows with a wrong card + cards for a no-card message) / misses")
    print("  cut   " + "".join(f"{lang:>16s}" for lang in (*LANGS, "all")))
    for c in CUTOFFS:
        cells = "".join(f"{t['hit']:>6d} /{t['wrong'] + t['false']:>3d} /{t['miss']:>3d}"
                        for t in (sweep[c][lang] for lang in (*LANGS, "all")))
        print(f"  {c:.2f} {cells}")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key-tenant", required=True, help="supplies the Jina key; nothing is written")
    parser.add_argument("--cache", default=None, help="embeddings cache file (keep it outside the repo)")
    parser.add_argument("--out", default=str(HERE / "results.json"))
    args = parser.parse_args()

    cards, rows = load("cards.jsonl"), load("fixture.jsonl")
    index = {(c["business"], c["when"]): i for i, c in enumerate(cards)}
    card_vectors, message_vectors = await embed_all(cards, rows, args.key_tenant,
                                                    Path(args.cache) if args.cache else None)

    scored = []    # per row: (lang, expected index or None, semantic [(score, i)], keyword [(score, i)])
    for r, vector in zip(rows, message_vectors):
        own = [i for i, c in enumerate(cards) if c["business"] == r["business"]]
        expected = index[(r["business"], r["expected_when"])] if r["expected_when"] else None
        scored.append((r["lang"], expected,
                       [(cosine(vector, card_vectors[i]), i) for i in own],
                       [(situations.keyword_score(cards[i]["when"], r["message"]), i) for i in own]))

    sweeps = {mode: {c: tally([(lang, outcome(top(s if mode == "semantic" else k, c), e))
                               for lang, e, s, k in scored]) for c in CUTOFFS}
              for mode in ("semantic", "keyword")}
    for mode, sweep in sweeps.items():
        print_sweep(mode, sweep)
    chosen = {mode: choose(sweep) for mode, sweep in sweeps.items()}

    def combined(sem_cut: float, kw_cut: float) -> dict:
        return tally([(lang, outcome(top(s, sem_cut) or top(k, kw_cut), e)) for lang, e, s, k in scored])

    grid = {(a, b): combined(a, b) for a in CUTOFFS for b in CUTOFFS}
    sem_cut, kw_cut = chosen["semantic"][0], chosen["keyword"][0]
    both = grid[(sem_cut, kw_cut)]
    print(f"\nChosen: semantic {sem_cut:.2f} (zero false hits: {chosen['semantic'][1]}), "
          f"keyword {kw_cut:.2f} (zero false hits: {chosen['keyword'][1]})")
    print("Combined (semantic, keyword when semantic finds nothing) at the chosen pair:")
    for lang in (*LANGS, "all"):
        t = both[lang]
        print(f"  {lang:9s} hits {t['hit']:2d}  false hits {t['wrong'] + t['false']:2d}  misses {t['miss']:2d}")
    clean_pairs = [p for p, t in grid.items() if false_hits(t) == 0]
    if clean_pairs:
        best = max(clean_pairs, key=lambda p: (grid[p]["all"]["hit"], -abs(p[0] - sem_cut) - abs(p[1] - kw_cut)))
        print(f"Best combined pair with zero false hits: semantic {best[0]:.2f}, keyword {best[1]:.2f} "
              f"-> {grid[best]['all']['hit']} hits")

    detail = []
    for n, (lang, e, s, k) in enumerate(scored, start=1):
        sem_rank = sorted(s, key=lambda t: -t[0])
        kw_rank = sorted(k, key=lambda t: -t[0])
        detail.append({
            "row": n, "lang": lang, "expects_card": e is not None,
            "semantic_expected": round(next((v for v, i in s if i == e), 0.0), 3) if e is not None else None,
            "semantic_rank": next((p for p, (_, i) in enumerate(sem_rank, 1) if i == e), None),
            "semantic_best_other": round(max((v for v, i in s if i != e), default=0.0), 3),
            "keyword_expected": round(next((v for v, i in k if i == e), 0.0), 3) if e is not None else None,
            "keyword_best_other": round(max((v for v, i in k if i != e), default=0.0), 3),
            "keyword_top": round(kw_rank[0][0], 3) if kw_rank else 0.0,
            "semantic_top": round(sem_rank[0][0], 3) if sem_rank else 0.0,
        })
    Path(args.out).write_text(json.dumps({
        "cards": len(cards), "rows": len(rows),
        "chosen": {"semantic": sem_cut, "keyword": kw_cut},
        "zero_false_hits": {mode: ok for mode, (_, ok) in chosen.items()},
        "sweep": {mode: {f"{c:.2f}": sweep[c] for c in CUTOFFS} for mode, sweep in sweeps.items()},
        "combined_at_chosen": both,
        "rows_detail": detail,
    }, ensure_ascii=False, indent=1))
    print(f"\nWrote {args.out}")


if __name__ == "__main__":
    from app.services import token_meter
    token_meter.mark_process_as_testing()   # AI Spend: this run's spend is Testing, not the client's
    asyncio.run(main())
