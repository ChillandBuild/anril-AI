// Filters of the Evaluation Explorer. All state comes from the address, so anything unknown is ignored, not trusted.
import { attributeFailure } from "./attribution";
import type {
  Attribution, ChatSource, EvalCase, EvalRun, Grade, Language, MemoryCategory, Metric, Severity, StageId,
} from "./contract";
import {
  CATEGORY_LABEL, CHAT_SOURCE_LABEL, ENGINE_LABEL, GRADE_LABEL, LANGUAGE_LABEL, PROVENANCE_LABEL, SEVERITY_LABEL, STAGE_LABEL,
} from "./labels";
import { modelLabel } from "./registry";

/** A failure whose evidence does not name one step. */
export const UNNAMED_STAGE = "unnamed";

/** Address value standing for "the source does not record it". */
export const NOT_RECORDED = "none";

export interface CaseFilters {
  grade: Grade | null;
  chatSource: ChatSource | typeof NOT_RECORDED | null;
  language: Language | null;
  category: MemoryCategory | null;
  stage: StageId | typeof UNNAMED_STAGE | null;
  severity: Severity | null;
  problem: string | null;
  /** A metric id of this run: only the cases behind it that did not pass. */
  metric: string | null;
}

export const CASE_FILTER_KEYS = ["grade", "chatSource", "language", "category", "stage", "severity", "problem", "metric"] as const;
export const NO_FILTERS: CaseFilters = {
  grade: null, chatSource: null, language: null, category: null, stage: null, severity: null, problem: null, metric: null,
};

const known = <T extends string>(table: Record<T, unknown>, v: string | undefined): T | null =>
  v !== undefined && Object.hasOwn(table, v) ? (v as T) : null;

export function parseFilters(params: Record<string, string>, cases: EvalCase[], metrics: Metric[]): CaseFilters {
  const problem = params.problem;
  return {
    grade: known(GRADE_LABEL, params.grade),
    chatSource: known(CHAT_SOURCE_LABEL, params.chatSource),
    language: known(LANGUAGE_LABEL, params.language),
    category: known(CATEGORY_LABEL, params.category),
    stage: params.stage === UNNAMED_STAGE ? UNNAMED_STAGE : known(STAGE_LABEL, params.stage),
    severity: known(SEVERITY_LABEL, params.severity),
    problem: cases.some((c) => c.problems.some((p) => p.kind === problem)) ? problem : null,
    metric: metrics.some((m) => m.id === params.metric) ? params.metric : null,
  };
}

export const attributionOf = (c: EvalCase): Attribution | null => c.attribution ?? attributeFailure(c);

export function caseCategories(c: EvalCase): MemoryCategory[] {
  const all = [
    ...Object.keys(c.categories),
    ...(c.expected ?? []).map((e) => e.category),
  ];
  return (Object.keys(CATEGORY_LABEL) as MemoryCategory[]).filter((k) => all.includes(k));
}

const SEVERITY_ORDER: Severity[] = ["critical", "high", "medium", "low"];
export const worstSeverity = (c: EvalCase): Severity | null =>
  SEVERITY_ORDER.find((s) => c.problems.some((p) => p.severity === s)) ?? null;

/** "Not evaluated" is no opinion, so it never counts as disagreeing. */
export function reviewersDisagree(c: EvalCase): boolean {
  const grades = [c.grade, ...c.adjudications.map((a) => a.grade)].filter((g) => g !== "not_evaluated");
  return new Set(grades).size > 1;
}

export function filterCases(cases: EvalCase[], f: CaseFilters, metrics: Metric[]): EvalCase[] {
  const behind = f.metric ? metrics.find((m) => m.id === f.metric)?.failingCaseIds ?? [] : null;
  return cases.filter((c) => {
    if (f.grade && c.grade !== f.grade) return false;
    if (f.chatSource && (c.chatSource ?? NOT_RECORDED) !== f.chatSource) return false;
    if (f.language && c.language !== f.language) return false;
    if (f.category && !caseCategories(c).includes(f.category)) return false;
    if (f.severity && !c.problems.some((p) => p.severity === f.severity)) return false;
    if (f.problem && !c.problems.some((p) => p.kind === f.problem)) return false;
    if (behind && !behind.includes(c.id)) return false;
    if (f.stage) {
      const a = attributionOf(c);
      if (!a) return false;
      if (f.stage === UNNAMED_STAGE ? a.stage !== null : a.stage !== f.stage) return false;
    }
    return true;
  });
}

// ---------------------------------------------------------------- runs

export const RUN_FILTERS = [
  { param: "rEngine", label: "Engine", value: (r: EvalRun) => r.engine, text: (v: string) => ENGINE_LABEL[v as EvalRun["engine"]] },
  { param: "rDataset", label: "Dataset", value: (r: EvalRun) => r.dataset, text: (v: string) => v },
  { param: "rWriter", label: "Writer mode", value: (r: EvalRun) => r.configuration.writerMode ?? "", text: (v: string) => v },
  { param: "rTiming", label: "Extraction timing", value: (r: EvalRun) => r.configuration.extractionTiming ?? "", text: (v: string) => v },
  { param: "rWriterModel", label: "Writer model", value: (r: EvalRun) => r.writerModel ?? "", text: modelLabel },
  { param: "rReplyModel", label: "Reply model", value: (r: EvalRun) => r.replyModel ?? "", text: modelLabel },
  {
    param: "rProvenance", label: "Kind of result", value: (r: EvalRun) => r.provenance,
    text: (v: string) => PROVENANCE_LABEL[v as EvalRun["provenance"]],
  },
] as const;

const runValue = (f: (typeof RUN_FILTERS)[number], r: EvalRun) => f.value(r) || NOT_RECORDED;

export function runFilterOptions(runs: EvalRun[], f: (typeof RUN_FILTERS)[number]): { value: string; label: string }[] {
  return Array.from(new Set(runs.map((r) => runValue(f, r)))).map((v) => ({
    value: v, label: v === NOT_RECORDED ? "Not recorded" : f.text(v),
  }));
}

export function filterRuns(runs: EvalRun[], params: Record<string, string>): EvalRun[] {
  const active = RUN_FILTERS.filter((f) => runs.some((r) => runValue(f, r) === params[f.param]));
  return runs.filter((r) => active.every((f) => runValue(f, r) === params[f.param]));
}
