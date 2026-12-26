// Memory settings as a local draft. The rules mirror MemoryConfig in the memory registry. Nothing here can reach a
// customer: a draft lives in this browser and leaves only as a file the developer downloads.
import type { Engine, MemoryCategory } from "./contract";
import { REGISTRY } from "./registry";

export const DRAFT_VERSION = "memory-lab-draft-1";
const CATEGORIES: MemoryCategory[] = ["semantic", "episodic", "procedural"];

export interface ConfigDraft {
  version: typeof DRAFT_VERSION;
  name: string;
  engine: Exclude<Engine, "legacy">;
  replyModel: string;
  /** Ninai settings. Kept, but unused, while the engine is Mem0. */
  writerMode: "single" | "specialised";
  writerModel: string;
  specialisedWriters: Record<MemoryCategory, string>;
  extractionMode: "single" | "batch" | "hybrid";
  batchSize: number;
  inactivitySeconds: number;
  maxWaitSeconds: number;
  /** Mem0 settings. */
  nativeWriterModel: string;
  advisoryClassification: boolean;
}

const FIRST_WRITER = "deepseek/deepseek-v4.1-flash-1214";

export function defaultDraft(engine: ConfigDraft["engine"] = "mem0_oss"): ConfigDraft {  // Mem0 production default
  return {
    version: DRAFT_VERSION, name: "New draft", engine, replyModel: REGISTRY.replyModels[0].id,
    writerMode: "single", writerModel: FIRST_WRITER,
    specialisedWriters: { semantic: FIRST_WRITER, episodic: FIRST_WRITER, procedural: "anthropic/claude-haiku-5.5" },
    extractionMode: "hybrid", batchSize: 5, inactivitySeconds: 5, maxWaitSeconds: 40,
    nativeWriterModel: FIRST_WRITER, advisoryClassification: false,
  };
}

/** A new draft starts on the only engine a new agent can use. */
export const newDraft = (): ConfigDraft => defaultDraft("mem0_oss");

/** Ninai is listed only while an old Ninai draft is open. */
export const draftEngines = (current: ConfigDraft["engine"]): ConfigDraft["engine"][] =>
  current === "ninai" ? ["ninai", "mem0_oss"] : ["mem0_oss"];

const isWriter = (id: unknown) => REGISTRY.writers.some((m) => m.id === id && m.enabled);

/** Plain-English reasons this draft could not run. Empty = valid. */
export function draftErrors(d: ConfigDraft): string[] {
  const e: string[] = [];
  if (!d.name.trim()) e.push("Give the draft a name.");
  if (!REGISTRY.replyModels.some((m) => m.id === d.replyModel && m.enabled)) e.push("The reply model is not in the registry.");
  if (d.engine === "mem0_oss") {
    if (!isWriter(d.nativeWriterModel)) e.push("The Mem0 extraction model is not in the registry.");
    return e;
  }
  if (d.writerMode === "single" && !isWriter(d.writerModel)) e.push("The memory writer is not in the registry.");
  if (d.writerMode === "specialised") {
    for (const c of CATEGORIES) if (!isWriter(d.specialisedWriters[c])) e.push(`The ${c} writer is not in the registry.`);
  }
  if (d.extractionMode !== "single") {
    if (!Number.isInteger(d.batchSize) || d.batchSize < 2 || d.batchSize > 50) e.push("Batch size must be a whole number from 2 to 50.");
    if (!(d.inactivitySeconds >= 1 && d.inactivitySeconds <= 600)) e.push("The quiet time must be 1 to 600 seconds.");
    if (!(d.maxWaitSeconds >= d.inactivitySeconds && d.maxWaitSeconds <= 3600)) e.push("The longest wait must be at least the quiet time, and at most 3,600 seconds.");
  }
  return e;
}

/** Things that are allowed but worth knowing. */
export function draftWarnings(d: ConfigDraft): string[] {
  const used = d.engine === "mem0_oss" ? [d.nativeWriterModel]
    : d.writerMode === "single" ? [d.writerModel] : CATEGORIES.map((c) => d.specialisedWriters[c]);
  const w = Array.from(new Set(used)).flatMap((id) => {
    const m = REGISTRY.writers.find((x) => x.id === id);
    if (!m) return [];
    return m.pricing.inputUsdPer1m === null ? [`${m.label} has no price on record, so its cost cannot be estimated.`] : [];
  });
  w.push("No writer model has passed a live evaluation yet, so none is marked production ready.");
  if (d.engine === "mem0_oss" && d.advisoryClassification) w.push("Classification only adds a label. It never changes what Mem0 stores or how it ranks.");
  return w;
}

const SECRET_KEY = /key|token|secret|password|authori[sz]ation|credential|bearer/i;

/** Reads a draft file. Only known fields are copied, so nothing unexpected (or secret) comes in with it. */
export function importDraft(text: string): { ok: true; draft: ConfigDraft } | { ok: false; errors: string[] } {
  if (text.length > 20_000) return { ok: false, errors: ["This file is too big to be a draft."] };
  let v: unknown;
  try { v = JSON.parse(text); } catch { return { ok: false, errors: ["This is not a valid JSON file."] }; }
  if (typeof v !== "object" || v === null || Array.isArray(v)) return { ok: false, errors: ["This file is not a Memory Lab draft."] };
  const o = v as Record<string, unknown>;
  if (o.version !== DRAFT_VERSION) return { ok: false, errors: [`Expected version ${DRAFT_VERSION}.`] };
  const secret = Object.keys(o).find((k) => SECRET_KEY.test(k));
  if (secret) return { ok: false, errors: [`Remove "${secret.slice(0, 40)}" first: a draft must not hold keys or passwords.`] };
  const base = defaultDraft();
  const errors: string[] = [];
  const known = new Set(Object.keys(base));
  for (const k of Object.keys(o)) if (!known.has(k)) errors.push(`Unknown field: ${k.slice(0, 40)}.`);
  for (const k of Object.keys(base) as (keyof ConfigDraft)[]) {
    if (!Object.hasOwn(o, k)) errors.push(`Missing field: ${k}.`);
    else if (typeof o[k] !== typeof base[k] || o[k] === null) errors.push(`Wrong type: ${k}.`);
  }
  if (errors.length) return { ok: false, errors };
  if (!["ninai", "mem0_oss"].includes(o.engine as string)) errors.push("Unknown engine.");
  if (!["single", "specialised"].includes(o.writerMode as string)) errors.push("Unknown writer mode.");
  if (!["single", "batch", "hybrid"].includes(o.extractionMode as string)) errors.push("Unknown extraction mode.");
  const sw = o.specialisedWriters as Record<string, unknown>;
  if (Object.keys(sw).sort().join() !== [...CATEGORIES].sort().join() || Object.values(sw).some((x) => typeof x !== "string")) {
    errors.push("Specialised writers need exactly: semantic, episodic, procedural.");
  }
  if (errors.length) return { ok: false, errors };
  const draft = o as unknown as ConfigDraft;
  const bad = draftErrors(draft);
  return bad.length ? { ok: false, errors: bad } : { ok: true, draft: { ...draft, name: draft.name.slice(0, 80) } };
}

export const exportDraft = (d: ConfigDraft) => JSON.stringify(d, null, 2);
