// Pure rules for the Configuration page: its tabs, which typed boxes are unsaved, and the setup checklist.

export type ConfigTab = "channels" | "ai" | "rules" | "integrations";

export const CONFIG_TABS: { id: ConfigTab; label: string }[] = [
  { id: "channels", label: "Channels" },
  { id: "ai", label: "AI behaviour" },
  { id: "rules", label: "Business rules" },
  { id: "integrations", label: "Integrations" },
];

export function configTabFromUrl(value: string | null): ConfigTab {
  return CONFIG_TABS.find((t) => t.id === value)?.id ?? "channels";
}

/** The Anril Brain page lists operator settings by key; this is the tab that edits each one. */
export function tabForBrainRow(key: string): ConfigTab {
  return key === "language_mode" || key === "retrieval_mode" ? "ai" : "integrations";
}

/** Text typed but not saved yet. idleClose is null until the box is touched. */
export interface Drafts {
  gemini: string;
  jina: string;
  astro_bridge_url: string;
  astro_bridge_api_key: string;
  idleClose: string | null;
}

export interface UnsavedField {
  id: keyof Drafts;
  label: string;
}

const TYPED_BOXES: { id: Exclude<keyof Drafts, "idleClose">; label: string }[] = [
  { id: "gemini", label: "Gemini API key" },
  { id: "jina", label: "Jina API key" },
  { id: "astro_bridge_url", label: "Partner app base URL" },
  { id: "astro_bridge_api_key", label: "Partner app API key" },
];

export function unsavedFields(drafts: Drafts, savedIdleDays: number): UnsavedField[] {
  const fields: UnsavedField[] = TYPED_BOXES.filter((f) => drafts[f.id].trim() !== "");
  if (drafts.idleClose !== null && drafts.idleClose.trim() !== String(savedIdleDays)) {
    fields.push({ id: "idleClose", label: "Unpaid deal days" });
  }
  return fields;
}

export interface ChecklistInput {
  credentials: Record<string, string>;
  aiReplyOn: boolean;
  /** SMS switched on AND its provider key saved; null when it could not be read. */
  smsConnected: boolean | null;
  telecallingOn: boolean;
  callingProvider: "telecmi" | "sim_basic" | null;
  /** Modules tab state of the knowledge base; null when it could not be read. */
  knowledgeState: string | null;
  /** People on the team other than the owner; null when it could not be read. */
  teamCount: number | null;
}

export type ChecklistState = "done" | "todo" | "skip" | "unknown";

export interface ChecklistRow {
  id: "channel" | "calling" | "ai" | "knowledge" | "team";
  label: string;
  state: ChecklistState;
  detail: string;
  /** A tab on this page, or another page of this client. */
  target: ConfigTab | "knowledge" | "team";
}

const CHANNELS = ["whatsapp", "telegram", "instagram", "facebook"];

export function checklistRows(i: ChecklistInput): ChecklistRow[] {
  let channel: Pick<ChecklistRow, "state" | "detail">;
  if (CHANNELS.some((c) => i.credentials[c] === "configured") || i.smsConnected) channel = { state: "done", detail: "Connected" };
  else if (i.smsConnected === null) channel = { state: "unknown", detail: "Could not check SMS" };
  else channel = { state: "todo", detail: "No channel yet" };

  let calling: Pick<ChecklistRow, "state" | "detail">;
  if (!i.telecallingOn) calling = { state: "skip", detail: "Telecalling is off for this client" };
  else if (i.callingProvider === "sim_basic") calling = { state: "done", detail: "SIM Basic" };
  else if (i.credentials.telecalling === "configured") calling = { state: "done", detail: "Cloud Telephony" };
  else calling = { state: "todo", detail: "Cloud Telephony is picked, but its account details are missing" };

  let ai: Pick<ChecklistRow, "state" | "detail" | "target">;
  if (!i.aiReplyOn) ai = { state: "todo", detail: "Switched off", target: "ai" };
  else if (i.credentials.ai_gemini !== "configured") ai = { state: "todo", detail: "On, but there is no Gemini key", target: "integrations" };
  else ai = { state: "done", detail: "On", target: "ai" };

  let knowledge: Pick<ChecklistRow, "state" | "detail">;
  if (i.knowledgeState === "active" || i.knowledgeState === "idle") knowledge = { state: "done", detail: "Files added" };
  else if (i.knowledgeState === "off") knowledge = { state: "skip", detail: "Messaging is off for this client" };
  else if (i.knowledgeState === "unused") knowledge = { state: "todo", detail: "No files yet" };
  else knowledge = { state: "unknown", detail: "Could not check" };

  let team: Pick<ChecklistRow, "state" | "detail">;
  if (i.teamCount === null) team = { state: "unknown", detail: "Could not check" };
  else if (i.teamCount === 0) team = { state: "todo", detail: "Only the owner so far" };
  else team = { state: "done", detail: `${i.teamCount} besides the owner` };

  return [
    { id: "channel", label: "Channel connected", ...channel, target: "channels" },
    { id: "calling", label: "Calling provider ready", ...calling, target: "channels" },
    { id: "ai", label: "AI reply on", ...ai },
    { id: "knowledge", label: "Knowledge added", ...knowledge, target: "knowledge" },
    { id: "team", label: "Team invited", ...team, target: "team" },
  ];
}
