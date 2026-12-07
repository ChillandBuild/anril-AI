import { useCallback, useMemo, useSyncExternalStore } from "react";
import useSWR, { useSWRConfig } from "swr";
import { ShopApiError, getCart, putCartLine, shopGone, type CartLine, type CartView, type OrderState } from "@/lib/shopApi";

// The customer's cart lives on the server (GET /cart). Changes show at once (optimistic) and the
// server's answer then replaces them: it may cap the quantity at what is left, and it owns the money.

export type LineDraft = Pick<CartLine, "name" | "photo_url" | "label" | "unit_price_paise">;

const same = (l: CartLine, itemId: string, variantId: string | null) =>
  l.item_id === itemId && (l.variant_id || null) === (variantId || null);

export function findLine(view: CartView | undefined, itemId: string, variantId: string | null): CartLine | undefined {
  return view?.lines.find((l) => same(l, itemId, variantId));
}

/** Units in the cart (a count, not money). */
export function cartCount(view: CartView | undefined): number {
  return (view?.lines ?? []).reduce((n, l) => n + l.qty, 0);
}

/** The cart with one line's quantity changed (0 removes it). A new line needs its draft to be shown. */
export function withLine(view: CartView, itemId: string, variantId: string | null, qty: number, draft?: LineDraft): CartView {
  const exists = view.lines.some((l) => same(l, itemId, variantId));
  let lines: CartLine[];
  if (qty <= 0) lines = view.lines.filter((l) => !same(l, itemId, variantId));
  else if (exists) lines = view.lines.map((l) => (same(l, itemId, variantId) ? { ...l, qty } : l));
  else if (draft) lines = [...view.lines, { ...draft, item_id: itemId, variant_id: variantId || null, qty, short: false }];
  else return view;
  return { ...view, lines };
}

export interface LineSetterDeps {
  read: () => CartView | undefined;
  write: (view: CartView) => void;
  put: (itemId: string, variantId: string | null, qty: number) => Promise<CartView>;
  /** Called after a refused change is undone, to re-read the cart. */
  revalidate?: () => void;
}

export type SetLine = (itemId: string, variantId: string | null, qty: number, draft?: LineDraft) => Promise<CartView>;

/** Optimistic write, then the server's value. Only the latest tap's answer is kept, so quick taps never jump back. */
export function makeLineSetter(deps: LineSetterDeps): SetLine {
  let seq = 0;
  return async (itemId, variantId, qty, draft) => {
    const mine = ++seq;
    const before = deps.read();
    if (before) deps.write(withLine(before, itemId, variantId, qty, draft));
    try {
      const server = await deps.put(itemId, variantId, qty);
      if (mine === seq) deps.write(server);
      return server;
    } catch (err) {
      if (mine === seq) {
        if (before) deps.write(before);
        deps.revalidate?.();
      }
      throw err;
    }
  };
}

// ─── placing an order ───

/** The server's words when a first press is still making the order (shop_orders.IN_PROGRESS). */
const IN_PROGRESS = "Your order is still being placed. Please wait a moment and try again.";

/** After POST /orders fails: "retry" = resend with the SAME client_ref (the answer was lost or the order is
 * still being made; the server may already have emptied the cart), "gone" = expired link / closed shop,
 * "show" = a sentence the customer can act on (short stock, COD not allowed, a bad address). */
export function placeFailureAction(err: unknown): "retry" | "gone" | "show" {
  if (!(err instanceof ShopApiError)) return "retry";
  if (shopGone(err)) return "gone";
  const f = err.failure;
  if (f.kind === "network") return "retry";
  if (f.kind === "conflict" && f.message === IN_PROGRESS) return "retry";
  return "show";
}

// ─── an online order waiting for payment ───
// Kept in sessionStorage per shop link so a customer who left for the payment page and came back (the
// server has already emptied the cart) can still pay. Every storage access may throw (blocked storage).

export interface PendingPay {
  bill_token: string;
  pay_url: string;
  total_paise: number;
  at: number;
}

const PENDING_TTL_MS = 24 * 3600_000; // the pay link expires after 24 h (_LINK_EXPIRE_SECONDS)
const pendingKey = (token: string) => `anril-shop-pending:${token}`;

export function parsePending(raw: string | null, now: number): PendingPay | null {
  if (!raw) return null;
  try {
    const p = JSON.parse(raw) as Partial<PendingPay>;
    if (typeof p.bill_token !== "string" || typeof p.pay_url !== "string" || !/^https:\/\//.test(p.pay_url)
      || typeof p.total_paise !== "number" || typeof p.at !== "number") return null;
    if (now - p.at > PENDING_TTL_MS || p.at > now + 60_000) return null;
    return { bill_token: p.bill_token, pay_url: p.pay_url, total_paise: p.total_paise, at: p.at };
  } catch {
    return null;
  }
}

/** The order page clears the waiting order once it is settled one way or the other. */
export const pendingDone = (state: OrderState) => state === "paid" || state === "cancelled";

export function readPending(token: string): PendingPay | null {
  try {
    return parsePending(sessionStorage.getItem(pendingKey(token)), Date.now());
  } catch {
    return null;
  }
}

export function savePending(token: string, p: PendingPay): void {
  try {
    sessionStorage.setItem(pendingKey(token), JSON.stringify(p));
  } catch {
    // storage blocked: the customer can still pay from WhatsApp
  }
}

export function clearPending(token: string): void {
  try {
    sessionStorage.removeItem(pendingKey(token));
  } catch {
    // storage blocked
  }
}

// ─── the hook ───

export const cartKey = (token: string) => `shop-cart:${token}`;

// One setter per cart, shared by every component on the page (cart bar, cards, product page).
const setters = new Map<string, SetLine>();
const inFlight = new Map<string, number>();
const listeners = new Set<() => void>();

function bump(key: string, by: number) {
  inFlight.set(key, Math.max((inFlight.get(key) ?? 0) + by, 0));
  listeners.forEach((fn) => fn());
}

function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

export function useCart(token: string) {
  const key = cartKey(token);
  const { cache, mutate } = useSWRConfig();
  const swr = useSWR<CartView, ShopApiError>(token ? key : null, () => getCart(token), {
    shouldRetryOnError: (err) => !shopGone(err),
  });

  const setter = useMemo(() => {
    let s = setters.get(key);
    if (!s) {
      s = makeLineSetter({
        read: () => cache.get(key)?.data as CartView | undefined,
        write: (view) => { void mutate(key, view, { revalidate: false }); },
        put: (itemId, variantId, qty) => putCartLine(token, itemId, variantId, qty),
        revalidate: () => { void mutate(key); },
      });
      setters.set(key, s);
    }
    return s;
  }, [key, cache, mutate, token]);

  const setLine = useCallback<SetLine>(async (...args) => {
    bump(key, 1);
    try {
      return await setter(...args);
    } finally {
      bump(key, -1);
    }
  }, [key, setter]);

  /** True while a change is on its way: the money shown is from before it. */
  const saving = useSyncExternalStore(subscribe, () => (inFlight.get(key) ?? 0) > 0, () => false);

  return { cart: swr.data, error: swr.error, isLoading: swr.isLoading, setLine, saving, reload: swr.mutate };
}
