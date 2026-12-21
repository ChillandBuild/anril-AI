# Group 5: Order stages (built 2026-12-21)

Approved by Prem. One "working on it" step becomes 1 to 6 named stages (Cutting, Stitching, Trial). Migration
`413_order_stages.sql` (+ undo). Not applied yet.

## Decisions

- **List.** Kept in `orders_settings` as `stages: [{name, tell_customer, message}]`. A business that never set it
  has one stage named after its old `working_label`, so nothing changes. `working_label` is still returned: it is the
  first stage's name. A save without `stages` (an old screen) names the first stage and keeps the rest.
- **Own words** may hold only `{order}` and `{stage}`; any other `{...}` is refused. Saved as one line.
- **On the order.** `deals.work_stage` and `work_stage_pos` copy the stage when it gets there. New orders are stamped
  with the first stage. When the first stage's name changes, orders in hand that never moved are stamped with the old
  name first. An order whose stage was removed keeps its name; its next is what stands in that place now.
- **Moving.** `POST /orders/{id}/delivery` with `action: "working", stage` (same permission as Mark ready). Refused
  once an order is ready, shipped, delivered, taken, cancelled or still a quote. A double tap does nothing. Moving an
  unconfirmed cash on delivery order confirms it, as packing it does.
- **Message.** Once per stage name per order: `order_stage_notices` is claimed before sending. A message that never
  left gives the claim back; `send_failed` does not, as it may have gone. Share on WhatsApp counts as told. A new
  order starts at the first stage without a message. Template outside 24 hours: `anril_order_stage`.
- **Never auto-cancelled.** Leaving the first stage sets `deals.work_started_at`, which stays set if the order is moved
  back. `close_overdue_orders` rings the bell instead, and the cancelling UPDATE checks the column too, so a move
  during the sweep blocks the cancel.
- **Timeline.** Each move is an activity-log row (`order.stage_moved`) shown on the order with who did it. It is not
  listed on the Activity log page, which shows only chosen kinds.
- **Where the name shows.** Order page, Orders list, the AI's ORDERS block, open orders in Anril in WhatsApp, and the
  connector. A courier order still says "To pack" when the business has one stage. The bill page never showed the step.
- **Anril in WhatsApp** has "Move to next stage", only for a business with more than one stage.

## Not changed

- A WhatsApp shop order paid online and still unpaid is cancelled when its link expires (24 h, `routes/intake.py`),
  whatever its stage.

## Files

- Backend: `services/order_stages.py` (new), `orders.py`, `deals.py`, `order_quotes.py`, `deal_actions.py`,
  `deal_engine.py`, `template_setup.py`, `routes/orders.py`, `client_mcp/tools_read_money.py`, `owner_wa/menus.py`,
  `owner_wa/actions/shop.py` and `__init__.py`.
- Frontend: `deals/orders/orderStages.ts`, `StagesEditor.tsx`, `StageControl.tsx` (new), `OrderSettingsDialog.tsx`,
  `orderSteps.ts`, `orderUi.tsx`, `[id]/page.tsx`, `deals/OrdersTab.tsx`, `lib/api.ts`.
- Tests: `test_order_stages.py`, `test_owner_wa_actions.py`, `orderStages.test.ts`, `orderSteps.test.ts`,
  `StageViews.test.tsx`. `conftest.py` stops tests reading live order settings.

## Before deploy

Apply 413 before the backend goes out: the Orders list reads the new columns.

## Hostile review (planner, 21 Dec)

- **A stage move could undo "Ready".** The save only checked "not cancelled", so a tap on an old screen pulled a
  ready, shipped or taken order back into work. The UPDATE now claims only an order still at none/working.
- **An online shop order was cancelled mid-work.** The expired pay link cancelled it even past its first stage
  (`routes/intake.py`). It now passes `only_unstarted`; a started order stays open and only its dead link is cleared.
- **"Tell the customer" on the first stage** showed a message that new orders never get. The editor now says it is
  only sent when staff move an order there.
- Screens checked in the browser with fake stages (nothing saved). Migration 413 applied live 2026-12-21.
