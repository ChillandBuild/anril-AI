import { describe, expect, it } from "vitest";
import type { EvalCase, EvalRun, Metric } from "./contract";
import {
  NO_FILTERS, UNNAMED_STAGE, caseCategories, filterCases, filterRuns, parseFilters, reviewersDisagree, worstSeverity,
} from "./eval-filter";
import { SYNTHETIC } from "./synthetic";

const base = SYNTHETIC.cases[0];
const make = (id: string, over: Partial<EvalCase>): EvalCase => ({
  ...base, id, grade: "passed", language: "en", problems: [], categories: {}, expected: null, adjudications: [],
  attribution: null, traces: null, caseStages: [], memories: null, ...over,
});
const why = (stage: "retrieval" | null) => ({
  stage, between: null, confidence: "suspected" as const, explanation: "", evidence: [], downstream: [],
});
const CASES = [
  make("a", {}),
  make("b", {
    grade: "failed", language: "ta", attribution: why("retrieval"), categories: { episodic: { correct: 0, expected: 1 } },
    problems: [{ kind: "missed", text: "x", severity: "high" }, { kind: "unsupported", text: "y", severity: "low" }],
  }),
  make("c", {
    grade: "failed", attribution: why(null),
    expected: [{ text: "t", category: "semantic", certainty: null, evidenceMessageIds: [], operation: null }],
    problems: [{ kind: "missed", text: "z", severity: "critical" }],
  }),
  make("d", { grade: "not_evaluated" }),
];
const METRICS = [{ id: "fully_correct", failingCaseIds: ["b", "c"] }] as unknown as Metric[];
const ids = (params: Record<string, string>) =>
  filterCases(CASES, parseFilters(params, CASES, METRICS), METRICS).map((c) => c.id);

describe("case filters", () => {
  it("filters by each field on its own", () => {
    expect(ids({ grade: "failed" })).toEqual(["b", "c"]);
    expect(ids({ language: "ta" })).toEqual(["b"]);
    expect(ids({ category: "episodic" })).toEqual(["b"]);
    expect(ids({ category: "semantic" })).toEqual(["c"]);
    expect(ids({ stage: "retrieval" })).toEqual(["b"]);
    expect(ids({ stage: UNNAMED_STAGE })).toEqual(["c"]);
    expect(ids({ severity: "critical" })).toEqual(["c"]);
    expect(ids({ problem: "unsupported" })).toEqual(["b"]);
    expect(ids({ metric: "fully_correct" })).toEqual(["b", "c"]);
  });
  it("combines filters", () => {
    expect(ids({ grade: "failed", language: "en" })).toEqual(["c"]);
    expect(ids({ metric: "fully_correct", problem: "missed", severity: "high" })).toEqual(["b"]);
    expect(ids({ grade: "passed", problem: "missed" })).toEqual([]);
  });
  it("ignores values it does not know", () => {
    const junk = { grade: "great", language: "fr", category: "x", stage: "toString", severity: "x", problem: "nope", metric: "gone" };
    expect(parseFilters(junk, CASES, METRICS)).toEqual(NO_FILTERS);
    expect(ids(junk)).toEqual(["a", "b", "c", "d"]);
  });
  it("reads severity and categories off a case", () => {
    expect(worstSeverity(CASES[1])).toBe("high");
    expect(worstSeverity(CASES[0])).toBeNull();
    expect(caseCategories(CASES[2])).toEqual(["semantic"]);
  });
});

describe("reviewers", () => {
  const said = (grade: "passed" | "failed" | "not_evaluated") => ({ grader: "g", grade, reasoning: null });
  it("flags any two differing opinions, the automated grade included", () => {
    expect(reviewersDisagree(make("e", { grade: "passed", adjudications: [said("failed")] }))).toBe(true);
    expect(reviewersDisagree(make("e", { grade: "not_evaluated", adjudications: [said("passed"), said("failed")] }))).toBe(true);
  });
  it("does not treat a missing grade as an opinion", () => {
    expect(reviewersDisagree(make("e", { grade: "not_evaluated", adjudications: [said("failed")] }))).toBe(false);
    expect(reviewersDisagree(make("e", { grade: "failed", adjudications: [said("not_evaluated"), said("failed")] }))).toBe(false);
  });
});

describe("run filters", () => {
  const r = (id: string, engine: "ninai" | "mem0_oss", configuration: Record<string, string>) =>
    ({ ...SYNTHETIC.runs[0], id, engine, configuration }) as EvalRun;
  const RUNS = [r("1", "ninai", { writerMode: "single" }), r("2", "mem0_oss", {}), r("3", "ninai", {})];
  const pick = (p: Record<string, string>) => filterRuns(RUNS, p).map((x) => x.id);
  it("narrows, combines and ignores unknown values", () => {
    expect(pick({ rEngine: "ninai" })).toEqual(["1", "3"]);
    expect(pick({ rEngine: "ninai", rWriter: "none" })).toEqual(["3"]);
    expect(pick({ rEngine: "other" })).toEqual(["1", "2", "3"]);
  });
  it("narrows by writer model and by reply model apart", () => {
    const runs = [
      { ...RUNS[0], id: "w", writerModel: "writer-x", replyModel: "reply-x" },
      { ...RUNS[0], id: "r", writerModel: "writer-y", replyModel: "reply-x" },
    ];
    expect(filterRuns(runs, { rWriterModel: "writer-x" }).map((x) => x.id)).toEqual(["w"]);
    expect(filterRuns(runs, { rReplyModel: "reply-x" }).map((x) => x.id)).toEqual(["w", "r"]);
  });
});

describe("cases without a recorded cause", () => {
  const failedStep = { stage: "retrieval", status: "failed", summary: null } as EvalCase["caseStages"][number];
  const rows = [
    make("e", { grade: "failed", engine: "ninai", caseStages: [failedStep] }),
    make("f", { grade: "failed", engine: "ninai" }),
  ];
  const pick = (stage: string) => filterCases(rows, parseFilters({ stage }, rows, []), []).map((c) => c.id);
  it("works the cause out from the evidence", () => {
    expect(pick("retrieval")).toEqual(["e"]);
    expect(pick(UNNAMED_STAGE)).toEqual(["f"]);
  });
});
