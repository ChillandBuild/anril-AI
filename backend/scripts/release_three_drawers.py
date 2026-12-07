"""One-off release step for "Knowledge in three drawers" (Profile / Situations / Knowledge).

Run ONCE after migration 372 is applied and the backend is deployed:

    cd backend && python scripts/release_three_drawers.py --dry-run   # counts only, writes nothing
    cd backend && python scripts/release_three_drawers.py             # does it
    cd backend && python scripts/release_three_drawers.py --skip-consistency   # resume without the paid step 4

Steps (each prints a count; safe to re-run, a second run changes nothing):
  1. Files stuck in the old sorter (sort_state sorting / review / failed) get a one-line notice, and
     their pending reviews are discarded. Their `status` is NOT touched: the page keys
     "Upload again" on it.
  2. Every indexed file without a notice gets the no-AI instruction check written.
  3. Every Situation (ai_teach_items kind 'answer') with no WHEN embedding gets one.
  4. The consistency check runs once per business (about 2 AI calls each).
"""
import argparse
import asyncio
import os
import sys
from typing import Awaitable, Callable, Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services import instruction_check  # noqa: E402

NOTICE = "We changed how uploads work. Upload this file again to use it."
STUCK_STATES = ["sorting", "review", "failed"]
# One business's check is 1-2 model calls (llm_json retries once on an unreadable answer); the rough
# price of those calls at today's model prices, in rupees.
CALLS_PER_TENANT = 2
RUPEES_PER_TENANT = 2


def _rows(res) -> list[dict]:
    return res.data if isinstance(res.data, list) else []


def step_notices(db, dry_run: bool) -> dict:
    docs = _rows(
        db.table("knowledge_documents").select("id,notice")
        .in_("sort_state", STUCK_STATES).is_("notice", "null").execute()
    )
    discarded = 0
    for doc in docs:
        pending = _rows(
            db.table("knowledge_reviews").select("id")
            .eq("document_id", doc["id"]).eq("status", "pending").execute()
        )
        discarded += len(pending)
        if dry_run:
            continue
        # Reviews first, notice last: the notice is what takes a file out of this step, so a
        # failure between the two writes is repaired by simply running the script again.
        if pending:
            db.table("knowledge_reviews").update({"status": "discarded"}) \
                .eq("document_id", doc["id"]).eq("status", "pending").execute()
        db.table("knowledge_documents").update({"notice": NOTICE}).eq("id", doc["id"]).execute()
    return {"notices": len(docs), "reviews_discarded": discarded}


def _document_text(db, doc: dict) -> str:
    text = (doc.get("full_text") or "").strip()
    if text:
        return text
    # A file from before full_text was kept is read from its chunks.
    chunks = _rows(
        db.table("knowledge_chunks").select("content,chunk_index")
        .eq("document_id", doc["id"]).order("chunk_index").execute()
    )
    return "\n".join((c.get("content") or "").strip() for c in chunks).strip()


def step_score(db, dry_run: bool) -> dict:
    docs = _rows(
        db.table("knowledge_documents")
        .select("id,full_text,looks_like_instructions,instruction_lines")
        .eq("status", "indexed").is_("notice", "null").execute()
    )
    changed = 0
    for doc in docs:
        result = instruction_check.score(_document_text(db, doc))
        if (
            doc.get("looks_like_instructions") == result.looks_like_instructions
            and doc.get("instruction_lines") == result.lines_flagged
        ):
            continue
        changed += 1
        if not dry_run:
            db.table("knowledge_documents").update({
                "looks_like_instructions": result.looks_like_instructions,
                "instruction_lines": result.lines_flagged,
            }).eq("id", doc["id"]).execute()
    return {"scored": changed, "documents_seen": len(docs)}


def _unembedded(db) -> list[dict]:
    return _rows(
        db.table("ai_teach_items").select("id,tenant_id,prompt")
        .eq("kind", "answer").is_("when_embedding", "null").execute()
    )


async def step_embed(db, dry_run: bool, embed: Callable[..., Awaitable]) -> dict:
    items = _unembedded(db)
    if dry_run:
        return {"embedded": len(items), "embed_failed": 0}
    for item in items:
        await embed(item["tenant_id"], item["id"], item["prompt"] or "")
    # embed_item logs and swallows its own failures, so what is still empty is what failed.
    still_empty = {i["id"] for i in _unembedded(db)} & {i["id"] for i in items}
    return {"embedded": len(items) - len(still_empty), "embed_failed": len(still_empty)}


def _tenants_with_knowledge(db) -> list[str]:
    ids: set[str] = set()
    for table, filters in (
        ("knowledge_documents", {}),
        ("ai_teach_items", {"kind": "answer"}),
        ("app_settings", {"key": "business_description"}),
    ):
        query = db.table(table).select("tenant_id,value" if table == "app_settings" else "tenant_id")
        for col, val in filters.items():
            query = query.eq(col, val)
        for row in _rows(query.execute()):
            if table == "app_settings" and not (row.get("value") or "").strip():
                continue
            if row.get("tenant_id"):
                ids.add(str(row["tenant_id"]))
    return sorted(ids)


async def step_consistency(db, dry_run: bool, check: Callable[..., Awaitable], skip: bool = False) -> dict:
    if skip:
        print("Step 4: skipped (--skip-consistency).")
        return {"tenants_checked": 0, "tenants_failed": 0, "consistency_skipped": True}
    tenants = _tenants_with_knowledge(db)
    cost = (
        f"about {CALLS_PER_TENANT} AI calls each ({len(tenants) * CALLS_PER_TENANT} in all), "
        f"about Rs {len(tenants) * RUPEES_PER_TENANT}"
    )
    if dry_run:
        print(f"Step 4 (dry run): would check {len(tenants)} business(es), {cost}.")
    else:
        print(f"Step 4: consistency check for {len(tenants)} business(es), {cost}.")
    if dry_run:
        return {"tenants_checked": len(tenants), "tenants_failed": 0}
    ok = failed = 0
    for tenant_id in tenants:
        try:
            await check(db, tenant_id)
            ok += 1
        except Exception as e:  # one business failing must not stop the rest
            failed += 1
            print(f"  consistency check failed for {tenant_id}: {e}")
    return {"tenants_checked": ok, "tenants_failed": failed}


async def run(
    db,
    dry_run: bool = False,
    embed: Optional[Callable[..., Awaitable]] = None,
    check: Optional[Callable[..., Awaitable]] = None,
    skip_consistency: bool = False,
) -> dict:
    if embed is None:
        from app.services.situations import embed_item as embed
    if check is None:
        from app.services.consistency import run_check as check
    label = "DRY RUN (nothing is written)" if dry_run else "LIVE"
    print(f"Three drawers release: {label}")
    counts: dict = {}
    counts.update(step_notices(db, dry_run))
    if dry_run:
        print(f"Step 1: {counts['notices']} file(s) would get the notice, "
              f"{counts['reviews_discarded']} pending review(s) would be discarded.")
    else:
        print(f"Step 1: {counts['notices']} file(s) get the notice, {counts['reviews_discarded']} pending review(s) discarded.")
    counts.update(step_score(db, dry_run))
    verb = "would get" if dry_run else "get"
    print(f"Step 2: {counts['scored']} of {counts['documents_seen']} indexed file(s) {verb} a new instruction check.")
    counts.update(await step_embed(db, dry_run, embed))
    if dry_run:
        print(f"Step 3: {counts['embedded']} Situation(s) would be embedded.")
    else:
        print(f"Step 3: {counts['embedded']} Situation(s) embedded, {counts['embed_failed']} failed.")
    counts.update(await step_consistency(db, dry_run, check, skip_consistency))
    if not skip_consistency and not dry_run:
        print(f"Step 4 done: {counts['tenants_checked']} checked, {counts['tenants_failed']} failed.")
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="One-off release step for the three drawers.")
    parser.add_argument("--dry-run", action="store_true", help="Print counts without writing anything.")
    parser.add_argument(
        "--skip-consistency", action="store_true",
        help="Skip step 4 (the paid AI check), for a resumed run that already did it.",
    )
    args = parser.parse_args()
    from app.db.supabase import get_supabase

    asyncio.run(run(get_supabase(), dry_run=args.dry_run, skip_consistency=args.skip_consistency))


if __name__ == "__main__":
    main()
