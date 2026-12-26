// stage-diagnosis@1: a helper agent's written reading of failing cases. Suspicion, not a recorded trace.
import type { Attribution, NinaiStage } from "../contract";
import { fail, has, isObj, MAX_CASES, obj, str, strList } from "./guard";
import type { Attributions, Format, Parsed } from "./types";

const STAGES: Record<string, NinaiStage | null> = {
  writer_proposal: "writer", evidence_validation: "evidence_validation", certainty: "certainty_validation",
  classification: "proposals", correction: "correction_handling", persistence: "storage", routing: "eligibility",
  scorer: null, subject_resolution: "conflict_reconciliation", temporal: "certainty_validation",
};

export const stageFor = (name: string): NinaiStage | null => (has(STAGES, name) ? STAGES[name] : null);

export function readStageDiagnosis(value: unknown): Attributions {
  const cases = obj(obj(value, "diagnosis").cases, "cases");
  const entries = Object.entries(cases);
  if (entries.length > MAX_CASES) fail("cases", `more than ${MAX_CASES} cases`);
  return Object.fromEntries(entries.map(([id, raw]): [string, Attribution] => {
    const p = `cases.${id}`;
    const c = obj(raw, p);
    const primary = str(c.primary_stage, `${p}.primary_stage`);
    if (!has(STAGES, primary)) fail(`${p}.primary_stage`, `unknown stage "${primary}"`);
    const summary = str(c.summary, `${p}.summary`);
    const secondary = strList(c.secondary_stages ?? [], `${p}.secondary_stages`);
    const stage = STAGES[primary];
    return [id, {
      stage, between: null, confidence: "suspected",
      explanation: primary === "scorer" ? `The scorer, not the memory engine: ${summary}` : summary,
      evidence: ["A helper agent's written diagnosis, not a recorded trace.", `primary_stage = ${primary}`],
      downstream: Array.from(new Set(secondary.map(stageFor).filter((s): s is NinaiStage => s !== null && s !== stage))),
    }];
  }));
}

/** Cases the file says differ from single/single in another mode; its diagnosis does not cover those. */
export function readModeDiffs(value: unknown): Record<string, string[]> {
  const diffs = obj(obj(value, "diagnosis").mode_diffs_vs_single_single, "mode_diffs_vs_single_single");
  return Object.fromEntries(Object.entries(diffs).map(([mode, list]) => {
    if (!Array.isArray(list)) fail(`mode_diffs_vs_single_single.${mode}`, "expected a list");
    return [mode, (list as unknown[]).map((d, i) => str(obj(d, `${mode}[${i}]`).id, `${mode}[${i}].id`))];
  }));
}

export const diagnosisFormat: Format = {
  id: "stage-diagnosis",
  version: 1,
  label: "Stage diagnosis",
  detect: (v) => isObj(v) && isObj(v.cases) && has(v, "bucket_counts"),
  parse(value): Parsed {
    const n = Object.keys(readStageDiagnosis(value)).length;
    return {
      runs: [], cases: [], operations: [],
      notes: [`Diagnosis for ${n} cases. It has no results of its own and is applied to the run it was written about.`],
    };
  },
};
