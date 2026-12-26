import { describe, expect, it } from "vitest";
import { parseArtifact } from "./index";

const ok = (value: unknown) => {
  const r = parseArtifact(JSON.stringify(value), { fileName: "x.json", path: "x.json", sha256: null, kind: "local_import" });
  if (!r.ok) throw new Error(r.errors.join("; "));
  return r;
};

describe("ledgers", () => {
  it("reads the sqlite columns and keeps unknown money unknown", () => {
    const r = ok({
      reservations: [{ reservation_id: "r1", budget_key: "global", operation_id: null, engine: "mem0_custom", kind: "writer",
        provider: "openrouter", model_id: "m", estimated_usd: 0.01, actual_usd: null, state: "unresolved",
        usage_json: '{"prompt_tokens":5,"prompt_tokens_details":{"cached_tokens":2}}', created_at: 1_800_000_000 }],
      budgets: [{ budget_key: "global", cap_usd: 1, halt_on_unresolved: 1, halted: 0, halt_reason: null }],
    });
    expect(r.operations[0]).toMatchObject({ engine: "mem0_oss", actualUsd: null, estimatedUsd: 0.01, operationId: "r1",
      tokens: { input: 5, output: null, cached: 2 }, latencyMs: null });
    expect(r.budgets?.[0]).toMatchObject({ haltOnUnresolved: true, halted: false, capUsd: 1 });
  });

  it("drops raw, vector and prompt fields", () => {
    const secret = { raw: "SECRET", vector: [1], prompt: "SECRET", headers: { a: "SECRET" } };
    const legacy = ok([{ idx: 0, id: 7, tenant_id: "kelir", model: "m", kind: "writer", units: 9, ok: true, reconciled: true,
      input: 1, output: 2, ...secret }]);
    const luna = ok([{ writer: "w", id: "a", kind: "embedding", state: "settled", reserve: 3, units: 4, ts: 1_800_000_000,
      elapsed: 2, model: "m", provider: "p", usage: { prompt_tokens: 1, completion_tokens: 2, cost: 0.5 }, ...secret }]);
    expect(JSON.stringify([legacy, luna])).not.toMatch(/SECRET|vector|headers/);
    expect(legacy.operations[0]).toMatchObject({ actualUsd: null, estimatedUsd: null, state: "settled" });
    expect(legacy.operations[0].scope.tenantId).toBe("kelir");
    expect(luna.operations[0]).toMatchObject({ actualUsd: 0.5, kind: "embedding", latencyMs: null });
  });
});

describe("grades and memory traces", () => {
  it("keeps both graders when they disagree", () => {
    const r = ok({ run: "r", graded: 1, agreement: 0,
      rows: [{ id: "a", set: "s", grader_a: "pass", grader_b: "fail", final: "maybe", previous: null }] });
    expect(r.cases[0].adjudications.map((a) => [a.grader, a.grade])).toEqual(
      [["grader_a", "passed"], ["grader_b", "failed"], ["final", "not_evaluated"]]);
    expect(r.cases[0].grade).toBe("not_evaluated");
  });

  it("turns a trace into an attribution without inventing stages", () => {
    const [item] = ok({ run: "r", traced: 1,
      failures: [{ id: "a", stored: true, retrieved: false, in_prompt: null, stage: "retrieval", why: "why" }] }).cases;
    expect(item.attribution).toMatchObject({ stage: "retrieval", confidence: "suspected", explanation: "why" });
    const status = Object.fromEntries(item.caseStages.map((s) => [s.stage, s.status]));
    expect([status.storage, status.retrieval, status.reply_context]).toEqual(["passed", "failed", "not_instrumented"]);
  });
});
