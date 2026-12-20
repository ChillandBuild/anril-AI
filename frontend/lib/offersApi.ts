import { apiFetch } from "@/lib/api";

/** Catalogue > Offers: sales and coupon codes (backend routes/catalog.py /sales, routes/coupons.py). */

export type SaleClash = { item_id: string; name: string; batch_pct: number };
export interface Sale {
  id: string;
  name: string;
  pct: number;
  item_ids: string[];
  starts_at: string;
  ends_at: string;
  enabled: boolean;
  live: boolean;
  clashes: SaleClash[];
}
export type SaleBody = Pick<Sale, "name" | "pct" | "item_ids" | "starts_at" | "ends_at" | "enabled">;

export interface Coupon {
  id: string;
  code: string;
  kind: "pct" | "flat";
  /** % for pct, paise for flat. */
  value: number;
  min_order_paise: number;
  max_uses: number | null;
  once_per_customer: boolean;
  /** null = every item. */
  item_ids: string[] | null;
  starts_at: string;
  ends_at: string;
  enabled: boolean;
  uses: number;
  sent: number;
  live: boolean;
}
export type CouponBody = Omit<Coupon, "id" | "uses" | "sent" | "live">;

const json = (body: unknown) => ({ body: JSON.stringify(body) });

export const offersApi = {
  sales: () => apiFetch<{ sales: Sale[] }>("/api/v1/catalog/sales").then((r) => r.sales),
  saveSale: (body: SaleBody, id?: string) =>
    apiFetch<{ sale: Sale; clashes: SaleClash[] }>(id ? `/api/v1/catalog/sales/${id}` : "/api/v1/catalog/sales",
      { method: id ? "PATCH" : "POST", ...json(body) }),
  deleteSale: (id: string) => apiFetch<{ ok: boolean }>(`/api/v1/catalog/sales/${id}`, { method: "DELETE" }),
  coupons: () => apiFetch<{ coupons: Coupon[] }>("/api/v1/coupons").then((r) => r.coupons),
  saveCoupon: (body: CouponBody, id?: string) =>
    apiFetch<{ coupon: Coupon }>(id ? `/api/v1/coupons/${id}` : "/api/v1/coupons", { method: id ? "PATCH" : "POST", ...json(body) }),
  deleteCoupon: (id: string) => apiFetch<{ ok: boolean }>(`/api/v1/coupons/${id}`, { method: "DELETE" }),
};
