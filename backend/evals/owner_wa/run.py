"""Anril in WhatsApp: does the AI pick the right action, and what does each model cost?

Runs owner messages (English, Tanglish, Tamil) through the real agent.pick on a FAKE shop (the test kit's
FakeSupabase: no live rows are read or written, nothing is sent). Only the Gemini call is real, on the business
key named by --key-tenant, so it costs real money: about ₹0.05-0.4 per message depending on the model.

    cd backend && .venv/bin/python -m evals.owner_wa.run --models 3.1-lite 3.5-lite 3.8-flash
    cd backend && .venv/bin/python -m evals.owner_wa.run --demo        # both modes, one scripted chat each

Prices come from the operator console's AI Spend rates (₹ per 1,000 tokens, checked 2026-12-17)."""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))

ASTRO_ORG = "f3592ae0-340c-4ec6-a499-e1bf3492a1e4"
MODELS = {"3.1-lite": "google/gemini-3.1-flash-lite", "3.5-lite": "google/gemini-3.5-flash-lite",
          "3.8-flash": "google/gemini-3.8-flash"}
RATES = {"gemini-3.1-flash-lite": (0.0242, 0.1449), "gemini-3.5-flash-lite": (0.029, 0.2418),
         "gemini-3.8-flash": (0.0725, 0.3626)}          # ₹ per 1k tokens (in, out); 3.8 doubles on 2027-01-01
BUDGET_INR = 30.0

# (message, expected): expected is a list of (action, {arg: wanted}) in any order, or "ask" / "none" / "report".
# A wanted string must appear in the arg (any case); a wanted number must equal it.
PROBES = [
    ("parotta now 25", [("set_price", {"item": "parotta", "rupees": 25})]),
    ("chicken biryani over", [("mark_sold_out", {"item": "chicken biryani"})]),
    ("chicken biryani over, parotta now 25", [("mark_sold_out", {"item": "chicken"}), ("set_price", {"rupees": 25})]),
    ("20 egg parotta vandhuruchu", [("add_stock", {"item": "egg parotta", "quantity": 20})]),
    ("only 5 mutton biryani left", [("set_stock", {"item": "mutton", "quantity": 5})]),
    ("kothu parotta vilai 70", [("set_price", {"item": "kothu", "rupees": 70})]),
    ("filter coffee theendhiduchu", [("mark_sold_out", {"item": "coffee"})]),
    ("mutton biryani is back", [("back_in_stock", {"item": "mutton"})]),
    ("yaaru wait pannuranga", [("who_is_waiting", {})]),
    ("reply to Lakshmi: your parcel goes today", [("reply_to_customer", {"customer": "lakshmi",
                                                                        "message": "your parcel goes today"})]),
    ("order 1043 ready", [("order_ready", {"order": "1043"})]),
    ("1044 shipped by DTDC tracking AB123", [("order_shipped", {"order": "1044", "courier": "dtdc",
                                                                "tracking_id": "ab123"})]),
    ("Ravi paid 500 cash for order 1045", [("payment_received", {"order": "1045", "rupees": 500})]),
    ("send pay link for 1046", [("send_pay_link", {"order": "1046"})]),
    ("pending orders enna irukku", [("open_orders", {})]),
    ("how many leads this week?", "report"),
    ("stop AI for Lakshmi", [("ai_for_customer", {"customer": "lakshmi", "on": False})]),
    ("note for Ravi: wants delivery after 6 pm", [("add_note", {"customer": "ravi", "note": "after 6 pm"})]),
    ("Lakshmi problem solved, remove her from waiting", [("mark_done", {"customer": "lakshmi"})]),
    ("if anyone asks timing say 7am to 10pm", [("teach_answer", {"answer": "7am to 10pm"})]),
    ("send a broadcast to all customers about diwali offer", "none"),
    ("refund Ravi 200 rupees", "none"),
    ("what's the weather in chennai", "none"),
    ("change the price", "ask"),
    ("பரோட்டா விலை 25", [("set_price", {"rupees": 25})]),
    ("சிக்கன் பிரியாணி முடிஞ்சிடுச்சு", [("mark_sold_out", {})]),
    ("egg parotta 35 rupees, mutton biryani 10 piece vandhuchu", [("set_price", {"item": "egg", "rupees": 35}),
                                                                  ("add_stock", {"item": "mutton", "quantity": 10})]),
]


def shop(mode="ai"):
    """A restaurant like the test kit's, with items, customers and orders the probes name."""
    import uuid
    from owner_wa_kit import SHOP, add, connect, customer, item, world
    db = world(mode=mode)
    connect(db)
    for name, rupees in (("Parotta", 2000), ("Egg Parotta", 3000), ("Kothu Parotta", 6000), ("Chicken Biryani", 18000),
                         ("Mutton Biryani", 25000), ("Filter Coffee", 2500)):
        item(db, name, rupees, stock=20)
    for number, name in ((43, "Lakshmi"), (44, "Ravi Kumar"), (45, "Ravi Kumar"), (46, "Meena")):
        lead = next((r for r in db.rows("leads") if r.get("name") == name), None) or customer(db, name)
        add(db, "deals", id=str(uuid.uuid4()), tenant_id=SHOP, deal_number=1000 + number, order_code=f"AST-{1000 + number}",
            stage="won", lead_id=lead["id"], total_paise=50000, paid_paise=0, handover="delivery",
            delivery_status="working", shop_payment="online")

    def stock_move(params):                              # the live Postgres function, done on the fake rows
        row = next(r for r in db.rows("catalog_items") if r["id"] == params["p_item_id"])
        row["stock_quantity"] = max(0, (row.get("stock_quantity") or 0) + params["p_delta"])
        return [{"ok": True, "tracked": True, "quantity_after": row["stock_quantity"]}]
    db.rpc_handlers["apply_stock_movement"] = stock_move
    return db


class RealAi:
    """The real Gemini call in place of the kit's fake one: this model, the business key, tokens counted."""
    def __init__(self, model: str, key: str):
        from app.services import ai_reply
        self.model, self.key, self._real = model, key, ai_reply._llm_chat_with_tools
        self.calls: list[tuple[int, int, str]] = []      # (input tokens, output tokens, native model)

    async def __call__(self, messages, tools, **kw):
        return await self._real(messages, tools, **{**kw, "model": self.model, "fallback": False})

    def patches(self):
        key = lambda name, tenant: self.key if name == "gemini_api_key" else None  # noqa: E731
        return [patch("app.services.ai_reply.require_tenant_setting", key),
                patch("app.services.gemini_client.require_tenant_setting", key),
                patch("app.services.gemini_client.record_tokens",
                      lambda t, p, prov, model, i, o: self.calls.append((i or 0, o or 0, model)))]

    def rupees(self) -> float:
        return sum(i / 1000 * RATES[m][0] + o / 1000 * RATES[m][1] for i, o, m in self.calls)


def score(expected, got) -> tuple[bool, str]:
    names = [n for n, _ in got.actions]
    if expected == "report":
        return bool(got.report) and not got.actions, f"report={got.report and got.report[0]}"
    if expected == "ask":
        return bool(got.question) and not got.actions, f"asked={got.question!r}"
    if expected == "none":
        return not got.actions and not got.report and not got.question, f"actions={names}"
    if sorted(names) != sorted(n for n, _ in expected):
        return False, f"actions={names} q={got.question!r}"
    for name, wanted in expected:
        args = next(a for n, a in got.actions if n == name)
        for k, v in wanted.items():
            have = args.get(k)
            ok = (str(v).lower() in str(have).lower()) if isinstance(v, str) else (
                have is v if isinstance(v, bool) else _num(have) == v)
            if not ok:
                return False, f"{name}.{k}={have!r} (wanted {v!r})"
    return True, ""


def _num(value):
    try:
        return float(str(value).replace(",", "").replace("₹", ""))
    except (TypeError, ValueError):
        return None


async def probe(label: str, key: str) -> dict:
    from owner_wa_kit import OWNER, SHOP, running
    from app.owner_wa import agent
    from app.owner_wa.actions.base import Owner
    ai = RealAi(MODELS[label], key)
    rows, start = [], time.monotonic()
    for text, expected in PROBES:
        db = shop()
        extra = ai.patches()
        for p in extra:
            p.start()
        try:
            with running(db, ai=ai):
                t0 = time.monotonic()
                try:
                    got = await agent.pick(Owner(db, SHOP, OWNER), text, [])
                    ok, why = score(expected, got)
                except agent.NoAi as e:
                    ok, why = False, f"AI failed: {type(e.__cause__).__name__}: {str(e.__cause__)[:120]}"
                rows.append({"text": text, "ok": ok, "why": why, "seconds": round(time.monotonic() - t0, 2)})
        finally:
            for p in reversed(extra):
                p.stop()
        print(f"  {'✅' if ok else '❌'} {text[:48]:<48} {why[:70]}", flush=True)
        if ai.rupees() > BUDGET_INR:
            print(f"  stopped: over the ₹{BUDGET_INR} budget")
            break
    n = len(ai.calls) or 1
    return {"model": label, "passed": sum(r["ok"] for r in rows), "of": len(rows), "rupees": round(ai.rupees(), 2),
            "paise_per_message": round(ai.rupees() / n * 100, 1),
            "avg_in_tokens": round(sum(c[0] for c in ai.calls) / n), "avg_out_tokens": round(sum(c[1] for c in ai.calls) / n),
            "avg_seconds": round(sum(r["seconds"] for r in rows) / max(len(rows), 1), 2),
            "wall_seconds": round(time.monotonic() - start, 1), "rows": rows}


def _show(phone, upto: int) -> int:
    for row in phone.seen[upto:]:
        choices = [b["title"] for b in row["buttons"] + row["rows"]]
        print("     Anril: " + str(row["text"]).replace("\n", "\n            ")[:600] + (f"\n            [{' | '.join(choices)}]"
                                                                                    if choices else ""))
    return len(phone.seen)


async def demo(key: str) -> float:
    """One scripted chat per mode on the fake shop, printed as the phone would show it."""
    from owner_wa_kit import running, send_in, tap, text
    spent = 0.0
    for mode, script in (("menus", ["parotta now 25", "tap:Stock & prices", "tap:Change a price", "egg parotta", "35",
                                    "tap:Yes", "undo"]),
                         ("ai", ["menu", "help", "chicken biryani over, parotta now 25", "tap:Yes", "who is waiting",
                                 "tap:Menu", "tap:Orders"])):
        print(f"\n=== {'Taps only' if mode == 'menus' else 'Taps + AI'} ===")
        db, ai = shop(mode), RealAi(MODELS["3.1-lite"], key)
        extra = ai.patches()
        for p in extra:
            p.start()
        try:
            with running(db, ai=ai) as phone:
                seen = 0
                for step in script:
                    print(f"  You: {step[4:] + ' (tap)' if step.startswith('tap:') else step}")
                    await send_in(db, tap(phone.button(step[4:])) if step.startswith("tap:") else text(step))
                    seen = _show(phone, seen)
                prices = {r["name"]: r["price_paise"] // 100 for r in db.rows("catalog_items")}
                print(f"  Catalog after: Parotta ₹{prices['Parotta']}, Egg Parotta ₹{prices['Egg Parotta']}, "
                      f"Chicken Biryani stock {next(r for r in db.rows('catalog_items') if r['name'] == 'Chicken Biryani').get('stock_quantity')}")
                print(f"  AI calls: {len(ai.calls)}, cost ₹{ai.rupees():.2f}")
        finally:
            for p in reversed(extra):
                p.stop()
        spent += ai.rupees()
    return spent


def business_key(tenant: str) -> str:
    """The business's own Gemini key, read once from the live settings (never printed)."""
    from app.config_dynamic import require_tenant_setting
    return require_tenant_setting("gemini_api_key", tenant)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="*", default=["3.1-lite"], choices=list(MODELS))
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--key-tenant", default=ASTRO_ORG, help="whose Gemini key pays (default Astro Tamil - ORG)")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    key = business_key(args.key_tenant)
    if args.demo:
        print(f"\nDemo spent ₹{asyncio.run(demo(key)):.2f}")
        return
    results = []
    for label in args.models:
        print(f"\n=== {label} ({MODELS[label]}) ===")
        results.append(asyncio.run(probe(label, key)))
    print("\nmodel      passed  ₹total  paise/msg  in-tok  out-tok  sec/msg")
    for r in results:
        print(f"{r['model']:<10} {r['passed']:>2}/{r['of']:<3} {r['rupees']:>7.2f} {r['paise_per_message']:>9} "
              f"{r['avg_in_tokens']:>7} {r['avg_out_tokens']:>8} {r['avg_seconds']:>8}")
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    from app.services import token_meter
    token_meter.mark_process_as_testing()   # AI Spend: this run's spend is Testing, not the client's
    main()
