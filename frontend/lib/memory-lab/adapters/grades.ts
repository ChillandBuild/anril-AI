// grades@1 (two graders per reply) and memory-trace@1 (where a memory went missing).
import type { Adjudication, EvalCase, Grade, NinaiStage, StageStatus } from "../contract";
import { stageFor } from "./diagnosis";
import { arr, emptyCase, fail, has, isObj, makeRun, MAX_CASES, ninaiStages, obj, optBool, optStr, SHARED, stem, str, type Obj } from "./guard";
import type { Format, ImportMeta_, Parsed } from "./types";

const GRADES: Record<string, Grade> = { pass: "passed", passed: "passed", correct: "passed", fail: "failed", failed: "failed",
  wrong: "failed", partial: "partial" };

function adjudication(grader: string, v: unknown, p: string): Adjudication | null {
  if (v === undefined || v === null) return null;
  const o = isObj(v) ? v : { grade: v };
  const raw = typeof o.grade === "boolean" ? (o.grade ? "pass" : "fail") : str(o.grade, `${p}.grade`);
  const key = raw.toLowerCase();
  const reasoning = optStr(o.reasoning ?? o.why ?? o.reason, `${p}.reasoning`);
  // An unfamiliar word is kept as the reasoning and never counted as a pass.
  return has(GRADES, key) ? { grader, grade: GRADES[key], reasoning }
    : { grader, grade: "not_evaluated", reasoning: reasoning ?? raw };
}

function build(value: unknown, meta: ImportMeta_, listKey: string, format: string,
  fill: (item: EvalCase, row: Obj, p: string) => void): Parsed {
  const file = obj(value, "file");
  const list = arr(file[listKey], listKey);
  if (list.length > MAX_CASES) fail(listKey, `more than ${MAX_CASES} cases`);
  const source = str(file.run, "run");
  const runId = `${stem(meta.fileName)}.${source}`;
  const cases = list.map((raw, i) => {
    const p = `${listKey}[${i}]`;
    const row = obj(raw, p);
    const id = typeof row.id === "number" ? String(row.id) : str(row.id, `${p}.id`);
    const item = emptyCase({
      id: `${runId}:${id}`, runId, scope: { ...(meta.defaultScope ?? SHARED) }, language: "mixed", engine: "ninai", title: id,
    });
    fill(item, row, p);
    return item;
  });
  const run = makeRun(
    { id: runId, name: source, dataset: source, scoring: format, format, engine: "ninai", provenance: "real_model",
      description: `Imported ${format} for run ${source}. It does not carry the conversations.` },
    meta, cases, { status: "partial", statusReason: "Only the graded or traced cases are listed." },
  );
  return { runs: [run], cases, operations: [],
    notes: ["The file records no language, engine or tenant: shown as mixed, ninai and the chosen default scope."] };
}

export const gradesFormat: Format = {
  id: "grades",
  version: 1,
  label: "Two-grader results",
  detect: (v) => isObj(v) && Array.isArray(v.rows) && has(v, "graded"),
  parse: (value, meta) => build(value, meta, "rows", "grades@1", (item, row, p) => {
    item.adjudications = (["grader_a", "grader_b", "final", "previous"] as const)
      .map((g) => adjudication(g, row[g], `${p}.${g}`))
      .filter((a): a is Adjudication => a !== null);
  }),
};

export const memoryTraceFormat: Format = {
  id: "memory-trace",
  version: 1,
  label: "Memory failure trace",
  detect: (v) => isObj(v) && Array.isArray(v.failures) && has(v, "traced"),
  parse: (value, meta) => build(value, meta, "failures", "memory-trace@1", (item, row, p) => {
    const status = (v: boolean | null): StageStatus => (v === null ? "not_instrumented" : v ? "passed" : "failed");
    const stored = optBool(row.stored, `${p}.stored`);
    const retrieved = optBool(row.retrieved, `${p}.retrieved`);
    const inPrompt = optBool(row.in_prompt, `${p}.in_prompt`);
    const name = optStr(row.stage, `${p}.stage`);
    const stage = name === null ? null
      : (item.caseStages.find((s) => s.stage === name)?.stage as NinaiStage | undefined) ?? stageFor(name);
    item.caseStages = ninaiStages({
      storage: [status(stored), null], retrieval: [status(retrieved), null], reply_context: [status(inPrompt), null],
    });
    item.grade = "failed";
    const word = (v: boolean | null) => (v === null ? "not recorded" : v ? "yes" : "no");
    item.attribution = {
      stage, between: null, confidence: stage ? "suspected" : "insufficient_evidence",
      explanation: optStr(row.why, `${p}.why`) ?? "No reason was recorded.",
      evidence: [`stored: ${word(stored)}`, `retrieved: ${word(retrieved)}`, `in prompt: ${word(inPrompt)}`,
        `stage named by the file: ${name ?? "none"}`],
      downstream: [],
    };
  }),
};
