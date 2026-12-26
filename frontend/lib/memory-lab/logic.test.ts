import { describe, expect, it } from "vitest";
import { comparable, diffRuns, signTest, verdict } from "./compare";
import { defaultDraft, draftErrors, exportDraft, importDraft } from "./config-draft";
import type { EvalCase, EvalRun, SpendOperation } from "./contract";
import { chargeUsd, percentile, simulateCost, spendTotals } from "./cost";
import { formatMetric, runMetrics } from "./metrics";
import { finalFromScore, jumpTargets } from "./replay";
import { SYNTHETIC } from "./synthetic";

const run = (id: string) => SYNTHETIC.runs.find((r) => r.id === id)!;
const casesOf = (id: string) => SYNTHETIC.cases.filter((c) => c.runId === id);
const op = (over: Partial<SpendOperation>): SpendOperation => ({ ...SYNTHETIC.operations[0], estimatedUsd: 0.3, actualUsd: 0.2, ...over });

describe("spending", () => {
  it("puts each reservation in exactly one bucket", () => {
    const t = spendTotals([
      op({ id: "a", state: "settled" }), op({ id: "b", state: "unresolved", actualUsd: null }),
      op({ id: "c", state: "reserved", actualUsd: null }), op({ id: "d", state: "released_unbilled", actualUsd: 0 }),
      op({ id: "e", state: "overrun", actualUsd: 0.5 }),
    ]);
    expect([t.confirmedUsd, t.unresolvedUsd, t.reservedUsd].map((n) => +n.toFixed(4))).toEqual([0.7, 0.3, 0.3]);
    expect(t.committedUsd).toBeCloseTo(1.3);
  });
  it("counts the same reservation once, using its latest state", () => {
    const t = spendTotals([op({ id: "a", state: "reserved", updatedAt: "2026-01-01" }), op({ id: "a", state: "settled", updatedAt: "2026-01-02" })]);
    expect([t.counts.reserved, t.counts.settled, t.confirmedUsd, t.reservedUsd]).toEqual([0, 1, 0.2, 0]);
  });
  it("lists an unpriced call instead of calling it free", () => {
    expect(chargeUsd(op({ state: "settled", actualUsd: null }))).toBeNull();
    expect(spendTotals([op({ id: "x", state: "settled", actualUsd: null })]).unpriced).toEqual(["x"]);
  });
  it("takes percentiles from recorded values only", () => {
    expect(percentile([null, null], 50)).toBeNull();
    expect(percentile([400, null, 100, 200, 300], 50)).toBe(200);
    expect(percentile([400, 100, 200, 300], 95)).toBe(400);
  });
  it("matches a hand-worked simulation", () => {
    const r = simulateCost({
      dailyUsers: 1000, messagesPerUser: 10, extractionShare: 0.5, batchSize: 5, writerInputTokens: 1000, writerOutputTokens: 100,
      replyInputTokens: 2000, replyOutputTokens: 100, embeddingsPerMessage: 1, embeddingTokens: 20,
      writerInUsd: 0.05, writerOutUsd: 0.25, replyInUsd: 0.75, replyOutUsd: 3.75, embeddingInUsd: 0.2, usdToInr: 90,
    });
    expect(r.writerCalls).toBe(1000);
    // writer 0.05+0.025, reply 15+3.75, embedding 0.04
    expect(r.dayUsd).toBeCloseTo(0.075 + 18.75 + 0.04);
    expect(r.monthInr).toBeCloseTo(18.865 * 30 * 90);
  });
});

describe("metrics", () => {
  it("shows missing measurements as not evaluated, never 0 or a pass", () => {
    const blank: EvalCase = { ...casesOf("demo-kelir-ninai")[0], grade: "not_evaluated", correct: null, expectedCount: null, memories: null, traces: null, messages: null };
    const ms = runMetrics(run("demo-kelir-ninai"), [blank], []);
    for (const id of ["extraction_accuracy", "fully_correct", "retrieval_accuracy", "reply_correctness", "messages", "rejected", "unsupported", "estimated_cost"]) {
      const m = ms.find((x) => x.id === id)!;
      expect([id, m.numerator, formatMetric(m)]).toEqual([id, null, "Not evaluated"]);
      expect(m.missingReason).toBeTruthy();
    }
  });
  it("matches a hand count of demo A", () => {
    const ms = runMetrics(run("demo-kelir-ninai"), SYNTHETIC.cases, SYNTHETIC.operations);
    const pick = (id: string) => { const m = ms.find((x) => x.id === id)!; return [m.numerator, m.denominator]; };
    expect(pick("fully_correct")).toEqual([6, 8]);
    expect(pick("extraction_accuracy")).toEqual([6, 7]);
    expect(pick("reply_correctness")).toEqual([6, 8]);
    expect(ms.find((x) => x.id === "fully_correct")!.failingCaseIds).toEqual(["demo-kelir-ninai:moved-city", "demo-kelir-ninai:maybe-trip"]);
  });
});

describe("comparison", () => {
  const a = run("demo-kelir-ninai"), b = run("demo-kelir-mem0");
  it("needs the same questions, the same scorer and two finished runs", () => {
    expect(comparable(a, b)).toEqual({ ok: true });
    const no = (over: Partial<EvalRun>) => expect(comparable(a, { ...b, ...over }).ok).toBe(false);
    no({ datasetFingerprint: "other" }); no({ datasetFingerprint: null }); no({ scoring: "other" });
    no({ provenance: "real_model" }); no({ status: "blocked" });
  });
  it("sorts conversations into the six groups", () => {
    const kinds = Object.fromEntries(diffRuns(casesOf(a.id), casesOf(b.id)).map((d) => [d.key, d.kind]));
    expect(kinds).toMatchObject({ "moved-city": "only_b", "exam-date": "only_a", "small-talk": "both_correct" });
    const c = Object.fromEntries(diffRuns(casesOf(a.id), casesOf("demo-kelir-writer_b")).map((d) => [d.key, d.kind]));
    expect(c["maybe-trip"]).toBe("insufficient");
  });
  it("names no winner on a gap that could be luck", () => {
    expect(signTest(5, 5)).toBeCloseTo(0.0625);
    expect(signTest(4, 4)).toBeCloseTo(0.125);
    expect(verdict(a, b, diffRuns(casesOf(a.id), casesOf(b.id))).winner).toBeNull();
  });
});

describe("replay", () => {
  it("jumps to the recorded failure and correction", () => {
    const j = jumpTargets(casesOf("demo-kelir-ninai")[0]);
    expect(j).toEqual({ failure: { messageId: "moved-city-m5", basis: "recorded" }, correction: { messageId: "moved-city-m3", basis: "recorded" }, unsafe: null });
    expect(jumpTargets(SYNTHETIC.cases.find((c) => c.id === "demo-kelir-mem0:admin-trick")!).unsafe).toEqual({ messageId: "admin-trick-m3", basis: "recorded" });
  });
  it("does not rebuild a final memory that was never scored", () => {
    expect(finalFromScore(SYNTHETIC.cases.find((c) => c.id === "demo-kelir-writer_b:maybe-trip")!)).toBeNull();
  });
});

describe("configuration drafts", () => {
  it("round-trips a valid draft and refuses a bad one", () => {
    const d = defaultDraft();
    expect(draftErrors(d)).toEqual([]);
    expect(importDraft(exportDraft(d))).toMatchObject({ ok: true });
    for (const bad of ["{", "[]", JSON.stringify({ ...d, api_key: "x" }), JSON.stringify({ ...d, engine: "gpt" })]) {
      expect(importDraft(bad)).toMatchObject({ ok: false });
    }
  });
});
