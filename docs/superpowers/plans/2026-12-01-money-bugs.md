# Money bugs from the boutique QA run — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A New bill with "Link" either makes a real pay link or leaves nothing behind, says plainly why it failed, and the AI never promises a discount an item doesn't allow.

**Architecture:** Two independent backend fixes. (1) `orders.create_bill` deletes the order it just wrote when the Razorpay link fails, writes its activity-log rows only after the link is made, never replays a link-less "link" bill as saved, and maps Razorpay's failure to a plain message. (2) `ai_reply.catalog_prompt` tells the AI each item's real discount limit, and `ai_teach` says offers never go past it — the same limit `deal_actions._quote_lines` already enforces on the pay link.

**Tech Stack:** FastAPI + Supabase (Python), pytest on `tests/fake_supabase.py`.

**Spec:** the QA report pasted 2026-12-01 (bugs 1–3) and the evidence below.

### Evidence (root causes, already confirmed)

- **Bug 1.** Render log, 2026-11-27 10:47:51 UTC, tenant "Astrotamil Pooja", order 5f472a66: `payment link failed: Razorpay payment link creation failed: 401 … "Authentication failed"` → `POST /orders/bills 400`. 10:48:08 the second press → `200 OK`. `create_bill` (`app/services/orders.py:1305-1335`) inserts the order (stage `quoted`, `client_ref` set) and its items **before** making the link; on failure it raises but leaves the order. The retry carries the same `client_ref`, so `_bill_by_ref` (`orders.py:1279, 1533`) returns that half-made quote as a saved bill. That shop's live Razorpay keys are rejected by Razorpay (it has never made a link: 0 of 10 orders) — a settings problem, not code.
- **Bug 2.** Not separate. "Still to collect" (`orders._cards`, `orders.py:518-527`) counts only `waiting`/`advance` orders. The ₹1,299 order stayed a `quote` because of bug 1. Fixing bug 1 fixes it. The "Bill saved · waiting for payment" line (`new-bill/page.tsx:340`) shows "waiting" for any unpaid state, which only mattered because of bug 1's replay.
- **Bug 3.** Offer "10% off on all cotton kurtis" (Teach & offers, `ai_teach._taught_text`) vs the kurti at `ai_max_discount_pct = 0`. `catalog_prompt` (`ai_reply.py:1557`) writes a discount line only when the limit is above 0, so the AI never hears "no discount". `deal_actions._quote_lines` (`deal_actions.py:704-709`) already refuses any discount on that item, so the AI was promising a price the pay link would never give.
- Live data has no other half-made link bills (walk-in, quoted, no link): nothing to clean up.

## Global Constraints

- Customer- and staff-facing text says "Anril", never "Aira"; plain words, no jargon.
- Run tests as `cd backend && PYTHONUTF8=1 python -m pytest …` — never bare `pytest`.
- No `git commit` without the user's OK; leave changes uncommitted. Never push.
- Payments code → `/security-review` on the diff + `.agents/context/security-checklist.md`.
- Only rollback the pay-link step: nothing is paid and no stock moves before it. Never delete an order after `take_payment` ran.

## Review Focus

1. Link fails, staff switch to Cash and press again → a normal paid cash bill, not the old link attempt (same `client_ref` must not find anything).
2. A second press arrives while the first is still making the link → never "Bill saved" without a link.
3. Razorpay not set up vs. keys turned down vs. Razorpay down → three different plain messages.
4. Item allows 5% and the shop offer says 10% → the AI line says 5% is the most, offers included.
5. Item whose price the team shares themselves → prompt unchanged (no price, no discount words).

---

### Task 1: A failed pay link leaves nothing behind and says why

**Files:**
- Modify: `backend/app/services/payment_razorpay.py` (`_get_key_id`, `_get_key_secret`, `create_payment_link`)
- Modify: `backend/app/services/orders.py` (`create_bill` 1278-1340)
- Test: `backend/tests/test_orders.py` (New bill section, after `test_walk_in_with_no_number_still_counts_and_sends_nothing`)

**Interfaces:**
- Produces: `payment_razorpay.RazorpayNotSetUp(RuntimeError)` — raised by `_get_key_id` / `_get_key_secret` when the setting is empty. `payment_razorpay.RazorpayKeysRejected(RuntimeError)` — raised by `create_payment_link` on HTTP 401. Both subclass `RuntimeError`, so every existing `except RuntimeError/Exception` keeps working.
- Produces: `orders.LINK_NOT_SET_UP`, `orders.LINK_KEYS_REJECTED`, `orders.LINK_FAILED`, `orders.LINK_IN_PROGRESS` (str constants, exact copy below).

Exact copy:
- `LINK_NOT_SET_UP = "Payment links need Razorpay. Connect it in Settings › Payments, or pick Cash / UPI / Card."`
- `LINK_KEYS_REJECTED = "Razorpay turned down this shop's keys, so no link was made. Check them in Settings › Payments, or pick Cash / UPI / Card."`
- `LINK_FAILED = "Couldn't make a payment link. Check Razorpay in Settings › Payments, or pick Cash / UPI / Card."`
- `LINK_IN_PROGRESS = "The payment link is still being made. Wait a few seconds, then press again."`

- [ ] **Step 1: Write the failing tests** (patch `deals_service.send_payment_link` with an `AsyncMock`)

```python
def test_a_failed_pay_link_leaves_no_order_and_a_retry_starts_fresh(db):
    from app.services.payment_razorpay import RazorpayKeysRejected
    failing = AsyncMock(side_effect=RazorpayKeysRejected("401"))
    with patch.object(deals_service, "send_payment_link", failing):
        with pytest.raises(orders.OrderError) as e:
            _bill(db, phone="9840012345", method="link", client_ref="ref-link-1")
    assert str(e.value) == orders.LINK_KEYS_REJECTED
    assert db.rows("deals") == [] and db.rows("deal_items") == []
    out, _ = _bill(db, phone="9840012345", method="cash", client_ref="ref-link-1")  # staff switch to Cash
    assert out["order"]["payment"] == "paid" and not out.get("repeated")

def test_link_problems_say_what_is_wrong(db):
    from app.services.payment_razorpay import RazorpayNotSetUp
    for err, text in ((RazorpayNotSetUp("no key"), orders.LINK_NOT_SET_UP), (RuntimeError("500"), orders.LINK_FAILED)):
        with patch.object(deals_service, "send_payment_link", AsyncMock(side_effect=err)):
            with pytest.raises(orders.OrderError) as e:
                _bill(db, phone="9840012345", method="link")
        assert str(e.value) == text

def test_a_made_pay_link_is_waiting_and_counts_as_still_to_collect(db):
    async def made(tenant_id, deal_id, **kw):
        db.table("deals").update({"stage": "awaiting_payment", "payment_link": "https://rzp.io/l/x"}).eq("id", deal_id).execute()
        return {"payment_link": "https://rzp.io/l/x"}
    with patch.object(deals_service, "send_payment_link", AsyncMock(side_effect=made)):
        out, _ = _bill(db, phone="9840012345", method="link")
    assert out["order"]["payment"] == "waiting" and out["payment_link"] == "https://rzp.io/l/x"
    cards = orders._cards(db, T, db.rows("deals"), None, None, orders._now())
    assert cards["to_collect"]["orders"] == 1 and cards["to_collect"]["paise"] == out["order"]["total_paise"]

def test_a_link_bill_without_its_link_is_never_replayed_as_saved(db):
    # the first press is still making the link (or died before the fix): same send-once key
    _deal(db, id="d9", stage="quoted", source="walk_in", client_ref="ref-link-2", payment_link=None)
    with pytest.raises(orders.OrderError) as e:
        _bill(db, phone="9840012345", method="link", client_ref="ref-link-2")
    assert str(e.value) == orders.LINK_IN_PROGRESS
```

(`_deal` is the existing helper in `test_orders.py`; pass the extra columns it needs. If `_cards`' signature differs, call it as `orders.py:501` defines it.)

- [ ] **Step 2: Run them, expect FAIL**

Run: `cd backend && PYTHONUTF8=1 python -m pytest tests/test_orders.py -k "pay_link or link_problems or link_bill" -v`
Expected: FAIL (`ImportError: RazorpayKeysRejected`, then order rows left behind).

- [ ] **Step 3: Implement**
  - `payment_razorpay.py`: add the two exception classes; `_get_key_id` / `_get_key_secret` raise `RazorpayNotSetUp` (same text as today); `create_payment_link` raises `RazorpayKeysRejected` when `resp.status_code == 401`, `RuntimeError` otherwise (unchanged).
  - `orders.create_bill`:
    - At the `client_ref` replay (line 1279): when `method == "link"` and the found order has no `payment_link` and `order["payment"] == "quote"` → `raise OrderError(LINK_IN_PROGRESS)`.
    - Move `log_advance_change` and `log_discount` to after the payment/link block, so a rolled-back bill writes no activity-log rows.
    - In the link `except`: log as today, delete `deal_items` then the `deals` row for `deal["id"]` (both `.eq("tenant_id", tenant_id)`; deleting `deals` also cascades in Postgres), then raise `OrderError` with `LINK_NOT_SET_UP` / `LINK_KEYS_REJECTED` / `LINK_FAILED` by exception type. A failure of the delete itself is logged and the same `OrderError` still raised.

- [ ] **Step 4: Run, expect PASS** — same command, then the whole orders + bill files:
  `PYTHONUTF8=1 python -m pytest tests/test_orders.py tests/test_new_bill_previous_balance.py tests/test_order_day_closing.py -q` → all pass.

- [ ] **Step 5: Leave uncommitted** (user commits).

### Task 2: The AI hears each item's real discount limit

**Files:**
- Modify: `backend/app/services/ai_reply.py:1557-1559` (`catalog_prompt` item line)
- Modify: `backend/app/services/ai_teach.py:168` (OFFERS ON NOW heading)
- Test: `backend/tests/test_item_ai_and_advance.py` (`TestWhatTheAiMaySay`), `backend/tests/test_ai_teach.py`

**Interfaces:** none shared with Task 1.

Exact copy:
- Limit 0 (price shared): `" — NO DISCOUNT: quote only this price; never offer, promise or agree to anything lower, even if an offer under OFFERS ON NOW seems to cover it"`
- Limit > 0: existing text unchanged, then append `f" — {pct}% is the most in total, even if an offer under OFFERS ON NOW says more"`.
- OFFERS heading: `"OFFERS ON NOW (mention only these; never invent offers or dates; an offer never takes an item below what its catalogue line allows, so an item marked NO DISCOUNT gets no offer discount):"`

- [ ] **Step 1: Write the failing tests**

```python
    def test_no_discount_is_told_and_beats_shop_offers(self):
        text = self._prompt()  # ai_max_discount_pct defaults to 0
        assert "NO DISCOUNT" in text and "even if an offer under OFFERS ON NOW" in text

    def test_a_discount_limit_caps_shop_offers_too(self):
        text = self._prompt(ai_max_discount_pct=5)
        assert "up to 5% off" in text and "5% is the most in total" in text and "NO DISCOUNT" not in text

    def test_price_not_shared_says_nothing_about_discounts(self):
        assert "DISCOUNT" not in self._prompt(ai_share_price=False)
```

and in `test_ai_teach.py`, next to the existing OFFERS ON NOW test: assert the heading contains `"NO DISCOUNT gets no offer discount"`.

- [ ] **Step 2: Run, expect FAIL**
  `PYTHONUTF8=1 python -m pytest tests/test_item_ai_and_advance.py tests/test_ai_teach.py -v`

- [ ] **Step 3: Implement** the two copy changes above (no other logic).

- [ ] **Step 4: Run, expect PASS**, plus any prompt snapshot tests: `PYTHONUTF8=1 python -m pytest tests -q -k "prompt or catalog or teach"`.

- [ ] **Step 5: Leave uncommitted.**

### Finish

- [ ] `/code-review` on the diff, `/simplify`, `/security-review` (payments) + security checklist.
- [ ] Full backend suite: `cd backend && PYTHONUTF8=1 python -m pytest -q`.
- [ ] Reproduce bug 1 locally (`bash scripts/dev-backend.sh`, frontend on :3000 with `NEXT_PUBLIC_API_URL=http://localhost:8000`) on the UI test tenant, which has no Razorpay: New bill → Link → see the red message, Orders has no new order, switch to Cash → saved and paid. Screenshot.
- [ ] `git fetch`; check `HEAD..origin/main` for teammate changes to these files.
