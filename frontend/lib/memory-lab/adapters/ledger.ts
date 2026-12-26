// Spend ledgers. Only named fields are read, so raw replies, vectors, prompts and headers never get through.
import type { Budget, Engine, ReservationState, SpendOperation, Tokens } from "../contract";
import { arr, bool, fail, has, isObj, MAX_CASES, num, obj, optNum, optStr, safeJson, SHARED, str, type Obj } from "./guard";
import type { Format, ImportMeta_, Parsed } from "./types";

const STATES: ReservationState[] = ["reserved", "settled", "released_unbilled", "unresolved", "overrun"];
const ENGINES: Record<string, Engine> = { ninai: "ninai", mem0_native: "mem0_oss", mem0_custom: "mem0_oss" };

const first = (o: Obj, keys: string[], p: string): number | null => {
  const key = keys.find((k) => o[k] !== undefined && o[k] !== null);
  return key ? num(o[key], `${p}.${key}`) : null;
};

function tokens(usage: unknown, p: string): Tokens {
  const u = usage === undefined || usage === null ? {} : obj(typeof usage === "string" ? safeJson(usage) : usage, p);
  const details = isObj(u.prompt_tokens_details) ? u.prompt_tokens_details : {};
  return {
    input: first(u, ["input_tokens", "prompt_tokens", "prompt_token_count", "embedding_tokens"], p),
    output: first(u, ["output_tokens", "completion_tokens", "candidates_token_count"], p),
    cached: first(u, ["cached_tokens", "cached_content_token_count"], p) ?? first(details, ["cached_tokens"], p),
  };
}

const isoFromEpoch = (v: unknown, p: string): string | null => {
  if (v === undefined || v === null) return null;
  const date = new Date(num(v, p) * 1000);
  return Number.isNaN(date.getTime()) ? fail(p, "not a valid time") : date.toISOString();
};

const operation = (o: Pick<SpendOperation, "id" | "operationId" | "engine" | "kind" | "modelId" | "provider" | "state" | "tokens">,
  meta: ImportMeta_): SpendOperation => ({
  scope: { ...(meta.defaultScope ?? SHARED) }, runId: null, caseId: null, isRetry: false, estimatedUsd: null,
  actualUsd: null, latencyMs: null, errorCode: null, httpStatus: null, createdAt: null, updatedAt: null,
  provenance: "real_model", ...o,
});

function rows(value: unknown, path: string): Obj[] {
  const list = arr(value, path);
  if (list.length > MAX_CASES) fail(path, `more than ${MAX_CASES} rows`);
  return list.map((r, i) => obj(r, `${path}[${i}]`));
}

const RETRY_NOTE = "The ledger does not record retries; the retry flag is not meaningful.";

export const spendLedgerFormat: Format = {
  id: "spend-ledger",
  version: 1,
  label: "Spend ledger export",
  detect: (v) => isObj(v) && Array.isArray(v.reservations) && Array.isArray(v.budgets),
  parse(value, meta): Parsed {
    const file = obj(value, "file");
    const operations = rows(file.reservations, "reservations").map((r, i) => {
      const p = `reservations[${i}]`;
      const engine = str(r.engine, `${p}.engine`);
      if (!has(ENGINES, engine)) fail(`${p}.engine`, "unknown engine");
      const kind = str(r.kind, `${p}.kind`);
      if (kind !== "writer" && kind !== "embedding") fail(`${p}.kind`, "expected writer or embedding");
      const state = str(r.state, `${p}.state`) as ReservationState;
      if (!STATES.includes(state)) fail(`${p}.state`, "unknown state");
      const id = str(r.reservation_id, `${p}.reservation_id`);
      return {
        ...operation({
          id, operationId: optStr(r.operation_id, `${p}.operation_id`) ?? id, engine: ENGINES[engine],
          kind: kind as "writer" | "embedding", modelId: str(r.model_id, `${p}.model_id`),
          provider: str(r.provider, `${p}.provider`), state, tokens: tokens(r.usage_json, `${p}.usage_json`),
        }, meta),
        estimatedUsd: optNum(r.estimated_usd, `${p}.estimated_usd`),
        actualUsd: optNum(r.actual_usd, `${p}.actual_usd`),
        errorCode: optStr(r.error_code, `${p}.error_code`), httpStatus: optNum(r.http_status, `${p}.http_status`),
        createdAt: isoFromEpoch(r.created_at, `${p}.created_at`), updatedAt: isoFromEpoch(r.updated_at, `${p}.updated_at`),
      };
    });
    // SQLite has no booleans: 0 and 1 are accepted.
    const flag = (v: unknown, p: string) => (v === 0 ? false : v === 1 ? true : bool(v, p));
    const budgets: Budget[] = rows(file.budgets, "budgets").map((b, i) => {
      const p = `budgets[${i}]`;
      return {
        key: str(b.budget_key, `${p}.budget_key`), tenantId: (meta.defaultScope ?? SHARED).tenantId,
        capUsd: num(b.cap_usd, `${p}.cap_usd`), haltOnUnresolved: flag(b.halt_on_unresolved, `${p}.halt_on_unresolved`),
        halted: flag(b.halted, `${p}.halted`), haltReason: optStr(b.halt_reason, `${p}.halt_reason`), provenance: "real_model",
      };
    });
    return { runs: [], cases: [], operations, budgets, notes: [RETRY_NOTE, "The ledger has no tenant column."] };
  },
};

const kindOf = (v: string): SpendOperation["kind"] | null =>
  /embed/i.test(v) ? "embedding" : /reply|chat/i.test(v) ? "reply" : /writer|write|extract/i.test(v) ? "writer" : null;

export const legacyLedgerFormat: Format = {
  id: "legacy-ledger",
  version: 1,
  label: "Legacy spend rows",
  detect: (v) => Array.isArray(v) && isObj(v[0]) && has(v[0], "idx") && has(v[0], "units"),
  parse(value, meta): Parsed {
    const notes = ["The unit of 'units' is unknown, so cost is left unknown.", RETRY_NOTE];
    let skipped = 0;
    const operations = rows(value, "rows").flatMap((r, i) => {
      const p = `rows[${i}]`;
      const kind = kindOf(str(r.kind, `${p}.kind`));
      if (!kind) { skipped++; return []; }
      const id = String(typeof r.id === "number" ? r.id : str(r.id, `${p}.id`));
      const settled = r.ok === true && r.reconciled === true;
      const count = (v: unknown, q: string) => (typeof v === "number" ? num(v, q) : null);
      const op = operation({
        id, operationId: id, engine: "legacy", kind, modelId: str(r.model, `${p}.model`), provider: "unknown",
        state: settled ? "settled" : "unresolved",
        tokens: { input: count(r.input, `${p}.input`), output: count(r.output, `${p}.output`), cached: null },
      }, meta);
      const tenant = optStr(r.tenant_id, `${p}.tenant_id`);
      if (tenant) op.scope = { tenantId: tenant, agentId: null };
      return [op];
    });
    if (skipped) notes.push(`${skipped} rows of an unknown kind were left out.`);
    return { runs: [], cases: [], operations, notes };
  },
};

export const lunaLedgerFormat: Format = {
  id: "luna-ledger",
  version: 1,
  label: "Luna writer spend rows",
  detect: (v) => Array.isArray(v) && isObj(v[0]) && has(v[0], "writer") && has(v[0], "reserve"),
  parse(value, meta): Parsed {
    let unknownState = 0, skipped = 0;
    const operations = rows(value, "rows").flatMap((r, i) => {
      const p = `rows[${i}]`;
      const kind = kindOf(str(r.kind, `${p}.kind`));
      if (!kind) { skipped++; return []; }
      const id = String(typeof r.id === "number" ? r.id : str(r.id, `${p}.id`));
      let state = str(r.state, `${p}.state`) as ReservationState;
      if (!STATES.includes(state)) { state = "unresolved"; unknownState++; }
      const usage = r.usage === undefined || r.usage === null ? {} : obj(r.usage, `${p}.usage`);
      return [{
        ...operation({
          id, operationId: id, engine: "ninai", kind, modelId: str(r.model, `${p}.model`),
          provider: optStr(r.provider, `${p}.provider`) ?? "unknown", state, tokens: tokens(usage, `${p}.usage`),
        }, meta),
        actualUsd: optNum(usage.cost, `${p}.usage.cost`),
        createdAt: typeof r.ts === "string" ? r.ts : isoFromEpoch(r.ts, `${p}.ts`),
      }];
    });
    const notes = ["The units of 'units', 'reserve' and 'elapsed' are unknown; cost comes from usage.cost only.", RETRY_NOTE];
    if (unknownState) notes.push(`${unknownState} rows had an unrecognised state and are shown as unresolved.`);
    if (skipped) notes.push(`${skipped} rows of an unknown kind were left out.`);
    return { runs: [], cases: [], operations, notes };
  },
};
