/**
 * New bill: the line shown when the customer already owes on an order.
 * v9.2 P77: with exactly one unpaid order its whole balance can be added to this bill as a separate
 * "Previous balance" line. It is paid on the OLD order (no new sale, no GST, no stock), so it stays
 * outside computeBill and is only added to what they pay now.
 */
import { rupees } from "../orders/orderUi";

export type PreviousBalance = { orderId: string; label: string; paise: number };

export function unpaidHintText(count: number): string {
  return `${count} unpaid ${count === 1 ? "order" : "orders"}`;
}

/** "1 unpaid order · Balance ₹6,300" (the action "Add to this bill" follows); "2 unpaid orders" (then "Open them"). */
export function unpaidHintLine(count: number, balancePaise: number | null | undefined): string {
  const head = unpaidHintText(count);
  return count === 1 && balancePaise ? `${head} · Balance ${rupees(balancePaise)}` : head;
}

/** The hint's action: one order with a known balance can be added, otherwise the orders are opened. */
export function unpaidHintAction(count: number, balancePaise: number | null | undefined): "add" | "open" {
  return count === 1 && (balancePaise ?? 0) > 0 ? "add" : "open";
}

/** "Previous balance · order D-1038 ₹6,300" */
export function previousBalanceText(previous: Pick<PreviousBalance, "label" | "paise">): string {
  return `Previous balance · order ${previous.label} ${rupees(previous.paise)}`;
}

/** The saved bill's old balance was not taken: the reason to show (done screen, waiting-bill toast), else null. */
export function previousBalanceProblem(previous: { status: string; reason?: string } | null | undefined): string | null {
  if (!previous || previous.status !== "failed") return null;
  return previous.reason || "The old balance wasn't recorded. Open that order and check it.";
}

/** The server refused the bill because of the added old balance (changed, paid, cancelled or a quote). */
export function isPreviousBalanceRefusal(message: string): boolean {
  return /^The balance of .+ is now |already paid|is cancelled|is still a quote|isn't this customer's/.test(message);
}

/** What they pay now: the bill's own total plus an added previous balance (never part of the bill's GST). */
export function billPayTotal(billTotalPaise: number, previous: { paise: number } | null): number {
  return billTotalPaise + (previous ? previous.paise : 0);
}
