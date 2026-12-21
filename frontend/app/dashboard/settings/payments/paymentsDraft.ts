import type { AdvanceOptions } from "@/lib/myBusinessApi";

/** True when the two sets of switches differ (either may be missing, which counts as "nothing to compare"). */
export function optionsChanged(saved: AdvanceOptions | null, draft: AdvanceOptions | null): boolean {
  if (!saved || !draft) return false;
  return saved.staff_can_change !== draft.staff_can_change || saved.ai_pay_full !== draft.ai_pay_full;
}

/** True when the balance-reminder switch was flipped (null = could not be read, so nothing to save). */
export function remindersChanged(saved: boolean | null, draft: boolean | null): boolean {
  return saved != null && draft != null && saved !== draft;
}

/** "Cancel unpaid orders after N days": the choices (Off is null). */
export const CANCEL_DAY_CHOICES: number[] = Array.from({ length: 28 }, (_, i) => i + 3);

/** True when the cancel setting was changed (undefined = could not be read, so nothing to save). */
export function cancelChanged(saved: number | null | undefined, draft: number | null | undefined): boolean {
  return saved !== undefined && draft !== undefined && saved !== draft;
}

/** What the cancel setting does, in the shop's words. */
export function cancelLine(days: number | null): string {
  return days == null
    ? "Off: unpaid orders stay open until you cancel them."
    : `On day ${days} after the pay link, an order with nothing paid is cancelled and the customer is told. ` +
        "Orders that are part-paid or ready are never cancelled: you get a bell instead.";
}
