import type { OrderDetail } from "@/lib/api";
import { showsStage } from "./orderStages";

export type Step = { key: string; label: string; at: string | null; done: boolean };

export function stepsFor(o: OrderDetail): Step[] {
  const paidOrAdvance = o.payment === "paid" || o.payment === "advance";
  if (o.handover === "taken") {
    return [
      { key: "billed", label: "Billed", at: o.created_at, done: true },
      { key: "paid", label: o.payment === "paid" ? "Paid" : "Payment", at: o.won_at, done: o.payment === "paid" },
      { key: "taken", label: "Taken in store", at: o.delivered_at, done: true },
    ];
  }
  // The order's own stage name; before work starts, the first stage's.
  const working: Step = {
    key: "working", label: o.work_stage?.name || o.settings?.working_label || "Working on it", at: null,
    done: ["working", "ready", "shipped", "delivered"].includes(o.delivery),
  };
  if (o.handover === "courier") {
    return [
      { key: "ordered", label: "Ordered", at: o.created_at, done: true },
      ...(showsStage("courier", o.work_stage) ? [working] : []),
      { key: "ready", label: "Packed", at: o.ready_at, done: ["ready", "shipped", "delivered"].includes(o.delivery) },
      { key: "shipped", label: "Shipped", at: o.shipped_at, done: ["shipped", "delivered"].includes(o.delivery) },
      { key: "delivered", label: "Delivered", at: o.delivered_at, done: o.delivery === "delivered" },
    ];
  }
  const steps: Step[] = [
    { key: "ordered", label: paidOrAdvance && o.payment === "advance" ? "Advance paid" : "Ordered", at: o.created_at, done: true },
    working,
    { key: "ready", label: "Ready", at: o.ready_at, done: ["ready", "delivered"].includes(o.delivery) },
  ];
  // Only an order that took an advance has a separate "balance" moment.
  if (o.payments.some((p) => p.kind === "advance")) {
    const paid = o.payment === "paid";
    steps.push({
      key: "balance",
      label: "Balance paid",
      at: paid ? o.payments[o.payments.length - 1]?.paid_at ?? null : null,
      done: paid,
    });
  }
  steps.push({ key: "delivered", label: "Picked up", at: o.delivered_at, done: o.delivery === "delivered" });
  return steps;
}
