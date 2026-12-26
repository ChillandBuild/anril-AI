import type { CatalogPayload, PickerOption, PresetEntry } from "@/lib/agentConfigApi";
import type { ConfigProposal } from "@/lib/configChangesApi";
import type { CostState, LiveSetup, SetupChoice, SetupRole, SetupSide, SetupSideState } from "@/lib/playgroundSetupsApi";
import { presetPicks } from "@/components/agents/createAgent";

/** Pure rules for "Try other models". Nothing here talks to the server. */

export const TESTING_ONLY = "Testing only. Your live agent is unchanged.";
export const NOT_KNOWN = "Not known";

/** A test box as it is being filled. "" / null = nothing picked yet. */
export interface Draft {
  engine: string;
  writer_model_id: string;
  reply_model_id: string;
  fallback: string[] | null;
}

export const EMPTY_DRAFT: Draft = { engine: "", writer_model_id: "", reply_model_id: "", fallback: null };

export function draftFrom(c: SetupChoice): Draft {
  return { engine: c.engine, writer_model_id: c.writer_model_id, reply_model_id: c.reply_model_id, fallback: [...c.reply_fallback_chain] };
}

export function isComplete(d: Draft, allowFallbacks: boolean): boolean {
  return !!d.engine && !!d.writer_model_id && !!d.reply_model_id && (!allowFallbacks || d.fallback !== null);
}

export function choiceOf(d: Draft, allowFallbacks: boolean): SetupChoice {
  return {
    engine: d.engine,
    writer_model_id: d.writer_model_id,
    reply_model_id: d.reply_model_id,
    reply_fallback_chain: allowFallbacks ? d.fallback ?? [] : [],
  };
}

const sameList = (a: string[], b: string[]) => a.length === b.length && a.every((x, i) => x === b[i]);

/** True as soon as any filled box differs from live. An empty box is not a difference. */
export function differsFromLive(d: Draft, live: LiveSetup, allowFallbacks: boolean): boolean {
  return (
    (!!d.engine && d.engine !== live.engine) ||
    (!!d.writer_model_id && d.writer_model_id !== live.writer_model_id) ||
    (!!d.reply_model_id && d.reply_model_id !== live.reply_model_id) ||
    (allowFallbacks && d.fallback !== null && !sameList(d.fallback, live.reply_fallback_chain))
  );
}

export function sameChoice(a: SetupChoice, b: SetupChoice): boolean {
  return (
    a.engine === b.engine &&
    a.writer_model_id === b.writer_model_id &&
    a.reply_model_id === b.reply_model_id &&
    sameList(a.reply_fallback_chain, b.reply_fallback_chain)
  );
}

/** Only the fields that differ from live, for the review. Fallback is left out when the client may not use one. */
export function proposalFor(choice: SetupChoice, live: LiveSetup, allowFallbacks: boolean): ConfigProposal {
  const out: ConfigProposal = {};
  if (choice.engine !== live.engine) out.engine = choice.engine;
  if (choice.writer_model_id !== live.writer_model_id) out.writer_model_id = choice.writer_model_id;
  if (choice.reply_model_id !== live.reply_model_id) out.reply_model_id = choice.reply_model_id;
  if (allowFallbacks && !sameList(choice.reply_fallback_chain, live.reply_fallback_chain)) out.reply_fallback_chain = choice.reply_fallback_chain;
  return out;
}

export interface Lists {
  engines: PickerOption[];
  writers: PickerOption[];
  replyModels: PickerOption[];
}

/** The boxes after a click on a suggested preset. Greyed or unlisted choices are never filled in. */
export function presetDraft(preset: PresetEntry, lists: Lists, current: Draft): Draft {
  const picks = presetPicks(preset, lists, {
    memory_engine_id: current.engine,
    memory_writer_model_id: current.writer_model_id,
    reply_model_id: current.reply_model_id,
  });
  return { ...current, engine: picks.memory_engine_id, writer_model_id: picks.memory_writer_model_id, reply_model_id: picks.reply_model_id };
}

// ---------------------------------------------------------------------------
// Names and numbers
// ---------------------------------------------------------------------------

export function modelName(catalog: CatalogPayload | null, id: string): string {
  if (!id) return "Not chosen";
  const found = catalog?.models.find((m) => m.model_id === id);
  if (found) return found.display_name;
  if (id === catalog?.embedding.model_id) {
    return id.split("/").pop()!.split("-").map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(" ");
  }
  return id;
}

export function engineName(catalog: CatalogPayload | null, id: string): string {
  if (!id) return "Not chosen";
  const label = catalog?.engines.find((e) => e.id === id)?.label ?? (id === "mem0_oss" ? "Mem0" : id);
  return label.replace("Mem0 OSS", "Mem0");
}

export function fallbackName(catalog: CatalogPayload | null, chain: string[]): string {
  return chain.length ? chain.map((id) => modelName(catalog, id)).join(", then ") : "None";
}

export const ROLE_NAMES: Record<SetupRole, string> = {
  reply: "Reply",
  writer: "Memory writer",
  embedding: "Embedding",
  small_talk: "Small talk",
};

/** US dollars. An unknown amount is "Not known", never $0. */
export function usdText(v: number | null | undefined): string {
  if (v === null || v === undefined) return NOT_KNOWN;
  if (v === 0) return "$0.00";
  if (v >= 0.01) return `$${v.toFixed(2)}`;
  if (v < 0.000001) return "less than $0.000001";
  return `$${v.toFixed(6).replace(/0+$/, "")}`;
}

export function costText(v: number | null, state: CostState): string {
  if (state === "unknown" || (v === null && state === "final")) return NOT_KNOWN;
  if (state === "pending") return v === null ? "Not final yet" : `${usdText(v)} (Not final yet)`;
  return usdText(v);
}

export function numText(v: number | null | undefined): string {
  return v === null || v === undefined ? NOT_KNOWN : v.toLocaleString("en-US");
}

export function secondsText(ms: number): string {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}

// ---------------------------------------------------------------------------
// Turns
// ---------------------------------------------------------------------------

/** A side that has answered fewer messages than the other one. null = both are level. */
export function behindSide(sides: SetupSideState[]): SetupSide | null {
  if (sides.length < 2) return null;
  const [a, b] = sides;
  if (a.turns === b.turns) return null;
  return a.turns < b.turns ? a.side : b.side;
}

/** The message a behind side still owes an answer to: the last one the other side answered. */
export function owedMessage(sides: SetupSideState[], side: SetupSide): string | null {
  if (behindSide(sides) !== side) return null;
  const other = sides.find((s) => s.side !== side);
  return [...(other?.messages ?? [])].reverse().find((m) => m.role === "user")?.text ?? null;
}

export function errorCode(err: unknown): string | null {
  const code = (err as { detail?: { code?: unknown } } | null)?.detail?.code;
  return typeof code === "string" ? code : null;
}

export function errorText(err: unknown, fallback = "Something went wrong. Try again."): string {
  const e = err as { message?: string; detail?: { message?: unknown } } | null;
  if (typeof e?.detail?.message === "string") return e.detail.message;
  return e?.message || fallback;
}
