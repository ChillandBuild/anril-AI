import type { Coupon, CouponBody, Sale, SaleBody } from "@/lib/offersApi";
import { formatPaise } from "../money";
import { fromLocalInput, toLocalInput } from "../../sms/helpers";

/** Catalogue > Offers forms (docs/plans/offers.md E). Rules and words match services/sales.py and coupons.py. */

export interface SaleDraft { name: string; pct: string; items: string[]; starts: string; ends: string; enabled: boolean }
export interface CouponDraft {
  code: string; kind: "pct" | "flat"; value: string; minOrder: string; maxUses: string; oncePerCustomer: boolean;
  /** Empty = every item. */
  items: string[]; starts: string; ends: string; enabled: boolean;
}

export { toLocalInput };
const toIso = (local: string) => fromLocalInput(local) ?? "";  // only called once timesProblem passed
const whole = (s: string) => (/^\d+$/.test(s.trim()) ? Number(s) : null);

function soon(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() + days);
  d.setHours(days ? 23 : d.getHours(), days ? 59 : 0, 0, 0);
  return toLocalInput(d.toISOString());
}

function timesProblem(starts: string, ends: string): string | null {
  if (!starts || !ends) return "Pick a start and an end";
  return new Date(ends) <= new Date(starts) ? "The end must be after the start" : null;
}

export function newSaleDraft(): SaleDraft {
  return { name: "", pct: "10", items: [], starts: soon(0), ends: soon(7), enabled: true };
}

export function saleDraftFrom(s: Sale): SaleDraft {
  return { name: s.name, pct: String(s.pct), items: s.item_ids, starts: toLocalInput(s.starts_at),
    ends: toLocalInput(s.ends_at), enabled: s.enabled };
}

export function firstSaleProblem(d: SaleDraft): string | null {
  const name = d.name.trim();
  if (!name || name.length > 60) return "Give the sale a name (up to 60 letters)";
  const pct = whole(d.pct);
  if (pct === null || pct < 1 || pct > 90) return "Pick a % from 1 to 90";
  if (!d.items.length) return "Pick at least one item";
  return timesProblem(d.starts, d.ends);
}

export function saleBody(d: SaleDraft): SaleBody {
  return { name: d.name.trim(), pct: Number(d.pct), item_ids: d.items, starts_at: toIso(d.starts), ends_at: toIso(d.ends),
    enabled: d.enabled };
}

export function newCouponDraft(): CouponDraft {
  return { code: "", kind: "pct", value: "10", minOrder: "", maxUses: "", oncePerCustomer: true, items: [],
    starts: soon(0), ends: soon(7), enabled: true };
}

export function couponDraftFrom(c: Coupon): CouponDraft {
  return { code: c.code, kind: c.kind, value: String(c.kind === "flat" ? Math.round(c.value / 100) : c.value),
    minOrder: c.min_order_paise ? String(Math.round(c.min_order_paise / 100)) : "",
    maxUses: c.max_uses ? String(c.max_uses) : "", oncePerCustomer: c.once_per_customer, items: c.item_ids ?? [],
    starts: toLocalInput(c.starts_at), ends: toLocalInput(c.ends_at), enabled: c.enabled };
}

export function firstCouponProblem(d: CouponDraft): string | null {
  if (!/^[A-Z0-9]{3,20}$/.test(d.code.replace(/\s/g, "").toUpperCase())) return "A code is 3 to 20 letters or numbers (no spaces)";
  const value = whole(d.value);
  if (d.kind === "pct" && (value === null || value < 1 || value > 90)) return "Pick a % from 1 to 90";
  if (d.kind === "flat" && !value) return "Pick how many rupees off";
  if (d.minOrder.trim() && whole(d.minOrder) === null) return "The minimum order can't be below ₹0";
  if (d.maxUses.trim() && !whole(d.maxUses)) return "Uses must be 1 or more, or left empty";
  return timesProblem(d.starts, d.ends);
}

export function couponBody(d: CouponDraft): CouponBody {
  const value = Number(d.value);
  return {
    code: d.code.replace(/\s/g, "").toUpperCase(), kind: d.kind, value: d.kind === "flat" ? value * 100 : value,
    min_order_paise: (whole(d.minOrder) ?? 0) * 100, max_uses: whole(d.maxUses) || null,
    once_per_customer: d.oncePerCustomer, item_ids: d.items.length ? d.items : null,
    starts_at: toIso(d.starts), ends_at: toIso(d.ends), enabled: d.enabled,
  };
}

/** One line: what a code gives and its rules. */
export function couponWords(c: Coupon): string {
  const parts = [c.kind === "flat" ? `${formatPaise(c.value)} off` : `${c.value}% off`];
  if (c.min_order_paise) parts.push(`orders of ${formatPaise(c.min_order_paise)}+`);
  if (c.item_ids?.length) parts.push(`${c.item_ids.length} ${c.item_ids.length === 1 ? "item" : "items"}`);
  if (c.once_per_customer) parts.push("once per customer");
  parts.push(c.max_uses ? `${c.uses} of ${c.max_uses} used` : `${c.uses} used`);
  return parts.join(" · ");
}
