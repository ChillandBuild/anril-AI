import type { Attribution, Budget, EvalCase, EvalRun, SourceFile, SpendOperation, TenantScope } from "../contract";

export interface ImportMeta_ {
  fileName: string;
  path: string;
  sha256: string | null;
  kind: SourceFile["kind"];
  defaultScope?: TenantScope;
  /** Parsed challenge file, joined to challenge results by case id. */
  challenge?: unknown;
  /** Case id -> domain, when the challenge itself is not available. */
  domains?: Record<string, string>;
}

export type ParsedArtifact =
  | {
      ok: true;
      format: string;
      runs: EvalRun[];
      cases: EvalCase[];
      operations: SpendOperation[];
      notes: string[];
      /** Only spend ledgers have budgets. */
      budgets?: Budget[];
    }
  | { ok: false; errors: string[] };

export interface Parsed {
  runs: EvalRun[];
  cases: EvalCase[];
  operations: SpendOperation[];
  notes: string[];
  budgets?: Budget[];
}

export interface Format {
  id: string;
  version: number;
  label: string;
  detect(value: unknown): boolean;
  parse(value: unknown, meta: ImportMeta_): Parsed;
}

export type Attributions = Record<string, Attribution>;
