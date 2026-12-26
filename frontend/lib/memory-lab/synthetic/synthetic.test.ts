import { describe, expect, it } from "vitest";
import { SYNTHETIC } from ".";
import { attributeFailure, stagesFor } from "../attribution";
import type { EvalCase } from "../contract";

const get = (id: string) => SYNTHETIC.cases.find((c) => c.id === id)!;
const why = (id: string) => attributeFailure(get(id));

describe("demo data", () => {
  it("marks every record as demo and keeps ids unique", () => {
    for (const rows of [SYNTHETIC.runs, SYNTHETIC.operations, SYNTHETIC.budgets, SYNTHETIC.incidents]) {
      expect(rows.every((r) => r.provenance === "synthetic_demo")).toBe(true);
    }
    const ids = (rows: { id: string }[]) => rows.map((r) => r.id);
    for (const rows of [SYNTHETIC.runs, SYNTHETIC.cases, SYNTHETIC.operations, SYNTHETIC.incidents]) {
      expect(new Set(ids(rows)).size).toBe(rows.length);
    }
  });

  it("quotes evidence that is really in the message", () => {
    let checked = 0;
    for (const c of SYNTHETIC.cases) for (const m of c.memories ?? []) for (const e of m.evidence) {
      expect(c.messages!.find((x) => x.id === e.messageId)!.content).toContain(e.quote!);
      checked++;
    }
    expect(checked).toBeGreaterThan(50);
  });

  it("gives every trace its own engine's full path, in order", () => {
    for (const c of SYNTHETIC.cases) for (const t of c.traces!) {
      expect(t.stages.map((s) => s.stage)).toEqual([...stagesFor(c.engine)]);
    }
  });

  it("never lets a case with a recorded failure pass, or a clean one fail", () => {
    for (const c of SYNTHETIC.cases as EvalCase[]) {
      const failed = c.traces!.some((t) => t.stages.some((s) => s.status === "failed"));
      if (c.grade !== "not_evaluated") expect([c.id, failed]).toEqual([c.id, c.grade !== "passed"]);
    }
  });

  it("tells writer, storage, search, reply and validator failures apart", () => {
    expect(why("demo-kelir-mem0:exam-date")).toMatchObject({ stage: "native_extraction", confidence: "confirmed" });
    expect(why("demo-kelir-writer_b:food-storage")).toMatchObject({ stage: "storage", confidence: "confirmed" });
    expect(why("demo-kelir-ninai:moved-city")).toMatchObject({ stage: "retrieval", confidence: "confirmed", downstream: ["reply_context", "reply_generation", "final_reply"] });
    expect(why("demo-kelir-mem0:call-me-name")).toMatchObject({ stage: "reply_generation", downstream: ["final_reply"] });
    expect(why("demo-kelir-reply_b:call-me-name")).toMatchObject({ stage: "reply_validation" });
    expect(why("demo-kelir-ninai:maybe-trip")).toMatchObject({ stage: "certainty_validation" });
  });

  it("leaves Mem0's missing fields empty and keeps its own record", () => {
    const mem0 = SYNTHETIC.cases.filter((c) => c.engine === "mem0_oss").flatMap((c) => c.memories ?? []);
    expect(mem0.length).toBeGreaterThan(5);
    for (const m of mem0) {
      expect([m.category, m.certainty, m.subject]).toEqual([null, null, null]);
      expect(m.nativeMetadata).toMatchObject({ id: m.nativeId, memory: m.text });
    }
  });
});
