import useSWR from "swr";

// The customer's WhatsApp shop (no sign-in; the token in the link is the only key).
// Backend: app/routes/shop_public.py. Money is always the server's number; the browser only formats it.

const API_URL = process.env.NEXT_PUBLIC_API_URL || "https://aira-ai-5tfr.onrender.com";
const BASE = `${API_URL}/api/v1/public/shop`;

// ─── shapes (from shop_public.py, shop_catalog.py, shop_cart.py, shop_orders.py, shop_pricing.py) ───

export interface ShopHeader {
  shop_name: string;
  banner_url: string | null;
  categories: string[];
  return_policy: string | null;
  delivery_line: string;
  trust: { city: string; customer_first_name: string };
  whatsapp: string | null;
}

export interface ProductCardData {
  id: string;
  name: string;
  /** The lowest price across its sizes and colours. */
  price_paise: number;
  /** On offer (a sale or a batch % off): the price before it, struck out. */
  was_paise?: number | null;
  /** On sale: when the sale ends ("Ends Mon 2 Nov"). */
  sale_ends_at?: string | null;
  /** Set only when stock is low ("Only N left"). */
  left: number | null;
  sold_out: boolean;
  photo_url: string | null;
}

export interface ProductPage {
  items: ProductCardData[];
  next_offset: number | null;
}

export interface ProductOption {
  variant_id: string;
  size: string | null;
  colour: string | null;
  price_paise: number;
  was_paise?: number | null;
  /** Units left; null when stock is not tracked (always available). */
  available: number | null;
  /** "Only N left": set only when stock is low (same rule as the list card). */
  left: number | null;
}

export interface ProductDetail {
  id: string;
  name: string;
  description: string | null;
  photos: string[];
  price_paise: number;
  was_paise?: number | null;
  sale_ends_at?: string | null;
  gst_rate: number;
  options: ProductOption[];
  /** For a product without sizes/colours: units left, null when untracked. */
  available: number | null;
  /** For a product without sizes/colours: "Only N left" when low, else null. */
  left: number | null;
}

export interface CartLine {
  item_id: string;
  variant_id: string | null;
  name: string;
  photo_url: string | null;
  /** "L / Red", or "" when the product has no sizes. */
  label: string;
  unit_price_paise: number;
  was_paise?: number | null;
  sale_ends_at?: string | null;
  qty: number;
  /** More in the cart than is left. */
  short: boolean;
}

export interface CartView {
  lines: CartLine[];
  items_paise: number;
  delivery_paise: number;
  cod_paise: number;
  total_paise: number;
  cod_allowed: boolean;
  charge_gst_rate: number;
}

/** The cart priced exactly as the bill will be (total_paise is what the customer pays). */
export interface Quote extends CartView {
  gst_paise: number;
  /** The business can take online payments (Razorpay set up). False: checkout shows cash on delivery only. */
  online_allowed: boolean;
  /** The code sent with the quote: whether it works, how much it takes off and, if not, why not. */
  coupon?: { code: string; ok: boolean; discount_paise: number; message: string };
}

export interface SavedAddress {
  id: string;
  name: string | null;
  city: string | null;
  pincode: string | null;
}

export interface NewAddress {
  name: string;
  phone: string;
  line1: string;
  line2: string;
  city: string;
  state: string;
  pincode: string;
}

export type PaymentChoice = "online" | "cod";

export interface OrderBody {
  client_ref: string;
  payment: PaymentChoice;
  address: { saved_id: string } | NewAddress;
  /** A coupon code (Offers). The server checks it again and refuses the order if it no longer works. */
  code?: string;
}

export interface PlacedOrder {
  bill_token: string;
  pay_url: string | null;
  payment: PaymentChoice;
}

/** cod_call_confirm: no WhatsApp Confirm could reach them, so the shop will call to confirm. */
export type OrderState = "paid" | "waiting" | "cod_waiting_confirm" | "cod_call_confirm" | "cod_confirmed" | "cancelled";

export interface OrderStatus {
  number: string;
  items: { name: string; qty: number }[];
  total_paise: number;
  payment: PaymentChoice;
  state: OrderState;
  /** A cash on delivery order that can still be paid online (before it ships, when the shop takes online payments). */
  can_pay_online: boolean;
  /** What paying online costs: the total without the cash on delivery charge. */
  pay_online_paise: number | null;
}

// ─── errors ───

export type ShopFailure =
  | { kind: "expired" }
  | { kind: "closed" }
  | { kind: "missing"; message: string }
  | { kind: "conflict"; message: string }
  | { kind: "invalid"; message: string }
  | { kind: "network"; message: string };

const RETRY = "Something went wrong. Please try again.";
const OFFLINE = "Couldn't reach the shop. Check your internet and try again.";
const EXPIRED_DETAIL = "This link has expired";

export class ShopApiError extends Error {
  readonly failure: ShopFailure;
  constructor(failure: ShopFailure) {
    super("message" in failure ? failure.message : failure.kind);
    this.name = "ShopApiError";
    this.failure = failure;
  }
}

function failureFor(status: number, detail: unknown): ShopFailure {
  const text = typeof detail === "string" ? detail : "";
  // A 404 is an expired link only when the server says so: a product or order that is gone answers 404 too.
  if (status === 404) return text === EXPIRED_DETAIL ? { kind: "expired" } : { kind: "missing", message: text || "Not found" };
  if (status === 410) return { kind: "closed" };
  if (status === 409) return { kind: "conflict", message: text || RETRY };
  if (status === 422) return { kind: "invalid", message: RETRY };
  return { kind: "network", message: RETRY };
}

/** "expired" / "closed" when this error means the whole shop can't be used, else null. */
export function shopGone(err: unknown): "expired" | "closed" | null {
  if (!(err instanceof ShopApiError)) return null;
  const k = err.failure.kind;
  return k === "expired" || k === "closed" ? k : null;
}

/** A sentence to show for any failed call. */
export function failureMessage(err: unknown): string {
  if (err instanceof ShopApiError) {
    const f = err.failure;
    if (f.kind === "expired") return "This link has expired. Go back to WhatsApp and tap View catalogue.";
    if (f.kind === "closed") return "The shop is closed right now.";
    return f.message;
  }
  return RETRY;
}

async function call<T>(path: string, init?: { method: string; body?: unknown }): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}/${path}`, init ? {
      method: init.method,
      headers: init.body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
    } : undefined);
  } catch {
    throw new ShopApiError({ kind: "network", message: OFFLINE });
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new ShopApiError(failureFor(res.status, body?.detail));
  }
  return res.json() as Promise<T>;
}

const seg = encodeURIComponent;

// ─── fetchers ───

export const getShop = (token: string) => call<ShopHeader>(seg(token));

export function listProducts(token: string, opts: { q?: string; category?: string | null; offset?: number }) {
  const qs = new URLSearchParams();
  if (opts.q) qs.set("q", opts.q);
  if (opts.category) qs.set("category", opts.category);
  if (opts.offset) qs.set("offset", String(opts.offset));
  const tail = qs.toString();
  return call<ProductPage>(`${seg(token)}/products${tail ? `?${tail}` : ""}`);
}

export const getProduct = (token: string, itemId: string) =>
  call<ProductDetail>(`${seg(token)}/products/${seg(itemId)}`);

export const joinWaitlist = (token: string, itemId: string, variantId: string | null) =>
  call<{ ok: boolean }>(`${seg(token)}/waitlist`, { method: "POST", body: { item_id: itemId, variant_id: variantId } });

export const getCart = (token: string) => call<CartView>(`${seg(token)}/cart`);

export const putCartLine = (token: string, itemId: string, variantId: string | null, qty: number) =>
  call<CartView>(`${seg(token)}/cart/lines`, { method: "PUT", body: { item_id: itemId, variant_id: variantId, qty } });

export const getAddresses = (token: string) =>
  call<{ addresses: SavedAddress[] }>(`${seg(token)}/addresses`).then((r) => r.addresses);

export const lookupPincode = (token: string, pin: string) =>
  call<{ city: string | null; state: string | null }>(`${seg(token)}/pincode/${seg(pin)}`);

export const getQuote = (token: string, payment: PaymentChoice, code?: string) =>
  call<Quote>(`${seg(token)}/quote`, { method: "POST", body: code ? { payment, code } : { payment } });

export const placeOrder = (token: string, body: OrderBody) =>
  call<PlacedOrder>(`${seg(token)}/orders`, { method: "POST", body });

export const getOrder = (token: string, billToken: string) =>
  call<OrderStatus>(`${seg(token)}/orders/${seg(billToken)}`);

/** A cash on delivery customer chooses to pay online now: returns the Razorpay link to open. */
export const payOrderOnline = (token: string, billToken: string) =>
  call<{ pay_url: string }>(`${seg(token)}/orders/${seg(billToken)}/pay-online`, { method: "POST" });

// ─── shared SWR ───

export const shopKey = (token: string) => `shop:${token}`;

/** The shop header (name, categories, delivery line, WhatsApp number). One fetch shared by the layout and pages. */
export function useShop(token: string) {
  return useSWR<ShopHeader, ShopApiError>(token ? shopKey(token) : null, () => getShop(token), {
    revalidateOnFocus: false,
    shouldRetryOnError: (err) => !shopGone(err),
  });
}

// ─── formatting ───

/** Same as the bill (deals._rupees): whole rupees when exact, else two decimals. */
export function rupees(paise: number): string {
  const whole = paise % 100 === 0;
  return "₹" + (paise / 100).toLocaleString("en-IN", {
    minimumFractionDigits: whole ? 0 : 2, maximumFractionDigits: whole ? 0 : 2,
  });
}

const IST_DAY = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", weekday: "short", day: "numeric", month: "short" });

/** "Ends Mon 2 Nov" (India time, as the chat says it), or null when not on sale. */
export function endsWords(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const p = Object.fromEntries(IST_DAY.formatToParts(new Date(iso)).map((x) => [x.type, x.value]));
  return `Ends ${p.weekday} ${p.day} ${p.month}`;
}

const codeKey = (token: string) => `shop-code:${token}`;

/** The coupon code kept for this shop link (an offer link's ?code=, or one typed at checkout). */
export function savedCode(token: string): string {
  try { return localStorage.getItem(codeKey(token)) ?? ""; } catch { return ""; }
}

export function saveCode(token: string, code: string): void {
  const clean = code.replace(/\s/g, "").toUpperCase().slice(0, 20);
  try {
    if (clean) localStorage.setItem(codeKey(token), clean);
    else localStorage.removeItem(codeKey(token));
  } catch { /* private mode: the code just isn't kept */ }
}

/** One key per checkout attempt, so a double tap or a retry makes one order. */
export function newClientRef(): string {
  const c = globalThis.crypto;
  if (c?.randomUUID) return c.randomUUID().replace(/-/g, "");
  const bytes = new Uint8Array(16);
  c.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export interface ChargeRow { label: string; value: string }

/** The bill's rows from a server quote. The total is the server's; GST is a row only when it was added on top. */
export function chargeRows(q: Quote): { rows: ChargeRow[]; total: string; gstNote: string | null } {
  const rows: ChargeRow[] = [
    { label: "Items", value: rupees(q.items_paise) },
    { label: "Delivery", value: q.delivery_paise ? rupees(q.delivery_paise) : "Free" },
  ];
  if (q.cod_paise) rows.push({ label: "Cash on delivery charge", value: rupees(q.cod_paise) });
  const off = q.coupon?.ok ? q.coupon.discount_paise : 0;
  if (off) rows.push({ label: `Code ${q.coupon!.code}`, value: `−${rupees(off)}` });
  const insidePrices = q.items_paise + q.delivery_paise + q.cod_paise - off === q.total_paise;
  let gstNote: string | null = null;
  if (q.gst_paise > 0) {
    if (insidePrices) gstNote = `Includes GST ${rupees(q.gst_paise)}`;
    else rows.push({ label: "GST", value: rupees(q.gst_paise) });
  }
  return { rows, total: rupees(q.total_paise), gstNote };
}
