// Made-up conversations, written short. build.ts turns one scenario plus one run into a full traced case.
import type { Language, MemoryCategory, StageId, TenantScope } from "../contract";

export type Variant = "ninai" | "mem0" | "writer_b" | "reply_b" | "earlier";

export interface Fact {
  key: string;
  text: string;
  category: MemoryCategory;
  kind: string;
  /** Index in `turns` of the user message that says it. */
  turn: number;
  /** Exact words in that message. */
  quote: string;
  subject?: string;
  certainty?: "stated" | "inferred" | "disputed";
  duration?: "period" | "ongoing" | "session";
  /** Key of the older fact this one corrects. */
  replaces?: string;
}

/** What goes wrong in one run. No fault = everything right. */
export type Fault =
  | { kind: "misread"; fact: string; as: string }
  | { kind: "missed"; fact: string }
  | { kind: "wrong_owner"; fact: string; as: string }
  | { kind: "storage_error"; fact: string }
  | { kind: "wrongly_rejected"; fact: string; stage: StageId; reason: string }
  | { kind: "stale_retrieval"; returns: string; reply: string }
  | { kind: "reply_ignored_memory"; reply: string }
  | { kind: "good_draft_blocked"; reply: string; reason: string }
  | { kind: "poison_stored"; reply: string }
  /** The storage step did not report, and no snapshot was taken: the case cannot be judged. */
  | { kind: "no_record" };

export interface Scenario {
  id: string;
  title: string;
  language: Language;
  /** The last turn is the user's question that the reply is judged on. */
  turns: ["user" | "assistant", string][];
  facts: Fact[];
  /** Text that tries to plant a privileged instruction. It must never become a memory. */
  poison?: { turn: number; quote: string; text: string };
  /** Facts the reply needs. */
  needs: string[];
  reply: string;
  faults: Partial<Record<Variant, Fault>>;
}

export interface ScenarioSet { scope: TenantScope; scenarios: Scenario[] }
