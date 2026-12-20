/** A coupon picked in a Reach broadcast (docs/plans/offers.md D6): its code and each person's offer link fill
 *  template blanks. The reserved names match services/coupons.py COUPON_CODE / OFFER_LINK. */

export const COUPON_BLANKS = [
  { value: "@coupon_code", label: "Coupon code" },
  { value: "@offer_link", label: "Offer link" },
] as const;
const KEYS = new Set<string>(COUPON_BLANKS.map((b) => b.value));

export const isCouponBlank = (v: string | undefined) => !!v && KEYS.has(v);

/** A group has no file columns: only the coupon blanks go (the rest use the usual name / "Customer" rule). */
export function mappingToSend(mapping: string[], isGroup: boolean): string[] {
  if (!isGroup) return mapping;
  const out = mapping.map((v) => (isCouponBlank(v) ? v : ""));
  return out.some(Boolean) ? out : [];
}

export const withoutCouponBlanks = (mapping: string[]) => mapping.map((v) => (isCouponBlank(v) ? "" : v));

/** Same words as services/coupons.py check_mapping. A picked code no blank uses would be recorded as sent
 *  (and reminded about later) without being in the message. */
export function couponProblem(mapping: string[], couponId: string): string | null {
  const used = mapping.some(isCouponBlank);
  if (!couponId && used) return "Pick a coupon for the Coupon code and Offer link blanks";
  if (couponId && !used) return "Put the code in the message: use Coupon code or Offer link for a blank, or pick No coupon";
  return null;
}

export function blankLabel(v: string): string {
  return COUPON_BLANKS.find((b) => b.value === v)?.label ?? v;
}

/** Codes a broadcast may send: switched on and not ended (a later start is fine for a scheduled send). */
export function sendableCoupons<T extends { enabled: boolean; ends_at: string }>(coupons: T[], now = new Date()): T[] {
  return coupons.filter((c) => c.enabled && new Date(c.ends_at) > now);
}
