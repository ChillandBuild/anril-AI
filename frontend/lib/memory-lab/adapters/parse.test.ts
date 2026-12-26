import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { FORMATS, MAX_IMPORT_BYTES, parseArtifact, readStageDiagnosis } from "./index";

const data = (name: string) => readFileSync(path.join(__dirname, "../data", name), "utf8");
const meta = { fileName: "x.json", path: "x.json", sha256: null, kind: "local_import" as const };
const run = (value: unknown, extra = {}) =>
  parseArtifact(typeof value === "string" ? value : JSON.stringify(value), { ...meta, ...extra });
const ok = (value: unknown, extra = {}) => {
  const r = run(value, extra);
  if (!r.ok) throw new Error(r.errors.join("; "));
  return r;
};
const errorOf = (value: unknown) => {
  const r = run(value);
  return r.ok ? "" : r.errors.join("; ");
};

const challenge = (patch: Record<string, unknown> = {}, summary: Record<string, unknown> = {}) => ({
  "single/single": {
    summary: { correct: 0, expected: 1, cases: 1, no_memory: "0/0", ...summary },
    cases: [{ id: "a", language: "ta", expected: 1, correct: 0, problems: { missed: ["தமிழ் நினைவு"] }, categories: {},
      no_memory_case: false, no_memory_respected: false, records: 0, round_trip_ok: 0, calls: 1, input_tokens: 2,
      output_tokens: 3, ...patch }],
  },
});

describe("challenge results", () => {
  it("never passes what was not recorded", () => {
    const [item] = ok(challenge()).cases;
    expect(item.grade).toBe("failed");
    expect(item.problems).toEqual([{ kind: "missed", text: "தமிழ் நினைவு", severity: "high" }]);
    expect([item.messages, item.traces, item.memories, item.expected, item.usage.costInr]).toEqual([null, null, null, null, null]);
    expect(item.scope.tenantId).toBe("shared");
    expect(item.caseStages.find((s) => s.stage === "storage")?.status).toBe("not_applicable");
    expect(item.caseStages.find((s) => s.stage === "proposals")?.status).toBe("not_instrumented");
  });

  it("uses domains, then the default scope", () => {
    expect(ok(challenge(), { domains: { a: "jothidar" } }).cases[0].scope).toEqual({ tenantId: "astrotamil", agentId: "jothidar-ai" });
    expect(ok(challenge(), { defaultScope: { tenantId: "t2", agentId: null } }).cases[0].scope.tenantId).toBe("t2");
  });

  it("keeps one text listed as two problem kinds as two problems", () => {
    const item = ok(challenge({ problems: { unsupported: ["x"], forbidden_kept: ["x"] } })).cases[0];
    expect(item.problems.map((p) => p.severity)).toEqual(["high", "critical"]);
  });

  it("names the bad field", () => {
    expect(errorOf(challenge({ correct: "1" }))).toContain("single/single.cases[0].correct");
    expect(errorOf(challenge({}, { no_memory: "2/x" }))).toContain("single/single.summary.no_memory");
    expect(errorOf(challenge({ categories: { semantic: [1] } }))).toContain("categories.semantic");
    expect(errorOf(challenge({ language: "constructor" }))).toContain("language");
  });
});

describe("hostile and broken input", () => {
  it("rejects without throwing", () => {
    expect(errorOf("Ran 12 tests\nOK")).toContain("not valid JSON");
    expect(errorOf(data("round3-final-r3.json").slice(0, 5000))).toContain("not valid JSON");
    expect(errorOf('{"__proto__":{"a":1}}')).toContain("not allowed");
    expect(errorOf('{"a":{"constructor":1}}')).toContain("not allowed");
    expect(errorOf('{"a":1e999}')).toContain("not finite");
    expect(errorOf(JSON.stringify({ a: "x".repeat(20_001) }))).toContain("longer than");
    expect(errorOf("x".repeat(MAX_IMPORT_BYTES + 1))).toContain("larger than");
    expect(errorOf({ hello: 1 })).toContain("not a format");
    for (const bad of ["null", "[]", "[null]", '""', "{}", '{"a/b":null}']) expect(run(bad).ok).toBe(false);
    const many = challenge();
    many["single/single"].cases = Array(5001).fill(many["single/single"].cases[0]);
    expect(errorOf(many)).toContain("more than 5000");
    expect(errorOf('{"a":[{"prototype":1}]}')).toContain("a[0].prototype");
    expect(({} as Record<string, unknown>).a).toBeUndefined();
  });
});

describe("formats", () => {
  it("have unique versioned ids", () => {
    expect(new Set(FORMATS.map((f) => `${f.id}@${f.version}`)).size).toBe(10);
  });
});

describe("CSV", () => {
  it("reads all 51 real rows with blanks as null", () => {
    const r = ok(data("unified-cases.csv"), { fileName: "u.csv" });
    expect(r.cases).toHaveLength(51);
    expect(r.cases.filter((c) => c.grade === "passed")).toHaveLength(35);
    expect(r.cases.filter((c) => c.grade === "failed")).toHaveLength(16);
    expect(r.runs[0].provenance).toBe("real_model");
    expect(r.cases.every((c) => c.scope.agentId === "anbu")).toBe(true);
    expect(r.cases.every((c) => c.usage.latencyMs === null && c.replyChecks.unsafe === null && c.correct === null)).toBe(true);
    expect(r.cases.every((c) => c.caseStages.find((s) => s.stage === "storage")?.status === "skipped")).toBe(true);
  });

  it("labels synthetic rows and keeps a recorded zero", () => {
    const r = ok(data("unified-synthetic-cases.csv"), { fileName: "s.csv" });
    expect(r.runs[0].provenance).toBe("synthetic_demo");
    expect(r.cases.map((c) => c.usage.costInr)).toEqual([0, 0, 0, 0, 0]);
    expect(r.cases.map((c) => c.scope.agentId)).toEqual([null, null, null, null, null]);
    expect(r.cases.map((c) => c.scope.tenantId).sort()).toEqual(["astrotamil", "kelir", "kelir", "kelir", "shared"]);
  });

  it("handles quotes, commas and newlines, and rejects broken rows", () => {
    const [header, row] = data("unified-synthetic-cases.csv").split(/\r?\n/);
    const quoted = row.replace(/[^,]*$/, '"ஒன்று, ""two""\nthree"');
    const item = ok(`${header}\r\n${quoted}\r\n`).cases[0];
    expect(item.caseStages.at(-1)?.summary).toBe('ஒன்று, "two"\nthree');
    expect(errorOf(`${header}\n${row},extra`)).toContain("row 2");
    expect(errorOf(`${header}\n${row.replace(/[^,]*$/, '"open')}`)).toContain("never closed");
  });
});

describe("matrix and diagnosis", () => {
  it("keeps Ninai and Mem0 coordinator counts apart", () => {
    const r = ok(data("round2-config-matrix.json"));
    expect(r.runs).toHaveLength(6);
    expect(r.cases).toHaveLength(48);
    expect(new Set(r.runs.map((x) => x.scoring))).toEqual(new Set(["config-matrix-ninai", "config-matrix-mem0"]));
    expect(r.cases.every((c) => c.grade === "not_evaluated" && c.scope.tenantId === "shared")).toBe(true);
    expect(r.cases.find((c) => c.title === "D")?.usage.costInr).toBeNull();
  });

  it("reads the diagnosis as suspicion", () => {
    const all = Object.values(readStageDiagnosis(JSON.parse(data("round3-stage-diagnosis.json"))));
    expect(all).toHaveLength(27);
    expect(all.every((a) => a.confidence === "suspected" && a.between === null)).toBe(true);
    expect(ok(data("round3-stage-diagnosis.json")).format).toBe("stage-diagnosis@1");
  });

  it("imports none of the files that have no adapter", () => {
    for (const name of ["round3-timing-comparison.json", "round4-native-comparison.json", "round3-mem0-capability-audit.json"]) {
      expect(run(data(name)).ok).toBe(false);
    }
  });
});
