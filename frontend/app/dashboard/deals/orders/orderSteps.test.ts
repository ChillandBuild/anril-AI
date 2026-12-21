import { describe, expect, it } from "vitest";
import type { OrderDetail } from "@/lib/api";
import { stepsFor } from "./orderSteps";

function order(over: Record<string, unknown>): OrderDetail {
  return {
    handover: "pickup", payment: "advance", delivery: "new", created_at: "2026-11-10T09:00:00Z",
    won_at: null, ready_at: null, shipped_at: null, delivered_at: null, settings: null, payments: [], ...over,
  } as unknown as OrderDetail;
}
const pay = (kind: string, paid_at: string) => ({ kind, paid_at });

describe("stepsFor", () => {
  it("advance order shows 5 steps", () => {
    const s = stepsFor(order({ payments: [pay("advance", "2026-11-10T10:00:00Z")] }));
    expect(s.map((x) => x.key)).toEqual(["ordered", "working", "ready", "balance", "delivered"]);
    expect(s[3].done).toBe(false);
  });
  it("advance then paid marks balance done with last payment date", () => {
    const s = stepsFor(order({
      payment: "paid",
      payments: [pay("advance", "2026-11-10T10:00:00Z"), pay("balance", "2026-11-18T10:00:00Z")],
    }));
    const b = s.find((x) => x.key === "balance")!;
    expect(b.done).toBe(true);
    expect(b.at).toBe("2026-11-18T10:00:00Z");
  });
  it("paid in full upfront has no balance step", () => {
    const s = stepsFor(order({ payment: "paid", payments: [pay("full", "2026-11-10T10:00:00Z")] }));
    expect(s.map((x) => x.key)).toEqual(["ordered", "working", "ready", "delivered"]);
  });
  it("courier path unchanged", () => {
    const s = stepsFor(order({ handover: "courier", payments: [pay("advance", "2026-11-10T10:00:00Z")] }));
    expect(s.map((x) => x.key)).toEqual(["ordered", "ready", "shipped", "delivered"]);
  });
  it("the working step carries the order's own stage, on a courier order too when there are stages", () => {
    const work_stage = { name: "Trial", position: 2, total: 3, next: null };
    const settings = { working_label: "Cutting", stages: [] };
    expect(stepsFor(order({ delivery: "working", work_stage, settings }))[1]).toMatchObject({ key: "working", label: "Trial", done: true });
    expect(stepsFor(order({ delivery: "none", work_stage: null, settings }))[1]).toMatchObject({ label: "Cutting", done: false });
    const courier = stepsFor(order({ handover: "courier", delivery: "working", work_stage }));
    expect(courier.map((x) => x.label)).toEqual(["Ordered", "Trial", "Packed", "Shipped", "Delivered"]);
  });
});
