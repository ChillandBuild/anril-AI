import { describe, expect, it } from "vitest";
import type { SpendOperation } from "./contract";
import { simulateCost } from "./cost";
import { budgetUse, costView, fmtTime, parseSim, unitCost, type SimForm } from "./cost-view";
import { SYNTHETIC } from "./synthetic";

const base = SYNTHETIC.operations[0];
const op = (id: string, over: Partial<SpendOperation> = {}): SpendOperation => ({
  ...base, id, runId: "r1", kind: "writer", state: "settled", estimatedUsd: 0.3, actualUsd: 0.2, latencyMs: 100,
  tokens: { input: 10, output: 5, cached: null }, ...over,
});

describe("costView", () => {
  it("adds by hand, keeps estimate apart, counts missing records", () => {
    const v = costView([
      op("a"),
      op("b", { state: "unresolved", actualUsd: null, latencyMs: 300, tokens: { input: null, output: null, cached: null } }),
      op("c", { state: "reserved", actualUsd: null, latencyMs: null, estimatedUsd: null }),
      op("a"),
    ]);
    expect(v.ops).toHaveLength(3);
    expect(v.totals.confirmedUsd).toBeCloseTo(0.2);
    expect(v.totals.unresolvedUsd).toBeCloseTo(0.3);
    expect(v.totals.committedUsd).toBeCloseTo(0.5);
    expect(v.totals.unpriced).toEqual(["c"]);
    expect(v.noEstimate).toBe(1);
    expect(v.noTokens).toBe(1);
    expect(v.latency[0]).toMatchObject({ calls: 3, recorded: 2, p50: 100, p95: 300 });
    expect(v.latency[1]).toMatchObject({ calls: 0, p50: null, p95: null });
  });

  it("demo blocked run: one unresolved and one reserved, $0.0003 each", () => {
    const { totals } = costView(SYNTHETIC.operations.filter((o) => o.runId === "demo-kelir-blocked"));
    expect(totals.counts.unresolved).toBe(1);
    expect(totals.counts.reserved).toBe(1);
    expect(totals.unresolvedUsd).toBeCloseTo(0.0003, 8);
    expect(totals.reservedUsd).toBeCloseTo(0.0003, 8);
    expect(totals.committedUsd - totals.confirmedUsd).toBeCloseTo(0.0006, 8);
  });
});

describe("unitCost", () => {
  it("never divides by 0 or an unknown", () => {
    expect(unitCost("x", 1, 4).usd).toBe(0.25);
    expect(unitCost("x", 1, 0)).toMatchObject({ usd: null, reason: "The count to divide by is 0." });
    expect(unitCost("x", 1, null).usd).toBeNull();
    expect(unitCost("x", null, 3).usd).toBeNull();
  });
});

describe("budgetUse", () => {
  it("counts each call against one budget only", () => {
    const tenantId = base.scope.tenantId;
    const budget = { tenantId, capUsd: 1, haltOnUnresolved: true, halted: false, haltReason: null, provenance: base.provenance };
    const [client, run] = budgetUse(
      [{ ...budget, key: "client" }, { ...budget, key: "r2" }],
      [op("a"), op("b", { runId: "r2" }), op("c", { runId: "r2", state: "reserved", actualUsd: null }), op("d", { provenance: "production" })],
      ["r1", "r2"],
    );
    expect(client).toMatchObject({ runId: null, calls: 1 });
    expect(client.usedUsd).toBeCloseTo(0.2);
    expect(run).toMatchObject({ runId: "r2", calls: 2 });
    expect(run.remainingUsd).toBeCloseTo(0.5);
  });
});

describe("parseSim", () => {
  const form: SimForm = {
    dailyUsers: "1000", messagesPerUser: "10", extractionPercent: "50", batchSize: "5", writerInputTokens: "1000",
    writerOutputTokens: "100", replyInputTokens: "1000", replyOutputTokens: "100", embeddingsPerMessage: "1",
    embeddingTokens: "100", writerInUsd: "1", writerOutUsd: "10", replyInUsd: "1", replyOutUsd: "10",
    embeddingInUsd: "1", usdToInr: "90",
  };
  it("turns the form into the simulator input", () => {
    const r = parseSim(form);
    if (!r.ok) throw new Error(r.errors.join());
    // 1,000 writer calls x $0.002 + 10,000 replies x $0.002 + 10,000 embeddings x $0.0001 = $23
    expect(simulateCost(r.input).dayUsd).toBeCloseTo(23);
  });
  it("refuses blanks, negatives, text and shares over 100", () => {
    expect(parseSim({ ...form, embeddingInUsd: "" })).toMatchObject({ ok: false, errors: ["Enter a price first.", expect.any(String)] });
    for (const bad of [{ dailyUsers: "-1" }, { dailyUsers: "abc" }, { dailyUsers: "" }, { extractionPercent: "101" }, { batchSize: "0" }]) {
      expect(parseSim({ ...form, ...bad }).ok).toBe(false);
    }
  });
});

it("fmtTime is absolute UTC", () => {
  expect(fmtTime("2026-12-20T10:00:00Z")).toBe("2026-12-20 10:00:00 UTC");
  expect(fmtTime(null)).toBeNull();
});
