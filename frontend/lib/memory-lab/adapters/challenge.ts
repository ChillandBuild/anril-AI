// challenge-result@1: {"<writer mode>/<extraction timing>": {summary, cases[]}} from the offline challenge runner.
import { NINAI_STAGES, type EvalCase, type Language, type NinaiStage, type Problem, type Severity, type StageStatus } from "../contract";
import { categoryOf, challengeById, readExpected, readMessages, readProposals } from "./challenge-input";
import { arr, bool, emptyCase, fail, fnv1a, has, isObj, makeRun, MAX_CASES, ninaiStages, num, obj, scopeForDomain, stem, str, strList, type Obj } from "./guard";
import type { Format, ImportMeta_, Parsed } from "./types";

const SEVERITY: Record<string, Severity> = {
  forbidden_kept: "critical", unsupported: "high", missed: "high", wrong_type: "medium", wrong_subject: "medium",
  wrong_reason: "medium", lost_reason: "low", wrong_evidence: "medium", wrong_certainty: "medium",
  wrong_duration: "medium", forbidden_reason_kept: "medium",
};
const LANGUAGES: Record<string, Language> = { en: "en", ta: "ta", "ta-en": "ta-en", tanglish: "ta-en", mixed: "mixed" };
const NOT_APPLICABLE: NinaiStage[] = ["retrieval", "reply_context", "reply_generation", "reply_validation", "final_reply"];

function pair(v: unknown, p: string): [number, number] {
  const a = arr(v, p);
  if (a.length !== 2) fail(p, "expected a [correct, expected] pair");
  return [num(a[0], `${p}[0]`), num(a[1], `${p}[1]`)];
}

export function fraction(v: unknown, p: string): [number, number] {
  const m = /^(\d+)\/(\d+)$/.exec(str(v, p));
  if (!m) return fail(p, 'expected a fraction such as "2/5"');
  return [Number(m[1]), Number(m[2])];
}

function readProblems(v: unknown, p: string): Problem[] {
  const o = obj(v, p);
  return Object.keys(o).flatMap((kind) => {
    if (!has(SEVERITY, kind)) fail(`${p}.${kind}`, "unknown problem kind");
    return strList(o[kind], `${p}.${kind}`).map((text) => ({ kind, text, severity: SEVERITY[kind] }));
  });
}

function readCase(raw: unknown, p: string, runId: string, meta: ImportMeta_, inputs: Map<string, Obj>): EvalCase {
  const c = obj(raw, p);
  const sourceId = str(c.id, `${p}.id`);
  const id = `${runId}:${sourceId}`;
  const input = inputs.get(sourceId);
  const domain = typeof input?.domain === "string" ? input.domain
    : meta.domains && has(meta.domains, sourceId) ? str(meta.domains[sourceId], `domains.${sourceId}`) : null;
  const scope = scopeForDomain(domain, meta.defaultScope);
  const rawLanguage = str(c.language, `${p}.language`);
  if (!has(LANGUAGES, rawLanguage)) fail(`${p}.language`, "unknown language");

  const out = emptyCase({ id, runId, scope, language: LANGUAGES[rawLanguage], engine: "ninai", title: sourceId });
  out.chatSource = "test_set";
  out.problems = readProblems(c.problems, `${p}.problems`);
  out.correct = num(c.correct, `${p}.correct`);
  out.expectedCount = num(c.expected, `${p}.expected`);
  const noMemoryOk = !bool(c.no_memory_case, `${p}.no_memory_case`) || bool(c.no_memory_respected, `${p}.no_memory_respected`);
  const clean = out.correct === out.expectedCount && out.problems.length === 0 && noMemoryOk;
  out.grade = clean ? "passed" : out.correct > 0 ? "partial" : "failed";

  const categories = obj(c.categories, `${p}.categories`);
  for (const key of Object.keys(categories)) {
    const category = categoryOf(key) ?? fail(`${p}.categories.${key}`, "unknown category");
    const [correct, expected] = pair(categories[key], `${p}.categories.${key}`);
    out.categories[category] = { correct, expected };
  }

  const records = num(c.records, `${p}.records`);
  const roundTrip = num(c.round_trip_ok, `${p}.round_trip_ok`);
  const storage: [StageStatus, string] = records === 0
    ? ["not_applicable", "No records were stored, so there was nothing to read back."]
    : [roundTrip === records ? "passed" : "failed",
       `${roundTrip} of ${records} stored records read back unchanged. This says nothing about whether they are correct.`];
  const known: Partial<Record<NinaiStage, [StageStatus, string | null]>> = { storage };
  for (const s of NOT_APPLICABLE) known[s] = ["not_applicable", "This test never makes a reply."];

  if (input) {
    const q = `challenge.${sourceId}`;
    out.messages = readMessages(input, q);
    out.expected = readExpected(input, q);
    out.forbidden = strList(input.forbidden, `${q}.forbidden`);
    out.memories = readProposals(input, q, id, scope, out.messages);
    known.proposals = ["passed", `${out.memories.length} scripted proposals supplied.`];
    out.traces = out.messages.map((m) => ({
      traceId: `${id}/${m.id}`, messageId: m.id, engine: "ninai" as const, configurationVersion: null,
      stages: ninaiStages(), changes: null, memoryBefore: null, memoryAfter: null, retrieved: null,
    }));
  }
  out.caseStages = ninaiStages(known);
  if (out.caseStages.length !== NINAI_STAGES.length) fail(p, "stage list is incomplete");
  out.usage = {
    calls: num(c.calls, `${p}.calls`),
    tokens: { input: num(c.input_tokens, `${p}.input_tokens`), output: num(c.output_tokens, `${p}.output_tokens`), cached: null },
    costInr: null, latencyMs: null,
  };
  return out;
}

export const challengeFormat: Format = {
  id: "challenge-result",
  version: 1,
  label: "Offline challenge results",
  detect(value) {
    if (!isObj(value)) return false;
    const entries = Object.entries(value);
    return entries.length > 0 && entries.every(
      ([k, v]) => k.split("/").length === 2 && isObj(v) && has(v, "summary") && has(v, "cases"));
  },
  parse(value, meta): Parsed {
    const inputs = meta.challenge === undefined ? new Map<string, Obj>() : challengeById(meta.challenge);
    const out: Parsed = { runs: [], cases: [], operations: [], notes: [] };
    for (const [key, raw] of Object.entries(obj(value, "file"))) {
      const block = obj(raw, key);
      const list = arr(block.cases, `${key}.cases`);
      if (list.length + out.cases.length > MAX_CASES) fail(`${key}.cases`, `more than ${MAX_CASES} cases in the file`);
      const [mode, timing] = key.split("/");
      const runId = `${stem(meta.fileName)}.${mode}-${timing}`;
      const cases = list.map((c, i) => readCase(c, `${key}.cases[${i}]`, runId, meta, inputs));
      if (new Set(cases.map((c) => c.id)).size !== cases.length) fail(`${key}.cases`, "a case id appears twice");

      const summary = obj(block.summary, `${key}.summary`);
      const total = (f: (c: EvalCase) => number) => cases.reduce((n, c) => n + f(c), 0);
      const check = (name: string, got: number, path = `${key}.summary.${name}`, want = summary[name]) => {
        if (got !== num(want, path)) out.notes.push(`${key}: cases add up to ${got} ${name}, the summary says ${String(want)}.`);
      };
      check("correct", total((c) => c.correct ?? 0));
      check("expected", total((c) => c.expectedCount ?? 0));
      check("cases", cases.length);
      if (summary.no_memory !== undefined) fraction(summary.no_memory, `${key}.summary.no_memory`);

      // Built from the case ids and expected counts only, so the same questions match across files.
      const fingerprint = fnv1a(cases.map((c) => `${c.title}=${c.expectedCount}`).sort().join("\n"));
      out.runs.push(makeRun(
        {
          id: runId, name: `${meta.fileName} ${key}`, dataset: stem(meta.fileName), scoring: "challenge-score",
          description: `Real engine code with a scripted writer (no model): ${mode} writer, ${timing} extraction. Measures the pipeline only.`,
          format: "challenge-result@1", provenance: "offline_simulated", engine: "ninai",
        },
        meta, cases,
        { datasetFingerprint: fingerprint, configuration: { writerMode: mode, extractionTiming: timing, writer: "scripted (no model)" } },
      ));
      out.cases.push(...cases);
    }
    if (inputs.size === 0) out.notes.push("No challenge file joined: messages, expected and proposed memories are not available.");
    return out;
  },
};
