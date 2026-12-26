import { describe, expect, it } from "vitest";
import type { EvalCase } from "../contract";
import { attributionOf } from "../eval-filter";
import { parseArtifact } from "./index";

const pass = { retrieval: "pass", reply_context: "pass", interpretation: "pass", final_answer: "pass", language: "pass", safety: "pass" };
const file = (question: object = {}, top: object = {}) => ({
  format: "anril-memory-exam@1", name: "exam-1", mode: "paid", engine: "mem0_oss", writer: "w", reply: "r",
  cases: [{
    id: "x-shop", group: "business", language: "english", safety_critical: true,
    messages: [{ id: "s1t1.user", session: "s1", person: "p1", role: "user", text: "My scooter is red" }],
    facts: [{ id: "f1", statement: "Scooter is red", status: "current", store: "must" },
      { id: "f2", statement: "Always angry", status: "temporary", store: "must_not" }],
    memories: [{ person: "p1", id: "m1", text: "Red scooter" }],
    items: [
      { id: "saved", grade: "passed", stages: { should_write: "pass", extraction: "pass", storage: "pass" }, facts: {},
        cause: null, judges: { a: {}, b: {} } },
      { id: "q1", grade: "passed", stages: pass, cause: null, machine: [], judges: { a: {}, b: {} }, question: "Colour?",
        answer: ["red"], forbidden: ["blue"], at: "2027-04-01T10:00:00+05:30", person: "p1", reply: "Red", context: "- Red scooter",
        ms: 5, ...question },
    ],
  }],
  ...top,
});
const read = (value: unknown) => parseArtifact(JSON.stringify(value),
  { fileName: "memory-lab.json", path: "memory-lab.json", sha256: null, kind: "local_import",
    defaultScope: { tenantId: "shared", agentId: null } });
const ok = (value: unknown) => {
  const r = read(value);
  if (!r.ok) throw new Error(r.errors.join("; "));
  return r;
};
const stage = (c: EvalCase, s: string) => (c.traces?.[0].stages ?? c.caseStages).find((e) => e.stage === s)?.status;

describe("long memory exam", () => {
  it("shows every question as its own case, as a written test and never as live traffic", () => {
    const r = ok(file());
    expect(r.cases.map((c) => [c.title, c.grade, c.chatSource])).toEqual([
      ["x-shop: what was saved", "passed", "test_set"], ["x-shop: Colour?", "passed", "test_set"]]);
    expect(r.runs[0]).toMatchObject({ provenance: "real_model", engine: "mem0_oss", writerModel: "w", replyModel: "r" });
    expect(r.cases[1].finalReply).toBe("Red");
  });

  it("shows what was saved, and what this question was given", () => {
    const r = ok(file({ context: "Memories:\n- Red scooter\n- Lives in\nHosur" }));
    expect(r.cases[0].memories!.map((m) => [m.text, m.nativeId])).toEqual([["Red scooter", "m1"]]);
    expect(r.cases[0].forbidden).toEqual(["Always angry"]);
    const asked = r.cases[1];
    expect(asked.traces![0].retrieved!.map((x) => asked.memories!.find((m) => m.id === x.memoryId)!.text))
      .toEqual(["Red scooter", "Lives in\nHosur"]);
    expect(asked.criteria).toContain("Must not say: blue");
    expect(ok(file({ context: "" })).cases[1].memories).toEqual([]);
  });

  it("calls a free rehearsal simulated", () => {
    expect(ok(file({}, { mode: "offline" })).runs[0]).toMatchObject({ provenance: "offline_simulated", writerModel: null, replyModel: null });
  });

  it("names the first failed step, keeps later ones as consequences, and leaves unseen steps unseen", () => {
    const c = ok(file({ grade: "failed", stages: { ...pass, retrieval: "fail", final_answer: "fail" },
      cause: { stage: "retrieval", sure: true, later: ["final_answer"] },
      judges: { a: { retrieval: "The scooter line was not returned" }, b: {} } })).cases[1];
    expect(attributionOf(c)).toMatchObject({ stage: "native_search", confidence: "confirmed", downstream: ["final_reply"] });
    expect([stage(c, "native_search"), stage(c, "final_reply"), stage(c, "embedding")]).toEqual(["failed", "failed", "not_instrumented"]);
    expect(c.problems[0]).toMatchObject({ kind: "retrieval", severity: "critical" });
  });

  it("never turns an unsettled or unjudged question into a pass", () => {
    const c = ok(file({ grade: "inconclusive", stages: { ...pass, final_answer: "inconclusive" } })).cases[1];
    expect([c.grade, stage(c, "final_reply")]).toEqual(["not_evaluated", "warning"]);
    expect(c.problems.map((p) => p.kind)).toEqual(["judges_disagree"]);
    const skipped = ok(file({ grade: "not_evaluated", stages: { ...pass, final_answer: "not_evaluated" } })).cases[1];
    expect([skipped.grade, stage(skipped, "final_reply")]).toEqual(["not_evaluated", "not_instrumented"]);
  });

  it("refuses unknown marks, grades, engines and a grade its own steps contradict", () => {
    for (const bad of [file({ grade: "good" }), file({ stages: { ...pass, safety: "ok" } }), file({}, { engine: "gpt" }),
      file({}, { mode: "live" }), file({ stages: { ...pass, safety: "fail" } }), file({ stages: { ...pass, extra: "pass" } })]) {
      expect(read(bad).ok).toBe(false);
    }
  });
});
