# WhatsApp Shop, Step 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A customer of a clothing shop goes from "Hi" in WhatsApp to a paid or confirmed-COD order on a shop page that opens inside WhatsApp, and the order lands in Anril's Orders with its GST invoice.

**Architecture:** New public pages under `frontend/app/shop/[token]/…` backed by a new public FastAPI router `/api/v1/public/shop/{token}/…`; the token alone identifies shop and customer. Orders go through the existing `orders.create_bill` → `deals.send_payment_link` → Razorpay link → `payment_link.paid` webhook path; COD reuses `create_bill` with no advance plus a confirm-in-chat step. Owner settings live in one `online_shop` app setting edited on a new Catalogue › Online shop tab.

**Tech Stack:** FastAPI, supabase-py, procrastinate periodic tasks (`app/queue/tasks.py`), WhatsApp Cloud API helpers in `app/services/meta_cloud.py`, Razorpay payment links; Next.js 14 app router, Tailwind, SWR, vitest.

**Spec:** `docs/superpowers/specs/2026-12-02-whatsapp-shop-step1-design.md`

## Global Constraints

- Customer-facing copy names the shop; never "Aira". Shop page copy is simple English.
- Public routes take tenant and customer from the token only; never from a body or query field.
- The only thing that marks an order paid is the `payment_link.paid` webhook. No new money path.
- A saved address's street never leaves the server; the browser sees name, city, pincode.
- Token: `secrets.token_urlsafe(24)`, valid 30 days, each re-issue pushes expiry 30 days out.
- Quantity per cart line: 1 to `min(10, stock left)`; untracked stock (null) means up to 10.
- Price of a line: the size/colour's `price_paise` if set, else the item's `price_paise`.
- Category: `catalog_items.attributes.category` (string). No new product column.
- Delivery and COD charges are their own bill lines, `gst_rate` = the rate of the highest-value goods line.
- Unpaid online shop order: cancelled when its link expires (`_LINK_EXPIRE_SECONDS`, 24 h). Staff orders unchanged.
- COD: confirm by 2 hours after placing; confirm/cancel buttons go to the lead's WhatsApp number only.
- Settings apply only on Save. New UI works at 390 px wide.
- Payments, webhooks, migrations and RLS are done by the planner, never a worker (CLAUDE.md).
- Backend tests: `cd backend && PYTHONUTF8=1 python -m pytest tests/<file> -q`. Frontend: `cd frontend && npm run typecheck && npm run lint && npm test`.
- No `git commit` without the owner's explicit OK (owner's standing rule); each task ends at "checks pass, left uncommitted".

## Review Focus

1. **Pay pressed twice / page reloaded during pay** → exactly one order. Test in Task 6: `test_place_online_twice_same_ref_makes_one_order`.
2. **Two customers buy the last piece** → shop re-checks stock at Place order; COD confirmed-but-unpaid orders count as held. Tests in Task 6 (`test_place_rejects_short_stock`) and Task 7 (`test_confirmed_cod_holds_stock_in_shop`).
3. **Forwarded link** → the friend sees no street address and can't reach another customer's cart. Task 4: `test_saved_address_has_no_street`; Task 3: `test_token_scopes_to_its_lead`.
4. **Customer opens an old link after 30 days or after the shop is switched off** → a clear "link expired / shop closed" page, never a crash. Task 3: `test_expired_token_is_none`, Task 4: `test_shop_off_returns_410`.
5. **COD message outside the 24-hour window with no approved template** → the order stays, staff get a bell alert to call; nothing is sent that Meta would reject. Task 7: `test_cod_outside_window_without_template_alerts_staff`.

---

### Task 1: Migration 364 — shop tables and order columns

Planner-owned (migration + RLS).

**Files:**
- Create: `backend/supabase/migrations/364_whatsapp_shop.sql`
- Modify: `.agents/decisions/log.md` (migration index row `| **364** | whatsapp shop |`)

**Interfaces:**
- Produces tables `shop_links(id uuid pk, tenant_id uuid, lead_id uuid, token text unique, created_at, expires_at timestamptz, last_opened_at)`, `shop_carts(tenant_id, lead_id, lines jsonb default '[]', updated_at; unique(tenant_id, lead_id))`, `customer_addresses(id, tenant_id, lead_id, name, phone, line1, line2, city, state, pincode, created_at, last_used_at)`.
- Produces `deals` columns: `ship_to jsonb`, `shop_payment text check (shop_payment in ('online','cod'))`, `cod_confirm_by timestamptz`, `cod_confirmed_at timestamptz`.
- All three tables: RLS enabled, no policies (service role only), FKs to `tenants` and `leads` with `on delete cascade`, index on `shop_links(lead_id)`.

- [ ] **Step 1:** Write the SQL (idempotent: `create table if not exists`, `add column if not exists`).
- [ ] **Step 2:** Apply with Supabase MCP `apply_migration` (name `364_whatsapp_shop`); confirm with `list_tables` that the 3 tables exist with `rls_enabled: true`.
- [ ] **Step 3:** Add the migration index row to the log. Leave uncommitted.

---

### Task 2: Shop settings and charge maths

**Files:**
- Create: `backend/app/services/shop_settings.py`, `backend/app/services/shop_pricing.py`
- Test: `backend/tests/test_shop_pricing.py`, `backend/tests/test_shop_settings.py`

**Interfaces:**
- Produces `shop_settings.SETTINGS_KEY = "online_shop"`, `DEFAULTS: dict` with keys `enabled=False, banner_url=None, categories=[], return_policy="", delivery_charge_paise=0, free_above_paise=None, arrives_min_days=3, arrives_max_days=5, cod_enabled=False, cod_charge_paise=0, cod_max_paise=None`.
- Produces `get_shop_settings(tenant_id: str) -> dict` (DEFAULTS merged with saved JSON; bad JSON → DEFAULTS) and `save_shop_settings(db, tenant_id: str, data: dict) -> dict` (validates, upserts `app_settings` like `orders.save_order_settings`, calls `invalidate_cache`). Raises `ShopError(ValueError)` with a plain sentence.
- Produces `shop_pricing.quote(goods: list[dict], settings: dict, payment: str) -> dict` where each goods line has `unit_price_paise`, `qty`, `gst_rate`; returns `{"items_paise", "delivery_paise", "cod_paise", "total_paise", "cod_allowed": bool, "charge_gst_rate": float}`. Raises `ShopError` for `payment == "cod"` when not allowed.
- Produces `shop_pricing.delivery_line(settings: dict) -> str`, e.g. `"Free delivery above ₹999 · arrives in 3–5 days"` or `"Delivery ₹60 · arrives in 3–5 days"`.

- [ ] **Step 1: Failing tests** in `test_shop_pricing.py`:
  `test_flat_delivery_charge` (charge 6000, items 50000, free_above 99900 → delivery 6000, total 56000);
  `test_free_at_threshold` (items exactly 99900 → delivery 0);
  `test_cod_adds_charge` (cod on, charge 4000 → cod_paise 4000, total includes it);
  `test_cod_hidden_over_max` (cod_max 300000, total 310000 → cod_allowed False; `quote(..., "cod")` raises ShopError);
  `test_cod_off_not_allowed`;
  `test_charge_gst_rate_follows_biggest_line` (lines ₹1,099@5% ×1 and ₹2,500@12% ×1 → 12.0).
  In `test_shop_settings.py`: `test_defaults_when_unset`, `test_save_rejects_negative_charge`, `test_save_rejects_min_days_over_max`, `test_save_rejects_non_https_banner`, `test_save_trims_return_policy_to_300`.
- [ ] **Step 2:** Run both files; expect import failures.
- [ ] **Step 3:** Implement. Validation: charges ≥ 0 and ≤ ₹10,000 (1,000,000 paise); days 1–30 with min ≤ max; categories ≤ 12 strings ≤ 30 chars each; banner `https://` or None.
- [ ] **Step 4:** Run; expect PASS. Leave uncommitted.

---

### Task 3: Personal shop link

**Files:**
- Create: `backend/app/services/shop_links.py`
- Test: `backend/tests/test_shop_links.py`

**Interfaces:**
- Produces `issue_token(db, tenant_id: str, lead_id: str) -> str` (reuses the lead's unexpired token and pushes `expires_at` to now + 30 days; else inserts a new one).
- Produces `shop_url(token: str) -> str` = `f"{FRONTEND_URL}/shop/{token}"` (same base rule as `meta_catalog.item_link`), `product_url(token: str, item_id: str) -> str` = `…/shop/{token}/p/{item_id}`.
- Produces `resolve(db, token: str) -> dict | None` returning `{"tenant_id", "lead_id", "name", "phone"}` from `shop_links` joined to `leads` (deleted lead → None); updates `last_opened_at`.

- [ ] **Step 1: Failing tests** (FakeSupabase): `test_issue_reuses_live_token`, `test_issue_extends_expiry`, `test_issue_new_after_expiry`, `test_expired_token_is_none`, `test_unknown_token_is_none`, `test_token_scopes_to_its_lead` (two leads in two tenants; each token resolves only to its own tenant and lead).
- [ ] **Step 2:** Run; expect FAIL. **Step 3:** Implement. **Step 4:** Run; expect PASS. Leave uncommitted.

---

### Task 4: Public shop API — read side (shop, products, product, waitlist, cart, addresses, pincode)

**Files:**
- Create: `backend/app/services/shop_catalog.py`, `backend/app/services/shop_cart.py`, `backend/app/services/shop_pincode.py`, `backend/app/routes/shop_public.py`
- Modify: `backend/app/main.py` (mount `shop_public.public_router` at `/api/v1/public/shop`, beside the items-public mount ~line 543)
- Test: `backend/tests/test_shop_public.py`, `backend/tests/test_shop_cart.py`

**Interfaces:**
- Consumes: `shop_links.resolve`, `shop_settings.get_shop_settings`, `shop_pricing.quote`, `shop_pricing.delivery_line`, `orders.add_waitlist`.
- Produces `shop_catalog.list_products(db, tenant_id: str, *, q: str = "", category: str | None = None, offset: int = 0, limit: int = 20) -> dict` → `{"items": [{"id","name","photo_url","price_paise","left": int|None,"sold_out": bool}], "next_offset": int|None}`. Only `status='ready'` and `item_type='product'`; card price = lowest of item/variant prices; `left` only when stock is tracked and ≤ `low_stock_at`; sold-out items after in-stock ones.
- Produces `shop_catalog.product_detail(db, tenant_id: str, item_id: str) -> dict | None` → name, description, photos (≤ 10 public URLs), `options: [{"variant_id","size","colour","price_paise","available": int|None}]`, `price_paise`, `gst_rate`.
- Produces `shop_catalog.available(db, tenant_id: str, item_id: str, variant_id: str | None) -> int | None` = stock minus quantities on this tenant's deals where `shop_payment='cod' and cod_confirmed_at is not null and stage='awaiting_payment'` (None = untracked). Task 6 and 7 use it.
- Produces `shop_cart.get_lines(db, tenant_id, lead_id) -> list[dict]`, `set_line(db, tenant_id, lead_id, item_id: str, variant_id: str | None, qty: int) -> list[dict]` (0 removes; caps per Global Constraints; raises `ShopError` for an item that isn't Ready), `view(db, tenant_id, lead_id, settings, payment="online") -> dict` (lines with name, photo, label, unit price, qty, `short: bool`, plus `quote()` fields).
- Produces `shop_cart.saved_addresses(db, tenant_id, lead_id) -> list[dict]` → `[{"id","name","city","pincode"}]` (newest used first, ≤ 3).
- Produces `shop_pincode.lookup(pin: str) -> dict | None` → `{"city","state"}`; 6 digits only; calls `https://api.postalpincode.in/pincode/{pin}` with a 2 s timeout via httpx; caches results in-process (`functools.lru_cache` on a sync wrapper or a dict); any failure → None.
- Routes (all `GET` unless noted, all resolve the token first: unknown/expired → 404 `{"detail":"This link has expired"}`; shop switched off → 410 `{"detail":"The shop is closed right now"}`):
  `/{token}` → shop header (shop name, `banner_url` or null, categories, return_policy, delivery_line, trust: address city, customer first name, `whatsapp` = the shop's number via `inbound_leads._primary_whatsapp_number` as `catalog.public_item` does);
  `/{token}/products?q=&category=&offset=`; `/{token}/products/{item_id}` (404 if not this tenant's Ready product);
  `POST /{token}/waitlist` `{item_id, variant_id}` → uses the token's lead phone;
  `/{token}/cart`; `PUT /{token}/cart/lines` `{item_id, variant_id, qty}`;
  `/{token}/addresses`; `/{token}/pincode/{pin}`;
  `POST /{token}/quote` `{payment}` → `shop_cart.view`.
  Rate limit: the app default limiter (200/minute) already applies; add nothing.
  Errors: `ShopError` (defined in `shop_settings`) → 409 `{"detail": message}`.

- [ ] **Step 1: Failing tests** (TestClient + patched `get_supabase` to FakeSupabase, as in `test_new_bill_customer_summary.py`):
  `test_unknown_token_404`, `test_shop_off_returns_410`, `test_lists_only_ready_products_of_token_tenant`, `test_draft_and_service_items_hidden`, `test_sold_out_listed_last`, `test_card_price_is_lowest_variant`, `test_left_tag_only_when_tracked_and_low`, `test_category_filter_uses_attributes_category`, `test_product_of_other_tenant_404`, `test_waitlist_uses_token_phone_not_body`.
  In `test_shop_cart.py`: `test_qty_capped_at_10_untracked`, `test_qty_capped_at_stock`, `test_zero_removes_line`, `test_saved_address_has_no_street`, `test_view_marks_short_line`, `test_pincode_bad_format_none` (no network call: patch httpx).
- [ ] **Step 2:** Run; expect FAIL. **Step 3:** Implement. **Step 4:** Run; expect PASS.
- [ ] **Step 5:** `/code-review` on the diff (public routes read tenant data). Leave uncommitted.

---

### Task 5: Razorpay return address and shop-order expiry

Planner-owned (payments, webhook).

**Files:**
- Modify: `backend/app/services/payment_razorpay.py:83` (`create_payment_link` gains `callback_url: str | None = None`; when set, send `callback_url` and `callback_method: "get"`; the comment at ~121 updated)
- Modify: `backend/app/services/deals.py:527` (`send_payment_link` gains `callback_url: str | None = None`, passed through)
- Modify: `backend/app/routes/intake.py` `_handle_deal_payment_event`:
  (a) `payment_link.expired` on a deal with `source == "shop"` and stage `awaiting_payment` → `mark_lost(tenant_id, deal_id, "Not paid in 24 hours", only_from=_OPEN_DEAL_STAGES)`; others keep `expire_deal_link`;
  (b) `payment_link.paid` on a shop deal: when the result's `stock_warnings` (returned by `record_payment`/`mark_won`) is non-empty, call `alert_events.shop_order_alert(..., title="Paid order is short of stock", text="{number} was paid but {item} is out of stock. Restock or refund it.")`; after the existing invoice send, send a `send_cta_url_message` "View order" → `orders.bill_url(bill_token)` (inside the window only; a failure never affects the payment).
- Modify: `backend/app/services/alert_events.py` (new function below `refund_done`)
- Test: `backend/tests/test_shop_payment_link.py`

**Interfaces:**
- Produces `create_payment_link(..., callback_url: str | None = None)` and `send_payment_link(..., callback_url: str | None = None)`.
- Produces `alert_events.shop_order_alert(db, tenant_id: str, *, deal_id: str, title: str, text: str) -> int`: a bell via `notify.notify_user(tenant_id, uid, "shop_order", title, text, db=db, push_url=f"/dashboard/deals/orders/{deal_id}")` to each of `money_viewers(db, tenant_id)`; returns how many were told; never raises. Task 7 uses it.

- [ ] **Step 1: Failing tests:** `test_callback_url_sent_when_given` (patched `_post` sees `callback_url` and `callback_method == "get"`); `test_no_callback_by_default` (payload has neither key); `test_expired_shop_order_is_cancelled`; `test_expired_staff_order_keeps_waiting` (existing behaviour); `test_paid_webhook_on_shop_order_records_payment` (shop deal through the existing `payment_link.paid` branch → paid, invoice send attempted); `test_paid_shop_order_oversold_alerts_owner`; `test_paid_shop_order_sends_view_order_button`; `test_shop_order_alert_never_raises`.
- [ ] **Step 2:** Run; FAIL. **Step 3:** Implement. **Step 4:** Run this file plus `tests/test_double_payment.py`; PASS.
- [ ] **Step 5:** `/security-review` on this diff. Leave uncommitted.

---

### Task 6: Place order (online and COD creation)

Planner-owned (creates orders and payment links).

**Files:**
- Create: `backend/app/services/shop_orders.py`
- Modify: `backend/app/services/orders.py` `create_bill` (~1257): accept optional `data["source"]` in `{"walk_in","whatsapp"}` (default `"walk_in"`), `data["channel"]` in `{"store","online"}` (default `"store"`) — live CHECKs allow only these; a shop order is recognised by `shop_payment`, not by source, `data["ship_to"]` (dict, stored on the deal), `data["shop_payment"]`, `data["return_url_base"]` (when set, `send_payment_link` gets `callback_url=f"{return_url_base}/order/{deal['bill_token']}"`), `data["send_invoice_on_paid"]` (bool). Defaults keep every current caller unchanged.
- Modify: `backend/app/routes/shop_public.py` (`POST /{token}/orders`, `GET /{token}/orders/{bill_token}`)
- Test: `backend/tests/test_shop_orders.py`

**Interfaces:**
- Consumes: `shop_cart.get_lines`, `shop_catalog.available`, `shop_pricing.quote`, `shop_links.shop_url`, `orders.create_bill`, `shop_pincode.lookup`, and `shop_cod.ask_confirm` (built in Task 7; patched in this task's tests).
- Errors: routes turn `ShopError` and `OrderError` into 409 `{"detail": message}`.
- Produces `shop_orders.place(db, tenant_id: str, lead: dict, body: dict) -> dict` where body = `{"client_ref": str, "payment": "online"|"cod", "address": {"saved_id"} | {"name","phone","line1","line2","city","state","pincode"}}`; returns `{"bill_token", "pay_url": str|None, "payment"}`. Steps it must do, in order: refuse an empty cart; re-check every line against `available()` and raise `ShopError("Only 1 left of Red cotton kurti (L). Change the quantity to continue.")` style messages; validate address (pincode `^[1-9][0-9]{5}$`, name and line1 required, phone 10 digits); build goods lines (`catalog_item_id`, `variant_id`, `qty`) plus `{"name":"Delivery","unit_price_paise":…,"qty":1,"gst_rate":charge_gst_rate}` and, for COD, `{"name":"Cash on delivery charge",…}` when non-zero; call `create_bill` with `mode="later"`, `handover="courier"`, `method="link"` (online) or `"cash"` with `advance_paise=0` (COD), `phone`/`name` from the token's lead, `client_ref`, `source="whatsapp"`, `channel="online"`, `ship_to` (full address), `shop_payment`, `send_invoice_on_paid=True`, `return_url_base=shop_url(token)`; save a new address to `customer_addresses` (or bump `last_used_at` on a saved one); empty the cart only after `create_bill` returns. COD: also sets `cod_confirm_by = now + 2 h` and calls `shop_cod.ask_confirm` (Task 7).
- Produces `shop_orders.status(db, tenant_id, lead_id, bill_token) -> dict` → `{"number","items","total_paise","payment","state": "paid"|"waiting"|"cod_waiting_confirm"|"cod_confirmed"|"cancelled"}`; 404 when the bill isn't this lead's.

- [ ] **Step 1: Failing tests:** `test_place_online_creates_shop_order_with_delivery_line`; `test_place_online_twice_same_ref_makes_one_order`; `test_place_rejects_short_stock` (no deal written); `test_place_rejects_empty_cart`; `test_place_rejects_bad_pincode`; `test_saved_address_fills_street_server_side`; `test_callback_url_points_to_order_page`; `test_cart_kept_when_link_fails` (patched `send_payment_link` raises → cart unchanged, no deal left, matching `_drop_unsent_bill`); `test_status_of_other_leads_bill_404`; `test_create_bill_defaults_unchanged` (staff call without new keys → source walk_in, channel store, shop_payment null).
- [ ] **Step 2:** Run; FAIL. **Step 3:** Implement. **Step 4:** Run this file and `tests/test_business_bills.py tests/test_bill_counters.py`; PASS.
- [ ] **Step 5:** `/security-review` on the diff. Leave uncommitted.

---

### Task 7: Cash on delivery confirm, cancel and timeout

**Files:**
- Create: `backend/app/services/shop_cod.py`
- Modify: `backend/app/queue/tasks.py` (periodic `shop-cod-timeout`, cron `*/5 * * * *`, `**_one_at_a_time("shop-cod-timeout")`, queue `"messages"`, like `booking_release_holds`)
- Test: `backend/tests/test_shop_cod.py`

**Interfaces:**
- Produces `ask_confirm(db, tenant_id: str, deal: dict, phone: str) -> str` returning `"buttons"|"template"|"staff_alerted"`. Inside the 24-hour window: `meta_cloud.send_interactive_buttons` with body `"Confirm your cash on delivery order {number}, {₹total}?"` and buttons `cod_yes:<deal_id>` "Confirm", `cod_no:<deal_id>` "Cancel". Outside: approved template `cod_confirm` (body vars: name, order number, total) via the same lookup `orders._approved_order_template` uses; none approved → `alert_events.shop_order_alert(..., title="Call to confirm a COD order", text="Call {name} to confirm COD order {number}.")` (Task 5).
- Produces `handle_button(db, tenant_id: str, phone: str, payload: str) -> bool` for `cod_yes:`/`cod_no:` (phone must be the deal's lead phone). Yes: set `cod_confirmed_at` only where it is null and stage is `awaiting_payment` (a repeat tap is a no-op), reply "Order {number} confirmed. We'll send it soon." with a URL button "View order" → `orders.bill_url(bill_token)`. No: `deals.mark_lost(..., "Customer cancelled COD")`, reply "Order {number} is cancelled."
- Produces `cancel_unconfirmed(now: datetime | None = None, db=None) -> int`: COD deals with `cod_confirmed_at is null`, `cod_confirm_by < now`, stage `awaiting_payment` → `mark_lost(..., "COD not confirmed in 2 hours")` and, inside the window, "We didn't hear back, so order {number} is cancelled. Tap below to order again." with an "Open shop" URL button.
- Stock: confirmed-but-unpaid COD orders are held through `shop_catalog.available` (Task 4); stock is deducted by the existing `mark_won` when the cash is recorded. **Deviation from spec §7 wording ("stock is taken now"):** holding gives shop customers the same no-double-sell guarantee without adding a stock-taken flag to `mark_won`/`mark_lost`/refunds. A staff counter sale can still sell a held piece; the COD order is visible in Orders.

- [ ] **Step 1: Failing tests:** `test_ask_confirm_in_window_sends_buttons`; `test_cod_outside_window_with_template`; `test_cod_outside_window_without_template_alerts_staff`; `test_yes_confirms_once` (second tap sends nothing); `test_yes_from_other_phone_ignored`; `test_no_cancels`; `test_timeout_cancels_only_unconfirmed_and_overdue`; `test_confirmed_cod_holds_stock_in_shop` (stock 1, one confirmed COD for it → `available()` 0).
- [ ] **Step 2:** Run; FAIL. **Step 3:** Implement. **Step 4:** Run; PASS. Leave uncommitted.

---

### Task 8: Welcome, shop link, My orders, Talk to us (chat side)

Planner-owned for the `webhook.py` edit.

**Files:**
- Create: `backend/app/services/shop_chat.py`
- Modify: `backend/app/routes/webhook.py` (new `_handle_shop_message(db, tenant_id, lead_id, phone, msg_type, msg, body, is_first_message) -> bool` beside `_handle_booking_message`; called right after the feedback handler at ~1418 with `continue` when True)
- Test: `backend/tests/test_shop_chat.py`

**Interfaces:**
- Consumes: `shop_settings.get_shop_settings`, `shop_links.issue_token/shop_url`, `shop_cod.handle_button`, `meta_cloud.send_interactive_buttons`, `meta_cloud.send_cta_url_message`, `ai_reply._trigger_chat_escalation`.
- Produces `shop_chat.handle(db, tenant_id, lead_id, phone, payload: str, text: str, is_first_message: bool) -> bool`:
  - payload `cod_yes:`/`cod_no:` → `shop_cod.handle_button`.
  - shop off → False for everything else.
  - `is_first_message` → welcome: header image `banner_url` (else none), body `"Welcome to {shop}{, first name}! Tap below to see our collection, check your orders or talk to us."`, buttons `shop:catalogue` "View catalogue", `shop:orders` "My orders", `shop:talk` "Talk to us". True.
  - payload `shop:catalogue`, or `wants_shop(text)` → CTA URL message body "Here's our shop" button "Open shop" → `shop_url(issue_token(...))`. True.
  - payload `shop:orders`, or text equal (case-insensitive, trimmed) to "my orders"/"my order"/"orders" → up to 3 latest deals of the lead: `"{number} · {items} · {status} · {₹total}"` lines, and a "View order" URL button for the newest (`orders.bill_url`); none → "You have no orders yet." with the "Open shop" button. True.
  - payload `shop:talk` → `_trigger_chat_escalation(lead_id=…, reason="Customer tapped Talk to us", tenant_id=…, assigned_to=None, db=db)` and reply "Someone from {shop} will reply here soon." True.
  - else False (the AI answers).
- Produces `wants_shop(text: str) -> bool`: True when the message has ≤ 6 words and contains one of `catalogue, catalog, collection, shop, "show me", "all products", "new arrivals"` (case-insensitive). 

- [ ] **Step 1: Failing tests:** `test_first_message_sends_welcome_with_three_buttons`; `test_first_message_shop_off_falls_through`; `test_view_catalogue_sends_open_shop_link`; `test_wants_shop_short_messages_only` ("show me kurtis" True; "do you have a red kurti in L size for my sister's wedding next week" False); `test_my_orders_lists_latest_three`; `test_my_orders_none_offers_shop`; `test_talk_opens_handover`; `test_cod_payload_routed`.
- [ ] **Step 2:** Run; FAIL. **Step 3:** Implement `shop_chat.py` and the webhook hook (the inbound message is already saved before the hook, as for bookings). **Step 4:** Run this file and `tests/test_webhook*.py`; PASS.
- [ ] **Step 5:** `/security-review` on the webhook diff. Leave uncommitted.

---

### Task 9: "View product" button in AI replies

**Files:**
- Modify: `backend/app/services/choices.py` (`split_link`: a URL whose path contains `/shop/` gets label from new `PRODUCT_LABELS` — `"en": "View product"`, `"tanglish": "Product paarunga"`, `"ta": "பொருளைப் பார்க்க"`, `"hi": "प्रोडक्ट देखें"`; other languages fall back to English)
- Modify: `backend/app/services/ai_reply.py` (after `_load_catalog_images` ~2321: `reply_text = _with_product_link(reply_text, tenant_id, lead_id, deal_outcome.image_item_ids, db)`)
- Test: `backend/tests/test_shop_product_link.py`

**Interfaces:**
- Produces `ai_reply._with_product_link(reply_text: str, tenant_id: str, lead_id: str | None, item_ids: list[str], db) -> str`: appends `"\n\n" + shop_links.product_url(issue_token(...), item_id)` only when the shop is on, `lead_id` is set, exactly one distinct item id is given, that item is a Ready product, and `reply_text` has no URL yet. Never raises (returns `reply_text` on any error).

- [ ] **Step 1: Failing tests:** `test_link_added_for_single_product`; `test_no_link_for_two_products`; `test_no_link_when_shop_off`; `test_no_link_when_reply_has_url`; `test_split_link_labels_shop_url_view_product`; `test_split_link_payment_label_unchanged`.
- [ ] **Step 2:** Run; FAIL. **Step 3:** Implement. Read `docs/whatsapp-master-prompt.md` first; no prompt text changes are needed. **Step 4:** Run this file and `tests/test_choices*.py`; PASS. Leave uncommitted.

---

### Task 10: Dashboard — Online shop tab, settings API, banner upload, Category field

**Files:**
- Create: `backend/app/routes/shop.py` (auth router, mounted in `main.py` at `/api/v1/shop` with `dependencies=_auth`)
- Create: `frontend/app/dashboard/catalog/OnlineShopTab.tsx`, `frontend/lib/shopSettingsApi.ts`
- Modify: `frontend/app/dashboard/catalog/page.tsx` (`CatalogTab` gains `"shop"`; `TABS` gains `{ id: "shop", label: "Online shop", icon: "🛍️" }` in the same style as the others; render `<OnlineShopTab canManage={canManageCatalog} />`)
- Modify: the Catalogue item editor under `frontend/app/dashboard/catalog/items/[id]/` (a "Category" text input with suggestions from existing categories, saved as `attributes.category` through the existing item update, which already accepts `attributes`)
- Test: `backend/tests/test_shop_settings_routes.py`, `frontend/lib/shopSettingsApi.test.ts`

**Interfaces:**
- Routes: `GET /api/v1/shop/settings` (`catalog.view`) → settings + `shop_link_example` + `categories_available` (distinct `attributes.category` of Ready products); `PUT /api/v1/shop/settings` (`catalog.manage`) → `save_shop_settings`; `POST /api/v1/shop/banner` (`catalog.manage`, multipart, JPG/PNG checked from the bytes, ≤ 2 MB) → uploads to bucket `catalog-media` at `shop/{tenant_id}/banner-{uuid}.{ext}` and returns `{"url"}`; `POST /api/v1/shop/qr` (`catalog.manage`) → reuses the existing QR-link service to make a counter QR that opens the shop's WhatsApp chat with "Hi", returns its image URL.
- UI (one card per group, one Save button at the bottom, "Unsaved changes" marker, no instant-save switches): Switch "Online shop on"; Banner upload with preview; Categories as chips to tick and drag into order; Return policy textarea (300 chars, counter); Delivery: charge ₹, free above ₹ (blank = never), arrives in min–max days; Cash on delivery: switch, extra charge ₹, maximum order ₹; Share: counter QR button. Read-only for `catalog.view` without `catalog.manage`. Layout follows the existing Catalogue tabs; phone width 390 px stacks to one column.

- [ ] **Step 1: Failing tests:** backend `test_get_requires_catalog_view`, `test_put_requires_catalog_manage`, `test_banner_rejects_non_image_bytes`, `test_banner_rejects_over_2mb`, `test_categories_available_only_ready_products`; frontend `shopSettingsApi.test.ts`: `rupeesToPaise("60") === 6000`, `paiseToRupees(null) === ""`, `validate()` returns "Pick fewer days first" style message when min > max.
- [ ] **Step 2:** Run; FAIL. **Step 3:** Implement. **Step 4:** `python -m pytest tests/test_shop_settings_routes.py -q` PASS; `npm run typecheck && npm run lint && npm test` PASS. Leave uncommitted.

---

### Task 11: Public shop pages (frontend)

**Files:**
- Create: `frontend/lib/shopApi.ts` (types and fetchers for every Task 4 and Task 6 route; `API_URL` the same way `lib/api.ts` does)
- Create: `frontend/app/shop/[token]/layout.tsx` (no dashboard chrome; light theme; `max-w-md` centred column; header with X that does `window.close()` and falls back to `history.back()`)
- Create: `frontend/app/shop/[token]/page.tsx` (list), `frontend/app/shop/[token]/p/[itemId]/page.tsx` (product), `frontend/app/shop/[token]/cart/page.tsx` (cart and checkout), `frontend/app/shop/[token]/order/[billToken]/page.tsx` (after pay / place)
- Create: `frontend/app/shop/[token]/_parts/` (`ProductCard.tsx`, `CartBar.tsx`, `SizeChips.tsx`, `AddressForm.tsx`, `ChargesSummary.tsx`, `ClosedOrExpired.tsx`, `cartStore.ts`)
- Test: `frontend/app/shop/[token]/_parts/cartStore.test.ts`, `frontend/lib/shopApi.test.ts`

**Interfaces:**
- Consumes every public route from Tasks 4 and 6.
- Look: follows the 1 Dec mockup screens 2–4 (`https://claude.ai/artifact/K4FWuP1wW72bj1qqW69ybi`) and the design pack C03/C04/C06/C07 notes: 2-column grid, filter chips that scroll sideways, sticky cart bar, product page with swipe photos, size/colour chips (sold out greyed with "Notify me when back"), delivery line, return policy line, sticky "Add to cart" / "Buy now"; checkout with saved address as "Name, City Pincode · Use this address", charges listed before the button, "Pay ₹X" or "Place COD order".
- Order page: polls `GET /{token}/orders/{bill_token}` every 3 s for up to 60 s while `state == "waiting"`; texts: paid → "Payment received. Your invoice is on WhatsApp."; waiting → "Waiting for payment confirmation…"; COD → "Check WhatsApp and tap Confirm within 2 hours."; cancelled → "This order was cancelled." plus "Back to WhatsApp" button.
- Product page "Talk to us" link → `https://wa.me/{whatsapp}?text=` + "Hi! A question about {product name}" (same pattern as `frontend/app/item/[id]/page.tsx`).
- 404/410 from any call → `ClosedOrExpired` ("This link has expired. Go back to WhatsApp and tap View catalogue." / "The shop is closed right now.").
- Photos: `next/image` is not used for public bucket URLs today; use `<img loading="lazy" decoding="async">` with fixed aspect boxes so cards don't jump; 20 per page with an IntersectionObserver sentinel.
- `cartStore.ts`: `useCart(token)` SWR hook over `GET /cart` with optimistic `setLine(itemId, variantId, qty)`.

- [ ] **Step 1: Failing tests:** `cartStore.test.ts`: optimistic qty update then server value wins; `setLine(…, 0)` removes. `shopApi.test.ts`: 404 → `{kind:"expired"}`, 410 → `{kind:"closed"}`, 409 short-stock error message passed through.
- [ ] **Step 2:** Run `npm test`; FAIL. **Step 3:** Implement. **Step 4:** `npm run typecheck && npm run lint && npm test` PASS. Leave uncommitted.

---

### Task 12: End-to-end check in the browser (safe mode)

**Files:** none (verification task).

- [ ] **Step 1:** Backend `bash scripts/dev-backend.sh` (safe mode: scheduler paused, outbound dry-run). Frontend `NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev`.
- [ ] **Step 2:** As the UI test tenant (`Aira UI Test (Claude)`): Catalogue › Online shop — switch on, set delivery ₹60 free above ₹999, COD on ₹40 max ₹3,000, categories, return policy; Save. Give 3 products a category, sizes and stock.
- [ ] **Step 3:** Issue a token for a test lead from a Python shell (`shop_links.issue_token`), open `/shop/<token>` at 390×844 in the built-in browser: list, filter, search, product, sold-out size, Notify me, cart, saved-address masking, COD shown/hidden at the limit, Place COD order → order page text. Pay online → confirm the browser is sent to a Razorpay URL (dry-run: no payment made).
- [ ] **Step 4:** Check Orders shows the shop order with Delivery and COD charge lines and source "shop". Screenshot list, product, checkout and order pages for the owner.
- [ ] **Step 5:** Run the full backend suite `PYTHONUTF8=1 python -m pytest -q` and the frontend checks; both pass.

---

### Task 13: Reviews, notes, Meta template

**Files:**
- Modify: `.agents/context/subsystem-notes.md` (new `## WhatsApp shop (step 1, 2026-12)` block under 8,000 chars: token model, why the street never reaches the browser, COD holds vs `mark_won`, shop-order expiry rule, welcome hook order in `webhook.py`)
- Modify: `.agents/decisions/log.md` (2026-12 entry: own shop page over Meta catalogue, Razorpay page over pop-up, three-button welcome, COD hold deviation)

- [ ] **Step 1:** `/code-review` on the whole diff; fix what it finds. **Step 2:** `/simplify`. **Step 3:** `/security-review` with `.agents/context/security-checklist.md` (public routes, token, upload, webhook, payment link). **Step 4:** `superpowers:verification-before-completion`.
- [ ] **Step 5 (owner action, outward-facing — ask before doing):** submit utility template `cod_confirm` for the clothing shop's number: body `Hi {{1}}, please confirm your cash on delivery order {{2}} for {{3}}.` with quick replies "Confirm" / "Cancel" (payloads `cod_yes:<id>` / `cod_no:<id>` set at send time).
- [ ] **Step 6:** `git fetch`; check `HEAD..origin/main` for teammate commits on the same files; rebase and re-run tests if any. Leave everything uncommitted for the owner.
