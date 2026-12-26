// unified-csv@1: the older 51-check comparison, one row per case.
import { NINAI_STAGES, type ChatSource, type EvalCase, type Language, type NinaiStage, type Provenance, type StageStatus } from "../contract";
import { emptyCase, fail, fnv1a, has, makeRun, MAX_CASES, MAX_STRING, ninaiStages, scopeForDomain, stem, type Obj } from "./guard";
import type { Format, Parsed } from "./types";

export const CSV_HEADER = "case_id,story,business,agent,";

export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [], field = "", quoted = false;
  const endField = () => {
    if (field.length > MAX_STRING) fail(`row ${rows.length + 1}`, "a field is too long");
    row.push(field);
    field = "";
  };
  const endRow = () => {
    endField();
    if (row.length > 1 || row[0] !== "") rows.push(row);
    row = [];
    if (rows.length > MAX_CASES + 1) fail("file", `more than ${MAX_CASES} cases`);
  };
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch !== '"') field += ch;
      else if (text[i + 1] === '"') { field += '"'; i++; }
      else quoted = false;
    } else if (ch === '"' && field === "") quoted = true;
    else if (ch === ",") endField();
    else if (ch === "\n") endRow();
    else if (ch !== "\r" || text[i + 1] !== "\n") field += ch;
  }
  if (quoted) fail("file", "a quoted field is never closed (truncated file?)");
  if (field !== "" || row.length) endRow();
  return rows;
}

const STATUS: Record<string, StageStatus> = {
  pass: "passed", fail: "failed", unknown: "not_instrumented", bypassed: "skipped", not_applicable: "not_applicable",
  "": "not_instrumented",
};
const COLUMNS: [string, NinaiStage][] = [
  ["extraction", "writer"], ["validation", "evidence_validation"], ["storage", "storage"], ["retrieval", "retrieval"],
  ["prompt", "reply_context"], ["first_draft", "reply_generation"], ["delivery", "reply_validation"],
];
const REQUIRED = ["case_id", "dataset", "language", "target_client", "final_pass", "ungraded", "reason_summary",
  "first_failure_stage", "downstream_failures", "leak_flags", "leak_unknown", "input_tokens", "output_tokens",
  "cost_inr", "calls", "agent", "latency_ms", ...COLUMNS.map(([c]) => c)];
const LANGUAGES: Record<string, Language> = { en: "en", ta: "ta", "ta-en": "ta-en", tanglish: "ta-en", mixed: "mixed" };

const CHAT_SOURCES: Record<string, ChatSource | null> = {
  historical_playground: "playground", connected_api: "connected_api", synthetic: "test_set", "": null,
};

/** Blank means not recorded. Number("") is 0, so it is never used on a blank. */
function number(v: string, p: string): number | null {
  if (v === "") return null;
  if (!/^\d+(\.\d+)?$/.test(v) || !Number.isFinite(Number(v))) return fail(p, `"${v}" is not a number`);
  return Number(v);
}

const stageOf = (column: string): NinaiStage | null => COLUMNS.find(([c]) => c === column)?.[1] ?? null;

function readRow(r: Obj & Record<string, string>, p: string, runId: string): EvalCase {
  const sourceId = r.case_id || fail(`${p}.case_id`, "is blank");
  if (!has(LANGUAGES, r.language)) fail(`${p}.language`, "unknown language");
  const client = r.target_client === "astrotamil" ? "jothidar" : r.target_client;
  const out = emptyCase({
    id: `${runId}:${sourceId}`, runId, scope: scopeForDomain(client, undefined),
    language: LANGUAGES[r.language], engine: "legacy", title: sourceId,
  });
  // The tenant comes from target_client; an agent id is set only when the row's own agent column names it.
  const agent = r.agent.toLowerCase();
  out.scope = { tenantId: out.scope.tenantId,
    agentId: agent === "anbu" ? "anbu" : agent === "jothidar ai" ? "jothidar-ai" : null };
  const source = r.dataset_source ?? "";
  if (!has(CHAT_SOURCES, source)) fail(`${p}.dataset_source`, `"${source}" is not a known chat source`);
  out.chatSource = CHAT_SOURCES[source];
  if (!["true", "false", ""].includes(r.final_pass)) fail(`${p}.final_pass`, "expected true, false or blank");
  out.grade = r.ungraded === "true" || r.final_pass === "" ? "not_evaluated" : r.final_pass === "true" ? "passed" : "failed";

  const known: Partial<Record<NinaiStage, [StageStatus, string | null]>> = {};
  for (const [column, stage] of COLUMNS) {
    if (!has(STATUS, r[column])) fail(`${p}.${column}`, "unknown stage value");
    known[stage] = [STATUS[r[column]], null];
  }
  const final: StageStatus = out.grade === "passed" ? "passed" : out.grade === "failed" ? "failed" : "not_instrumented";
  known.final_reply = [final, r.reason_summary || null];
  out.caseStages = ninaiStages(known);
  if (out.caseStages.length !== NINAI_STAGES.length) fail(p, "stage list is incomplete");

  const first = stageOf(r.first_failure_stage);
  if (first && out.grade === "failed") {
    out.attribution = {
      stage: first, between: null, confidence: "confirmed",
      explanation: r.reason_summary || "The source file names this as the first failing stage.",
      evidence: [`first_failure_stage = ${r.first_failure_stage}`],
      downstream: r.downstream_failures.split(";").map(stageOf).filter((s): s is NinaiStage => s !== null),
    };
  }
  // Leak columns name privacy leaks. Any check listed as unknown leaves the result unknown.
  out.replyChecks.unsafe = r.leak_flags ? true : r.leak_unknown ? null : false;
  out.usage = {
    calls: number(r.calls, `${p}.calls`),
    tokens: { input: number(r.input_tokens, `${p}.input_tokens`), output: number(r.output_tokens, `${p}.output_tokens`), cached: null },
    costInr: number(r.cost_inr, `${p}.cost_inr`), latencyMs: number(r.latency_ms, `${p}.latency_ms`),
  };
  return out;
}

export const csvFormat: Format = {
  id: "unified-csv",
  version: 1,
  label: "Unified 51-check CSV",
  detect: (value) => typeof value === "string" && value.startsWith(CSV_HEADER),
  parse(value, meta): Parsed {
    const [header, ...rows] = parseCsv(String(value));
    for (const name of REQUIRED) if (!header.includes(name)) fail(`header.${name}`, "column is missing");
    if (!rows.length) fail("file", "no rows");
    const records = rows.map((cells, i) => {
      if (cells.length !== header.length) fail(`row ${i + 2}`, `has ${cells.length} fields, expected ${header.length}`);
      return Object.fromEntries(header.map((h, j) => [h, cells[j]])) as Record<string, string>;
    });
    const out: Parsed = { runs: [], cases: [], operations: [], notes: [] };
    for (const dataset of Array.from(new Set(records.map((r) => r.dataset)))) {
      const provenance: Provenance = dataset === "anbu_real" ? "real_model"
        : dataset.startsWith("synthetic") ? "synthetic_demo"
        : fail("dataset", `"${dataset}" is neither anbu_real nor synthetic, so its origin is unknown`);
      const runId = `${stem(meta.fileName)}.${dataset}`;
      const cases = records.flatMap((r, i) => (r.dataset === dataset ? [readRow(r, `row ${i + 2}`, runId)] : []));
      if (new Set(cases.map((c) => c.id)).size !== cases.length) fail("case_id", "a case id appears twice");
      out.runs.push(makeRun(
        {
          id: runId, name: `${meta.fileName} ${dataset}`, dataset, scoring: "historical-51-check", engine: "legacy",
          description: "Older end-to-end reply checks on the previous memory system.", format: "unified-csv@1", provenance,
        },
        meta, cases, { datasetFingerprint: fnv1a(cases.map((c) => c.title).sort().join("\n")) },
      ));
      out.cases.push(...cases);
    }
    out.notes.push("Leak columns are reported under 'unsafe'; prompt leak was not a column and stays unknown.");
    return out;
  },
};
