# Offers (group 2 of 6)

Status: draft for Prem's review, 20 Dec 2026. Follows Journeys group 1 (migrations 408–410, commit 8467c8f7).
Covers from "Partly and No items, 19 Dec": old price struck out (shop + chat), coupon codes and offer links,
"offer ending soon" reminder, festival offers / new arrivals to past buyers.

## A. Decisions (Prem, 20 Dec)

| Question | Answer |
|---|---|
| What is an offer | **Both**: a Sale (items + % off + start/end) and Coupon codes |
| Where a code is used | Sent in WhatsApp, typed in chat (AI applies it), typed in the shop checkout box, offer link that opens the shop with the code applied. Not staff on the bill. |
| Code rules | % or ₹ off + end date, and: once per customer, minimum order, total uses cap, only some items |
| Sale + coupon | Coupon on top of the sale price |
| AI bargaining | No extra AI discount on a sale item or a coupon order |
| Ending-soon reminder goes to | Cart has a sale item · Asked about a sale item · Got the code, didn't use it |
| Past buyers | Broadcast filter (no automatic new-arrival messages) |
| Sale price | One % for the picked items |
| Code sending | Picked in a broadcast: fills a template blank, Anril records who got it |
| Sale vs a batch's own % off | Flag it to the admin to fix; never stack. **Default until fixed (for review): the bigger % applies.** |

## B. What the code has today (checked 20 Dec)

- No sale, old price, coupon or offer-with-end-date anywhere. `ai_offers` (ai_teach.py:464) is text only.
- **Price mismatch already live**: the shop shows the plain catalogue price (`shop_catalog.py:49 _unit_price`),
  but a chat/staff bill takes a batch's % off (`deals.py:366-377` → `stock_batches.py:113 sale_price`).
- The AI's bargain is taken off the raw catalogue price (`deal_actions.py:710`), ignoring batch offers.
- Broadcast filters `buyer` and `bought: repeat|quiet` already exist (`routes/leads.py:104,109`).
- `deals.discount_paise` exists (migration 294); `orders.compute_bill` (orders.py:250) splits a bill discount
  across lines; `_deal_total` (deals.py:405) ignores discounts.
- Broadcast blanks: `template_params.body_parameters` (template_params.py:16) fills from a column mapping;
  recipients are recorded in `broadcast_recipients` (broadcast_executor.py:206).
- Shop link: `shop_links.shop_url(token)` = `/shop/{token}`; nothing reads a query string.

## C. Database: migration `411_offers.sql` (+ `undo/411_offers_undo.sql`)

- `sales`: id, tenant_id, name (1–60), pct int CHECK 1..90, item_ids uuid[] NOT NULL, starts_at, ends_at
  (CHECK ends_at > starts_at), enabled bool default true, created_by, created_at, updated_at.
  Index (tenant_id, ends_at).
- `coupons`: id, tenant_id, code text (stored upper-case, A–Z 0–9, 3–20), kind CHECK in ('pct','flat'),
  value int (pct 1..90, flat paise > 0), min_order_paise int default 0, max_uses int NULL (= no cap),
  once_per_customer bool default true, item_ids uuid[] NULL (= every item), starts_at, ends_at, enabled,
  created_by, created_at, updated_at. UNIQUE (tenant_id, code).
- `coupon_uses`: id, tenant_id, coupon_id, lead_id, deal_id UNIQUE, discount_paise, once_key uuid NULL
  (= lead_id when the coupon is once per customer), created_at. UNIQUE (coupon_id, once_key) — the database
  refuses a second use by the same customer even when two orders race.
- `coupon_sends`: tenant_id, coupon_id, lead_id, broadcast_id, sent_at. UNIQUE (coupon_id, lead_id, broadcast_id).
- `item_asks`: tenant_id, lead_id, item_id, asked_at; PK (tenant_id, lead_id, item_id) — the last time a
  customer asked about an item (journey_starts writes it even when no item journey is on).
- `deals.coupon_id uuid NULL REFERENCES coupons`.
- journeys trigger CHECK adds `sale_ending_cart`, `sale_ending_asked`, `coupon_unused`.
- RLS on every new table: tenant isolation, same pattern as `journeys` (408). Service role only writes.

## D. Backend

### D1. One price for an item — new `services/pricing.py`
- `live_sales(db, tenant_id, now=None) -> dict[str, dict]` — {item_id: sale} for enabled sales live now.
- `item_price(db, tenant_id, item: dict, variant: dict | None = None, *, batch_pct: int = 0, sales=None,
  now=None) -> Price` where `Price = NamedTuple(base_paise, now_paise, sale: dict | None, clash: bool)`.
  Sale % and batch % → the bigger applies, `clash=True` when both are set.
- Callers (all switch to it, ending today's mismatch):
  - `shop_catalog._unit_price` → shop list, product page, cart, shop order lines;
  - `deals._resolve_lines` catalogue-priced lines (replaces the inline batch branch at :366-377);
  - `ai_reply` item block (:1620-1660): "₹1,000 → ₹800 (20% off till Sun 2 Nov)";
  - `deal_actions._send_quote` (:706-710): base = `now_paise`; a discount_pct > 0 on a sale item is refused:
    "send_quote refused: {item} is on sale at ₹800. Quote the sale price, no extra discount."

### D2. Sales — `services/sales.py`, routes in `routes/catalog.py`
- `save_sale(db, tenant_id, data, user_id) -> {"sale": row, "clashes": [{item_id, name, batch_pct}]}`.
  Refuses an item already in another sale that overlaps in time:
  "Silk saree is already in Diwali sale till Sun 2 Nov". Returns batch clashes (saved anyway, flagged).
- `GET/POST /api/v1/catalog/sales`, `PATCH/DELETE /api/v1/catalog/sales/{id}`; list carries live clashes.

### D3. Coupons — `services/coupons.py`, routes `routes/coupons.py` (`/api/v1/coupons`)
- `normalize(code) -> str` (trim, upper).
- `check(db, tenant_id, code, lead_id, lines, now=None) -> CouponCheck(ok, discount_paise, message, coupon)`.
  `lines` = [{item_id, qty, unit_price_paise}] already at sale price. Eligible = lines in item_ids (or all).
  Minimum order is on the whole order after sale prices. pct → round(eligible × pct / 100); flat → min(value,
  eligible). Messages (customer-facing): "Add ₹199 more to use DIWALI10", "DIWALI10 has ended",
  "DIWALI10 has run out", "You've already used DIWALI10", "DIWALI10 doesn't apply to these items",
  "We couldn't find that code".
- `redeem(db, tenant_id, coupon, lead_id, deal_id, discount_paise) -> bool` — inserts `coupon_uses`; a unique
  clash = already used (False). Total-uses cap counted from `coupon_uses` before insert.
- `release(db, tenant_id, deal_id)` — deletes the use; called from `deals.mark_lost` so a cancelled order
  frees the code.
- Uses are counted when the order is placed (not when paid); an unpaid order that is cancelled frees it.

### D4. Discounts on a deal total
- `deals._deal_total(tenant_id, lines, db, discount_paise=0)`: the discount is split across lines exactly like
  `orders.compute_bill` (proportional, last line takes the remainder) and GST (prices excluding GST) is on the
  discounted amount. `create_deal(..., discount_paise=0, coupon_id=None)` stores both.

### D5. Where a code is applied
- **Shop**: `shop_public.quote_cart` and `OrderBody` gain `code: str | None` (max 20). `shop_cart.view` returns
  `coupon: {code, discount_paise, message}`. `shop_orders._create` passes the discount to `compute_bill`
  (today hard-coded 0 at shop_orders.py:85) and redeems with the new deal id; same `client_ref` twice → one use.
- **Offer link**: `shop_links.shop_url(token, code=None)` appends `?code=DIWALI10`; the shop page stores it
  for the cart.
- **Chat**: new AI tool `apply_coupon(code)` in `deal_actions.py`; the next `send_quote` carries the coupon
  (discount + coupon_id on the deal); no bargain discount on that quote.

### D6. Broadcasts
- `LeadFilters` gains `bought_item_ids: list[str] | None` and `bought_within_days: int | None` (1..730), applied
  with the existing buyer facts (won deals).
- Bulk send body (`routes/upload.py:743`) gains `coupon_id`. Mapping values `{coupon_code}` and `{offer_link}`
  are filled per recipient in `broadcast_executor.execute_broadcast` (:278) — the offer link is that
  customer's own shop link with the code. A `coupon_sends` row is written only for a successful send.

### D7. Reminders — journey starts (scan in the existing 10-minute `journey-starts` job)
- `trigger_filter.hours_before` (1..168, default 24) on the three new starts.
- `sale_ending_cart`: cart holds a sale item, sale ends within hours_before, no order since. ref_key `sale:<id>`.
- `sale_ending_asked`: `item_asks` for a sale item in the last 30 days, no order since. ref_key `sale:<id>`.
- `coupon_unused`: in `coupon_sends`, no `coupon_uses`, code ends within hours_before. ref_key `coupon:<id>`.
- Details: `item`, `sale_price`, `ends` (sale starts); `code`, `offer_link`, `ends` (coupon). Deleted customers
  skipped; paged like the cart scan.

## E. Frontend
- `dashboard/catalog/OffersTab.tsx` (new tab "Offers"): Sales list + form (name, %, items, start, end);
  Coupons list + form (code, % or ₹, min order, uses cap, once per customer, items, start, end); uses count;
  a red "Clash" badge with "These items also have their own batch % off: …".
- Shop: `_parts/ProductCard.tsx:73`, `p/[itemId]/page.tsx:74-95`, `cart/page.tsx:286` show
  ~~₹1,000~~ ₹800 and "Ends Sun 2 Nov"; cart gets a code box; `[token]/page.tsx` keeps `?code=`.
- Broadcast composer (`dashboard/outbound-leads/page.tsx`): "Bought these items" + "in the last N days"
  filters; "Add a coupon" picker; blanks offer "Coupon code" and "Offer link".
- Journeys: three starts in `journeysLogic.ts` (group "Offers"), the hours-before field, DETAIL_FIELDS;
  remove "Offer ending" from COMING_LATER.

## F. Tests (written first, each seen failing)
- `test_pricing.py`: ₹1,000 + live 20% sale → now 800, base 1000; ended or not-started sale → 1000;
  batch 30% + sale 20% → 700, clash True; variant price used as base.
- `test_sales.py`: overlapping sale for the same item refused with the message; batch clash returned; other
  tenant's items refused.
- `test_coupons.py`: 10% on ₹2,000 → ₹200; flat ₹150 on ₹100 eligible → ₹100; min ₹999 with ₹800 →
  "Add ₹199 more…"; second use by the same customer → refused, and the unique index refuses a racing insert;
  cap 1 used → "run out"; items-only: saree ₹1,000 + kurti ₹500 at 10% (sarees only) → ₹100; expired; " diwali10 "
  works; another business's code → "couldn't find"; cancelled order releases the use.
- `test_deal_total_discount.py`: lines ₹1,000 @5% + ₹500 @12%, discount ₹150, prices excl. GST → 1449.
- Stack: sale 20% on ₹1,000 = 800, coupon 10% → ₹80 off → 720.
- `test_shop_coupon.py`: cart quote with a code; place order passes the discount to the bill; same client_ref
  twice → one use; shop page price = chat price for a batch-discounted item (the mismatch fix).
- `test_deal_actions`: discount_pct on a sale item refused; apply_coupon then send_quote stores coupon_id and
  discount; no bargain on a coupon quote.
- `test_broadcast_coupon.py`: `{coupon_code}` / `{offer_link}` filled per recipient; `coupon_sends` only for
  sent rows; bought-items and within-days filters.
- `test_journey_starts.py`: each new start (inside / outside hours_before, ordered since, deleted, once per
  sale or coupon).
- Frontend vitest: struck price render, code box, offers forms, new triggers.

## G. Order of work (each step its own commit, tests first)
1. Migration 411 (Claude, applied live only on Prem's yes).
2. D1 one price + D2 sales + shop/chat display (fixes the existing mismatch).
3. D3–D5 coupons (Claude: money logic, not delegated).
4. D6 broadcasts.
5. D7 reminders + journeys UI.
6. E remaining UI, `/code-review`, `/security-review` (public shop code box, payments), `/simplify`,
   full tests, UI QA locally.

## H. Cost and risk
- No paid API calls. Nothing is sent to customers by this build until an owner creates a broadcast or switches
  on a journey.
- Risk: every price path changes (shop, chat, bills). Mitigation: one function, the mismatch test, and the full
  suite.
- Risk: the shop code box is public. A code needs a valid shop link (per customer) to be checked; wrong codes
  get one message, no hint of which codes exist.
- Open for Prem: the bigger-% default while a sale/batch clash is unfixed (A).

## I. What was built differently (20 Dec)

- **Chat code:** the AI passes it as a `coupon_code` field on `send_quote`. A chat quote counts the use when the quote is made. Asking again for the same quote resends it without checking the code again.
- **Counting uses:** `redeem_coupon` (an SQL function that locks the code) counts one use when the order or quote is made. A cancelled order (`deals.mark_lost`) or a failed pay link gives the use back.
- **Past buyers:** `deals.item_ids` (filled by a trigger) holds what each order bought. The "Bought any of" / "Bought in the last N days" filter lives in Customers → rule groups, not in the composer. A broadcast reaches past buyers through a rule group.
- **Scheduled broadcasts:** 411 also adds `scheduled_broadcasts.coupon_id`, so a scheduled send keeps its code.
- **Offer link blank:** a number with no customer record gets no message and is recorded as failed. Without this, the blank would read "Customer".
- **Item asks:** staff adding an item to "Interested in" also counts as asking about it, for the "asked about a sale item" reminder.
- **Deploy order:** apply migration 411 live **before** any push. Every catalogue-priced bill, shop order and chat quote reads `sales`, and has no fallback on purpose: if sales can't be read, the bill must not quietly charge full price during a sale.
- Found in the UI check (20 Dec): an offer journey whose steps come due at or after the end is refused (it would
  never send), and picking an offer start turns an untouched "wait 1 day" first step into 0 minutes. A broadcast
  coupon that no blank uses is refused (it would be recorded as sent without being in the message).
- Hostile review (21 Dec): people can join an offer journey with less than its hours left, and holds (message
  hours, daily limit) can push a step past the end. Such a run now stops as soon as its next step can't go out
  before the end ("too_late", "Joined too late: the sale or code ends before this step") instead of waiting for
  the end. The 0-minute first step applies only to a blank step, and switching back to a non-offer start undoes it.
