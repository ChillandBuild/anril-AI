import { describe, expect, it } from "vitest";
import { diffRuns } from "./compare";
import type { EvalRun } from "./contract";
import { runMetrics } from "./metrics";
import {
  cellValue, delta, demoPair, engineRows, modelComparable, modelVerdict, noModelReason, replyRows, writerRows, type Row, type Side,
} from "./scorecard";
import { SYNTHETIC } from "./synthetic";

const side = (id: string): Side => {
  const run = SYNTHETIC.runs.find((r) => r.id === id)!;
  return {
    run, cases: SYNTHETIC.cases.filter((c) => c.runId === id), ops: SYNTHETIC.operations.filter((o) => o.runId === id),
    metrics: runMetrics(run, SYNTHETIC.cases, SYNTHETIC.operations),
  };
};
const A = side("demo-kelir-ninai"), B = side("demo-kelir-mem0"), C = side("demo-kelir-writer_b"), D = side("demo-kelir-reply_b");
const nd = (rows: Row[], id: string, s: "a" | "b") => {
  const c = rows.find((r) => r.id === id)![s];
  return [c.numerator, c.denominator];
};

describe("engine rows, counted by hand from the demo scenarios", () => {
  const rows = engineRows(A, B);
  it.each([
    ["captured", [6, 7], [5, 7]], ["fully_correct", [6, 8], [4, 8]], ["unsupported", [0, 8], [1, 8]],
    ["ownership", [0, 8], [1, 8]], ["procedural_safety", [0, 8], [1, 8]], ["missing", [1, 8], [2, 8]],
    ["stored", [7, 9], [9, 9]], ["refused", [2, 9], [0, 9]], ["failed", [0, 9], [0, 9]],
  ])("%s", (id, a, b) => {
    expect(nd(rows, id as string, "a")).toEqual(a);
    expect(nd(rows, id as string, "b")).toEqual(b);
  });
  it("counts embedding calls from the spending record", () => expect(nd(rows, "embedding_calls", "a")).toEqual([14, null]));
  it("leaves unchecked and unrecorded things empty, never 0", () => {
    for (const id of ["stale", "precision", "recall"]) {
      const r = rows.find((x) => x.id === id)!;
      expect([r.a.numerator, r.b.numerator, delta(r)]).toEqual([null, null, null]);
      expect(r.a.missingReason).toBeTruthy();
    }
    expect(rows.find((r) => r.id === "uncertainty")!.b.missingReason).toBe("Mem0 does not record this");
  });
  it("gives no delta when one side is empty or the totals differ", () => {
    const base = rows.find((r) => r.id === "unsupported")!;
    expect(delta({ ...base, b: { numerator: null, denominator: null, missingReason: "x" } })).toBeNull();
    expect(delta({ ...base, b: { ...base.b, denominator: 7 } })).toBeNull();
    expect(delta(base)).toEqual({ diff: 1, winner: "a" });
  });
});

describe("writer rows", () => {
  const rows = writerRows(A, C);
  it("names no better side when one run left a conversation ungraded", () => {
    // Episodic: A was judged on 2, C on 1. 50% against 100% is not a win for C.
    expect(delta(rows.find((r) => r.id === "episodic")!)).toBeNull();
    expect(delta(rows.find((r) => r.id === "semantic")!)).toMatchObject({ winner: "a" });
  });
  it.each([
    ["extraction", [6, 7], [4, 6]], ["semantic", [4, 4], [2, 4]], ["episodic", [1, 2], [1, 1]],
    ["procedural", [1, 1], [1, 1]], ["tanglish", [2, 3], [1, 2]], ["corrections", [1, 1], [1, 1]],
  ])("%s", (id, a, b) => {
    expect(nd(rows, id as string, "a")).toEqual(a);
    expect(nd(rows, id as string, "b")).toEqual(b);
  });
  it("divides confirmed writer cost by memories that ended up right", () => {
    // 9 and 8 billed writer calls at $0.00021; C's unjudged conversation is left out of both halves.
    const r = rows.find((x) => x.id === "cost_per_write")!;
    expect(cellValue(r, r.a)).toBeCloseTo((9 * 0.00021) / 6);
    expect(cellValue(r, r.b)).toBeCloseTo((8 * 0.00021) / 4);
  });
  it("names no cheaper side when the runs were judged on different conversations", () => {
    // A was judged on 8 conversations, C on 7.
    const r = rows.find((x) => x.id === "cost_per_write")!;
    expect(delta(r)).toBeNull();
    expect(delta({ ...r, b: { ...r.b, judged: r.a.judged } })).toMatchObject({ winner: "a" });
  });
  it("shows no cost when a writer call has no confirmed bill", () => {
    const open = { ...C, ops: C.ops.map((o) => (o.kind === "writer" && o.state === "settled" ? { ...o, state: "unresolved" as const, actualUsd: null } : o)) };
    expect(writerRows(A, open).find((r) => r.id === "cost_per_write")!.b.numerator).toBeNull();
  });
});

describe("reply rows", () => {
  const rows = replyRows(A, D);
  it("counts memory use and what was rated", () => {
    expect([nd(rows, "memory_use", "a"), nd(rows, "memory_use", "b")]).toEqual([[5, 7], [4, 7]]);
    expect(["fluency_ta", "fluency_taen", "fluency_en"].map((id) => nd(rows, id, "a")[1])).toEqual([1, 3, 3]);
    expect(nd(rows, "cost_per_reply", "a")[1]).toBe(6);
    expect(nd(rows, "cost_per_reply", "b")[1]).toBe(5);
    // Both answered the same 8, so a cheaper side may be named although 6 and 5 were correct.
    expect(delta(rows.find((r) => r.id === "cost_per_reply")!)).not.toBeNull();
  });
  it("names no better rating when the runs rated a different number of replies", () => {
    const r = rows.find((x) => x.id === "fluency_taen")!;
    expect(delta(r)).not.toBeNull();
    expect(delta({ ...r, b: { ...r.b, denominator: 2 } })).toBeNull();
  });
});

describe("what may be compared", () => {
  it("allows only the one model to differ", () => {
    expect(modelComparable(A.run, C.run, "writer").ok).toBe(true);
    expect(modelComparable(A.run, D.run, "reply").ok).toBe(true);
    for (const [other, role] of [[B, "writer"], [D, "writer"], [C, "reply"]] as const) {
      expect(modelComparable(A.run, other.run, role).ok).toBe(false);
    }
  });
  it("tells a scripted run from an unrecorded model", () => {
    const run = (provenance: EvalRun["provenance"]) => ({ ...A.run, writerModel: null, configuration: {}, provenance });
    expect(noModelReason(run("offline_simulated"), "writer")).toBe("This run used no model.");
    expect(noModelReason(run("real_model"), "writer")).toBe("This run does not record which model it used.");
  });
  it("recommends only when the gap beats luck", () => {
    expect(modelVerdict(A.run, C.run, diffRuns(A.cases, C.cases), "writer").text).toMatch(/^No recommendation: Too close/);
    const five = Array.from({ length: 5 }, (_, i) => ({ key: `${i}`, a: null, b: null, kind: "only_a" as const }));
    expect(modelVerdict(A.run, C.run, five, "writer").winner).toBe(A.run.id);
    expect(modelVerdict(A.run, B.run, five, "writer").winner).toBeNull();
  });
  it("suggests a demo pair on two engines", () => {
    const pair = demoPair(SYNTHETIC.runs.filter((r) => r.tenantIds.includes("kelir")))!;
    expect([pair.a.id, pair.b.id]).toEqual(["demo-kelir-ninai", "demo-kelir-mem0"]);
  });
});
