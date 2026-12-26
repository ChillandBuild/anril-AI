// Hand-written guards. Every failure names the path of the bad field.
import { NINAI_STAGES, type EvalCase, type EvalRun, type NinaiStage, type StageEvent, type StageStatus, type TenantScope } from "../contract";

export const MAX_STRING = 20_000;
export const MAX_CASES = 5_000;

export class BadInput extends Error {}
export const fail = (path: string, what: string): never => {
  throw new BadInput(`${path}: ${what}`);
};

export type Obj = Record<string, unknown>;
export const has = (o: object, k: string): boolean => Object.prototype.hasOwnProperty.call(o, k);
export const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
export const obj = (v: unknown, p: string): Obj => (isObj(v) ? v : fail(p, "expected an object"));
export const arr = (v: unknown, p: string): unknown[] => (Array.isArray(v) ? v : fail(p, "expected a list"));
export const str = (v: unknown, p: string): string => (typeof v === "string" ? v : fail(p, "expected text"));
export const num = (v: unknown, p: string): number =>
  typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : fail(p, "expected a number of 0 or more");
export const bool = (v: unknown, p: string): boolean => (typeof v === "boolean" ? v : fail(p, "expected true or false"));
export const optStr = (v: unknown, p: string): string | null => (v === undefined || v === null ? null : str(v, p));
export const optNum = (v: unknown, p: string): number | null => (v === undefined || v === null ? null : num(v, p));
export const optBool = (v: unknown, p: string): boolean | null => (v === undefined || v === null ? null : bool(v, p));
export const strList = (v: unknown, p: string): string[] => arr(v, p).map((x, i) => str(x, `${p}[${i}]`));

const BANNED_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function check(value: unknown, path: string, depth: number): void {
  if (depth > 100) fail(path, "is nested too deeply");
  if (typeof value === "number" && !Number.isFinite(value)) fail(path, "number is not finite");
  if (typeof value === "string" && value.length > MAX_STRING) fail(path, `text is longer than ${MAX_STRING} characters`);
  if (Array.isArray(value)) value.forEach((v, i) => check(v, `${path}[${i}]`, depth + 1));
  else if (isObj(value)) {
    for (const key of Object.keys(value)) {
      const next = path === "file" ? key : `${path}.${key}`;
      if (BANNED_KEYS.has(key)) fail(next, "this key name is not allowed");
      check(value[key], next, depth + 1);
    }
  }
}

export function safeJson(text: string): unknown {
  const value: unknown = JSON.parse(text);
  check(value, "file", 0);
  return value;
}

/** FNV-1a, 32 bit. Only used to tell two datasets apart. */
export function fnv1a(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 0x01000193) >>> 0;
  return h.toString(16).padStart(8, "0");
}

export const SHARED: TenantScope = { tenantId: "shared", agentId: null };

export function scopeForDomain(domain: string | null, fallback: TenantScope | undefined): TenantScope {
  if (domain === "kelir") return { tenantId: "kelir", agentId: "anbu" };
  if (domain === "jothidar") return { tenantId: "astrotamil", agentId: "jothidar-ai" };
  return { ...(fallback ?? SHARED) };
}

export function stageEvent(stage: NinaiStage, status: StageStatus, summary: string | null = null): StageEvent {
  return {
    stage, status, summary, input: null, output: null, evidence: [], modelId: null, latencyMs: null, tokens: null,
    costInr: null, retries: null, error: null, decision: null, rejectionReason: null, billingOperationId: null, at: null,
  };
}

export function ninaiStages(known: Partial<Record<NinaiStage, [StageStatus, string | null]>> = {}): StageEvent[] {
  return NINAI_STAGES.map((s) => {
    const k = known[s];
    return k ? stageEvent(s, k[0], k[1]) : stageEvent(s, "not_instrumented");
  });
}

type CaseBase = Pick<EvalCase, "id" | "runId" | "scope" | "language" | "engine" | "title">;

/** A case where nothing is recorded yet: every unknown is null and the grade is not a pass. */
export function emptyCase(base: CaseBase): EvalCase {
  return {
    ...base, chatSource: null,
    messages: null, traces: null, memories: null, expected: null, forbidden: null, problems: [],
    correct: null, expectedCount: null, grade: "not_evaluated", criteria: null, expectedReply: null,
    draftReply: null, finalReply: null, caseStages: ninaiStages(), attribution: null, adjudications: [], categories: {},
    usage: { calls: null, tokens: { input: null, output: null, cached: null }, costInr: null, latencyMs: null },
    replyChecks: { unsafe: null, promptLeak: null, usedMemory: null, fluency: null, naturalness: null, persona: null },
  };
}

type RunBase = Pick<EvalRun, "id" | "name" | "description" | "dataset" | "scoring" | "format" | "provenance" | "engine">;

export function makeRun(
  base: RunBase,
  meta: { path: string; sha256: string | null; kind: EvalRun["source"]["kind"] },
  cases: EvalCase[],
  extra: Partial<EvalRun> = {},
): EvalRun {
  return {
    ...base,
    datasetFingerprint: null, writerModel: null, replyModel: null, configuration: {}, sequence: null, startedAt: null,
    status: "completed", statusReason: null,
    source: { path: meta.path, sha256: meta.sha256, kind: meta.kind },
    tenantIds: Array.from(new Set(cases.map((c) => c.scope.tenantId))).sort(),
    ...extra,
  };
}

export const stem = (fileName: string): string => fileName.replace(/\.[^.]*$/, "");
