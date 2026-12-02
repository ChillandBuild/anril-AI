# WhatsApp shop, step 1: shop page, checkout and pay — design

Date: 2026-12-02 · Status: draft for approval

Sources: "Anril – WhatsApp-only sales journey" doc and "Anril WhatsApp Flow Design Pack"
(both 21 Nov 2026; screens C01–C07, C09, D01, D03), and the explainer
"Anril WhatsApp Shop" (1 Dec 2026). Where this document and those disagree, this document wins
for step 1.

## Why

A new clothing shop is joining Anril and wants to sell through WhatsApp. Today a customer can
only chat: the AI answers and sends photos, and staff make bills by hand. Step 1 lets a customer
go from "Hi" to a paid order (or a confirmed cash-on-delivery order) without leaving WhatsApp,
and the order lands in Anril's Orders like any staff-made order.

No live shop sells physical products in Anril today (checked 2 Dec: only the Astro Tamil shops,
which sell services, plus the UI test shop). This shop is the first, so step 1 is built for a
clothing shop that ships by courier.

Decided on 1 Dec: our own shop page, not Meta's catalogue. It needs no Meta catalogue approval,
products go live as soon as they're saved, and only our page can show filters, sizes, delivery
charge and COD before the customer pays.

## Goals

- A customer taps one button in the chat and the shop opens inside WhatsApp, already knowing who
  they are (no login, no OTP).
- They browse, filter, pick a size and colour, see the delivery charge and the COD charge before
  paying, and pay online through the shop's own Razorpay, or choose cash on delivery.
- The order shows in Orders with its GST invoice, exactly like staff-made orders, and the
  invoice reaches the customer in the chat.
- The owner sets the shop up on one dashboard page and never re-enters products: the Catalogue
  is the only product list.

## Non-goals (later steps)

Owner approval of orders and the Anril Assistant number (step 2). Coupons, loyalty points,
referral. Try-on. Ratings and "bought this week". Struck MRP prices and offer banners. Gift
address, buyer GSTIN at checkout. Change-address and cancel buttons. Cart reminders. Store
pickup and branches. Part advance, instalments, subscriptions. Holding stock while a customer
pays. A "My orders" web page (step 1 answers in the chat). Meta's catalogue.

## Anti-goals (a failure even if it works)

- A payment that doesn't become an order, or becomes two.
- A customer surprised at checkout by a charge they didn't see.
- A forwarded shop link that shows someone else the customer's street address.
- Any shop's data reachable from another shop's link.
- A slow page on a cheap phone over 4G.
- Customer-facing text that says "Aira".

## Constraints

- WhatsApp: at most 3 reply buttons per message; a link button (CTA URL) is its own message type
  and can't sit next to reply buttons outside a template; after 24 hours of customer silence,
  only templates go out.
- Money: Razorpay payment links on the shop's own keys (`razorpay_key_id`/`_secret` in
  app_settings). The only thing that marks an order paid is the `payment_link.paid` webhook
  (`routes/intake.py` ~698 → `record_payment` → invoice). Step 1 adds no new way to take money.
- Every public route finds the shop and the customer from the link's token alone, never from
  anything else the browser sends.
- Shop page in simple English; chat stays in any language.
- Settings apply only when Save is pressed. Every tabbed page shows "Page / Active tab" in the
  header (`HEADER_TABS` in `AppHeader.tsx`). A new dashboard page gets its own permission key.
- Auth, payments and public routes → `/security-review` and `.agents/context/security-checklist.md`.
  Payments, RLS and migrations are done by the planner, never delegated to a worker.

## Approaches considered

- **Payment: Razorpay's payment page (picked).** "Pay ₹X" creates the order and its payment link,
  and the browser goes to Razorpay's page; after paying, Razorpay sends the customer back to our
  "Order placed" page. It reuses the payment-link and webhook code that already marks orders paid
  and sends the invoice. Cost: a short jump to a Razorpay-branded page.
- Payment: Razorpay pop-up on our page. Dropped for step 1: a new way of taking money (Razorpay
  Orders, a new webhook event, signature checks, double-payment guards). Can replace the redirect
  later without changing anything else.
- Meta's catalogue. Dropped: every product reviewed by Meta, at most 30 products per message, no
  room for our filters or delivery charges, and Anril's app would need catalogue permission
  re-approved.
- WhatsApp Flows (forms inside WhatsApp). Dropped: no real product grid with photos and scrolling.
- A separate shop app or domain. Dropped: a second thing to deploy; the existing web app already
  serves public pages (`/item/[id]`, `/bill/[token]`, `/book/[token]`).

## The design

### 1. Welcome message (screen C01)

Sent instead of the AI's first reply when a new customer's first message arrives and the shop has
its online shop switched on (hook: `is_first_message` in `routes/webhook.py` ~1333). Header image
(the shop's banner or logo), a greeting with the shop's name, and three reply buttons (decided by
the owner, 2 Dec): **View catalogue**, **My orders**, **Talk to us**. Sent directly with
`send_interactive_buttons` (WhatsApp allows 3), not through `choices.py`, whose cap of 2 stays as
it is for AI replies. Button ids carry a prefix and are handled beside bookings' `bk_yes:<id>` in
`routes/webhook.py` ~358:
- View catalogue → a second message, "Here's our shop", with an **Open shop** link button
  (the customer's personal link). Two taps to the shop; the owner chose this over a single link
  button so My orders and Talk to us stay one tap.
- My orders → the orders reply in section 8.
- Talk to us → the existing hand-over to staff (AI pauses, staff are alerted), with a short
  "Someone from the shop will reply here" message.

Typed questions after the welcome go to the AI as today.

Returning customers, and customers who wrote before the shop was switched on, don't get the
welcome. They reach the shop when they ask for it ("show me kurtis", "catalogue", "shop"): the
reply carries their shop link as a link button, whether that comes from the AI or from a simple
keyword check (builder's call). The link only ever goes out in reply to a customer's message, so
it is always inside the 24-hour window and never needs a template.

### 2. The personal shop link

- A random token (like `bill_token`: `secrets.token_urlsafe`, at least 16 bytes) stored with
  tenant and customer (lead), valid 30 days. Each new "View catalogue" reuses the customer's live
  token and pushes its expiry 30 days out. An expired or unknown token shows a plain page:
  "This link has expired. Go back to WhatsApp and tap View catalogue."
- Pages: `/shop/[token]` (list), `/shop/[token]/p/[itemId]` (product), `/shop/[token]/cart`
  (cart and checkout), `/shop/[token]/order/[billToken]` (after paying or placing).
- A forwarded link still works for whoever opens it (no login by design), so saved addresses are
  shown only as name, city and pincode. The street never goes to the browser; the server fills it
  in when the order is placed.

### 3. Shop page (C03)

Ready catalogue items of type product, 20 at a time with endless scroll. Search by name. Filter
chips from each item's category: `catalog_items.attributes.category`, the key the staff bill
picker already reads as the item's group (`orders.bill_options`). The Catalogue item form gets a
plain Category field that writes it; the owner picks which categories show and their order. Card:
first photo, name, price, "Only N left" when stock is tracked (not null) and at or under the
item's `low_stock_at`, "+ Add". Price: a size or colour's own `price_paise` when it has one, else
the item's; the card shows the lowest. Untracked stock (null) means always available, with no
"left" tag. Quantity per line: up to 10, or the stock left if lower. Sold-out items sit at the end
with "Sold out". A cart bar sticks to the bottom once the cart has items. Trust strip: shop
address, return policy, "Secure payment".

### 4. Product page (C04)

Photos to swipe, name, price (the chosen size's price if it has one), size and colour chips with
stock per size and colour, sold-out ones greyed with "Notify me when back" (the existing waitlist).
Delivery line from settings ("Free delivery above ₹999 · arrives in 3–5 days", or the flat charge).
Return policy line. "Add to cart" and "Buy now" (Buy now goes straight to checkout with only this
item). "Talk to us" opens the chat with the product name typed.

### 5. Cart and checkout (C06, C07)

- The cart is kept on the server per customer (so it survives closing the page, and step 4's cart
  reminders can read it). Change quantity, remove.
- Address: name prefilled from the customer, a delivery phone (defaults to theirs), address lines,
  pincode. The pincode fills city and state. A saved address appears as "Priya S, Coimbatore
  641018 · Use this address".
- Charges, all worked out on the server and shown before the button: items, delivery (flat charge,
  free when items reach the owner's amount), COD charge if COD is picked, total.
- The shop ships by courier anywhere in India: one delivery charge for everyone, and any valid
  6-digit pincode is accepted. Charges by region and a list of served pincodes are later.
- Payment choice: "Pay online" or "Cash on delivery (+₹40)". COD shows only when COD is on and the
  total is within the owner's COD limit.
- Stock is checked again when the button is pressed; anything short is shown and the order isn't
  placed.
- The bill shows delivery and the COD charge as their own lines. Their GST treatment follows the
  shop's accountant; default to the same rate as the goods (shipping on goods is treated as part
  of one supply). Build with that default; the owner confirms it with their accountant before
  launch, and a different answer is a one-line change, not a launch blocker.

### 6. Pay online

"Pay ₹X" creates the order through the same path as staff orders (`orders.create_bill` or a
shared core under it): mode later, handover courier, method link, source "shop", channel
"whatsapp", the address copied onto the order, invoice sent when paid. The payment link gets a
return address to `/shop/[token]/order/[billToken]` (`create_payment_link` gains an optional
`callback_url`). The browser goes to the link. The return page never trusts the redirect: it shows
"Payment received" only once the webhook has marked the order paid, and "Waiting for
confirmation…" until then. Pressing Pay twice (or a reload) must not make two orders (send a key,
as `client_ref` does today). If the last piece sells out between pay and the webhook, the order is
still recorded and the owner is told at once so they can refund (existing refund flow).

Stock is taken when the payment arrives, as for staff orders today; nothing is held while the
customer pays. An unpaid shop order is cancelled when its payment link expires (24 hours,
`_LINK_EXPIRE_SECONDS`), so abandoned checkouts don't pile up in Orders; the cart stays, so the
customer can order again. Staff-made orders keep today's behaviour (`expire_deal_link` leaves them
waiting for payment).

### 7. Cash on delivery

- "Place order" creates the order unpaid (method cash, no advance), marked COD, with a
  confirm-by time 2 hours ahead.
- The chat (the customer's WhatsApp number, never the delivery phone, which is only for the
  courier) gets "Confirm your cash on delivery order #1042, ₹1,139?" with Confirm and Cancel
  buttons (payload like bookings' `bk_yes:<id>`, handled beside it in `routes/webhook.py` ~358).
  If the customer's last message is over 24 hours old, a utility template is used instead
  (to be submitted to Meta early).
- Confirm → the order is confirmed and stock is taken now (not when cash is collected, or the last
  piece could sell twice), then the order-confirmed message. Cancel → the order is cancelled.
- Not confirmed in 2 hours → a scheduler job cancels it and tells the customer, with a way back to
  the shop.
- The invoice goes when the cash is recorded on delivery (existing "take payment").

### 8. After the order

Prepaid: the existing invoice-as-receipt in the chat, plus a "View order" link button to the bill
page. COD: the confirmed message with "View order". Shipped and delivered messages work as today.
"My orders" (button or typed): the last 3 orders with number, items, status and amount, and a
"View order" button for the latest.

### 9. "View this product" in the AI chat

When the AI's reply is about one catalogue product and the shop is on, the reply carries the
customer's personal link to that product; the existing link-to-button step (`choices.py`) sends it
as a "View product" button. This touches the AI reply path: check
`docs/whatsapp-master-prompt.md` before changing prompt text.

### 10. Dashboard: "Online shop" page (D01 + D03, cut down)

Switch on/off. Banner or logo. Categories shown as filters (from the items' categories), and their order. Return policy text.
Delivery: flat charge, free above amount, "arrives in N–M days". COD: on/off, extra charge,
maximum order value. The shop link and a printable counter QR (reuse `/q/[code]`). Saved with one
Save button. The Catalogue item form gains the category field.

### 11. Meta

Nothing for the shop page or products. Submit early: the COD-confirm utility template, and an
order-confirmed template if the existing approved order templates don't fit.

## Data (names are the builder's)

- No new product column: category is `attributes.category`; size and colour prices are
  `catalog_item_variants.price_paise` (both exist today).
- Shop links: token, tenant, customer, created, expires, last opened.
- Carts: tenant, customer (one each), lines (item, size/colour, qty), updated.
- Saved addresses: tenant, customer, name, phone, address lines, city, state, pincode, last used.
- On orders: the address copy, COD flag, COD confirm-by and confirmed-at; charges as bill lines.
- Shop settings: one `online_shop` app setting.
- All new tables: RLS on, tenant-scoped, read and written by the backend only. Next migration
  number after 361.

## Testing

Backend (`python -m pytest`): charge maths (flat, free above, COD charge, COD limit); token
lookup, expiry and cross-shop isolation; order creation from the shop, prepaid and COD; double
press makes one order; COD confirm, cancel and 2-hour timeout; an unpaid shop order cancelled
when its link expires, a staff order left as it is; a shop order through the existing
`payment_link.paid` webhook test; stock re-check. Frontend: typecheck and lint. UI QA as the UI
test tenant at phone width, backend via `bash scripts/dev-backend.sh` (safe mode).

## Left to the builder

Pincode → city/state source (a bundled India pincode list is preferred; typing must always work if
lookup fails). Exact table and column names. Image sizes for 4G (use storage resizing if
available). Where "Online shop" sits in the dashboard menu. Rate limits on the public routes
(slowapi is already in `main.py`).

## Decisions log

- 1 Dec: our own shop page, not Meta's catalogue.
- 2 Dec: first shop is a new clothing shop shipping by courier anywhere in India; COD on; Razorpay's
  payment page (not the pop-up); welcome has three reply buttons, View catalogue then Open shop.
