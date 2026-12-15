# Plan: make Anril match Meta's messaging-limit rules (2026-12-15)

Sources checked (Meta, live): Messaging limits (updated 2026-05-21), webhook references for
`account_alerts`, `business_capability_update`, `phone_number_quality_update`, WABA field `owner_business_info`.

## Evidence found

| # | Finding | Evidence |
|---|---|---|
| A | `phone_number_quality_update` and `account_alerts` are **dropped before any handler**. Their payloads carry no phone number, only the WABA id in `entry.id`; `_resolve_tenant_from_payload` only maps a WABA to a client for `business_capability_update`. | `webhook.py:312-335`; Meta payload syntax; Render log: 7 × "no tenant for signed payload — dropping" since 2026-12-08 |
| B | The `phone_number_quality_update` handler reads `phone_number_id` and `quality_rating`, which **Meta never sends** in that webhook (it is about throughput now). So even if A were fixed, nothing would match. | `webhook.py:903-925` vs Meta reference |
| C | Meta's "limit increase denied / deferred / need more info" alert (`account_alerts`, `INCREASED_CAPABILITIES_ELIGIBILITY_*`) is never shown to the client. | no handler anywhere (`grep account_alerts` = 0 hits) |
| D | Dropped events are logged without saying which event they were, so we can't tell what we lost. | the log line above |
| E | `TIER_1K` is in our level map but is not a value in any of the four Meta references (they list 50, 250, 2K, 10K, 100K, UNLIMITED, NOT_SET). | `meta_cloud.py:104` |
| F | Numbers-page guide: "send 2,000 good-quality template messages in 30 days". Meta: 2,000 delivered messages to **different people**, **outside the 24-hour window**, using high-quality templates. | `numbers/page.tsx:163` |
| G | Meta's limit belongs to the **business portfolio**; we count usage per Anril client. If two clients share a portfolio, each can use 90% of it. We don't store the portfolio id, so this can't be checked today. | `outbound_router.py:63`, `app_settings` has no portfolio key |

Already correct (verified, no change): limit levels, the fields we read, unique-people / outside-window / moving-24h / delivered-only counting, per-number 24h window, `business_capability_update` parsing (TIER_* and plain numbers), the scheduled `number_sync` poll (it already records quality + limit and acts on yellow/red — `number_sync.py:72-121`; live history rows every ~30 min to 3.5 h).

## Limit calculation check (2026-12-15, live)

Correct. Every template goes through `meta_cloud.send_template_message` (the only `"type": "template"` payload in
`app/`), which logs it via `count_template_send` when the 24h window with that number is closed. Astro Tamil - ORG,
last 24h: 129 log rows, all 129 match a real send (`auto_message_sends.meta_message_id`) — app-trigger sends,
which have no `messages` row, which is why the messages table showed only 12 people. Failed receipts un-count
unconditionally (`webhook.py:739-744`). Known safe-side over-counts, left as is: sends never delivered nor failed;
a customer who wrote to number A then B is "outside the window" for A. Sends made outside Anril (WhatsApp Manager,
Private Send) are covered only by the 10% reserve; Private Send volume is 0 this week.

## Hostile review: what was wrong in this plan (checked against source)

1. **Step 3 would have failed silently.** `incidents.type` has a CHECK constraint (live DB) listing fixed types;
   `limit_increase_denied` is not one, and `_incident` swallows the error. → No incidents row; use the bell/push alert.
2. **A new alert type is not just a string.** `tests/test_alerts_quiet_time.py:149` requires every
   `alert_catalog` key to be in `notification_config` defaults, and the Alerts settings page lists the catalog.
   → Register `messaging_limit_not_raised` in both.
3. **Deleting `update_number_quality` breaks the cross-tenant regression test** (`test_webhook_cross_tenant_entries.py:177`),
   which patches it. That test guards a real attack (another client's WABA smuggled into a signed payload).
   → Rewrite it for the new handler with Meta's real payload; keep the attack case.
   Also dropped: the "once per day" de-dupe — Meta sends one alert per decision, and `notify_user`'s only de-dupe is lead-shaped.

Claims that survived: WABA lookup works (`app_settings.value` is plain text; `_get_tenant_id_for_waba` returns
None for shared/unknown WABAs); `entry.id` is the WABA id for all three webhooks (Meta syntax); no other code calls
`update_number_quality` / `handle_quality_yellow`; `number_sync` already handles yellow and red.

## Changes

1. **Route account-level webhooks by WABA** — `app/routes/webhook.py`
   `_resolve_tenant_from_payload`: map `entry.id` → client via `_get_tenant_id_for_waba` for fields in
   `ACCOUNT_FIELDS = {"business_capability_update", "phone_number_quality_update", "account_alerts"}`.
   The signature is still verified against that client's secret (unchanged flow).
   On "no tenant", log the field names: `no tenant for signed payload (fields=...) — dropping`.
2. **`phone_number_quality_update` per Meta's format** — `app/routes/webhook.py`
   Check the WABA is the signed client's (same as capability update), read `max_daily_conversations_per_business`
   with `tier_from_capability_update`, `set_portfolio_limit`. Remove the dead `phone_number_id` / `quality_rating`
   path. Quality stays with `number_sync` (it already does yellow/red).
   Delete `update_number_quality` and `handle_quality_yellow` from `app/services/failover.py` if nothing else
   calls them (grep shows only the webhook does).
3. **`account_alerts` → tell the client** — new `app/services/limit_alerts.py`
   `handle_account_alert(db, tenant_id: str, value: dict) -> int`: for `INCREASED_CAPABILITIES_ELIGIBILITY_DEFERRED |
   _FAILED | _NEED_MORE_INFO` with `alert_status == "ACTIVE"`: `notify_user` every `number_alert_user_ids` person
   with type `messaging_limit_not_raised` (registered in `alert_catalog.py` + `notification_config.py` defaults).
   Plain-language text per type (verify the business / send to more different people with good templates / verify
   identity), link to `/dashboard/numbers`. Other alert types (OBA, profile picture): logged only. Never raises.
4. **Remove `TIER_1K`** — `app/services/meta_cloud.py`; update `tests/test_meta_messaging_tier.py`.
5. **Guide wording** — `frontend/app/dashboard/numbers/page.tsx:163`:
   "Verify your business, or deliver good-quality templates to 2,000 different people (outside the 24-hour reply window) in 30 days. Meta then reviews."
6. **Store the business portfolio id** — `app/services/number_sync.py` + `meta_cloud.py`
   `get_waba_owner_business_id(waba_id, tenant_id) -> str | None` (`GET /{waba}?fields=owner_business_info`),
   saved as app setting `meta_business_portfolio_id` during `sync_tenant_numbers` when missing. No migration.
   After deploy, one SQL query shows whether any two clients share a portfolio. **Counting usage across clients
   (G) is decided after that data, not now.**

## Tests (written first, seen failing)

- `tests/test_webhook_cross_tenant_entries.py`
  - `test_quality_update_routes_by_waba_and_sets_limit` (Meta's real payload, `TIER_2K` → `set_portfolio_limit(t, 2000)`)
  - `test_quality_update_for_another_clients_waba_is_dropped`
  - `test_account_alert_routes_by_waba_and_reaches_handler`
  - rewrite the existing quality-update test that uses a made-up `phone_number_id` payload
- `tests/test_limit_alerts.py`: denied alert → 1 incident + owner notified; repeat same day → not re-notified;
  `alert_status="NONE"` → nothing; OBA alert → nothing; bad payload → no raise
- `tests/test_meta_messaging_tier.py`: `TIER_1K` → None
- `tests/test_number_sync*.py`: portfolio id fetched and saved once; Meta error → sync still succeeds

## Prem, in Meta's dashboard (I can't see it)

developers.facebook.com → your Anril app → WhatsApp → Configuration → Webhook fields: make sure
`account_alerts`, `business_capability_update` and `phone_number_quality_update` are **Subscribed**.

## Checks

`/code-review`, `/simplify`, `/security-review` (webhook change), full backend tests, frontend typecheck + lint.
