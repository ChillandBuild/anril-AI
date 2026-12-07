import {
  INDIA_TIME_ZONE,
  type CampaignSummary,
  type InterestedAssign,
  type KeyRow,
  type OnInterested,
  type VoiceBatch,
  type VoiceRecording,
} from "@/lib/voiceCampaigns";
import { people } from "@/lib/bulkCallsActions";
import { defaultAiChoices, type AiChoices } from "@/lib/voiceCampaignsAi";

/** An old campaign's settings, ready to drop into the New campaign wizard. Name and people are not copied. */
export type CopiedSettings = {
  from: { id: string; name: string };
  /** null when the old recording is gone (deleted, or a fresh upload from before the library). */
  recordingId: string | null;
  recordingGone: boolean;
  onInterested: OnInterested;
  interestedAssign: InterestedAssign;
  keyRows: KeyRow[];
  ai: AiChoices;
};

/** Example: "New year offer" (recording anril, keys 2 = call back, 9 = stop, press 1 = connect) -> the wizard
 * opens on step 1 with all of that filled in and an empty name. */
export function wizardFromCampaign(c: CampaignSummary, recordings: VoiceRecording[]): CopiedSettings {
  const live = c.recording_id && recordings.some((r) => r.id === c.recording_id) ? c.recording_id : null;
  const keyRows = Object.entries(c.key_actions ?? {})
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, action]) => ({ key, action }));
  const ai: AiChoices = { ...defaultAiChoices(), mode: c.mode ?? "recording" };
  if (c.ai_settings) {
    ai.goal = c.ai_settings.goal;
    ai.interestedRule = c.ai_settings.interested_rule;
    ai.handover = c.ai_settings.handover;
    ai.onAiDown = c.ai_settings.on_ai_down;
    ai.minutes = String(Math.round(c.ai_settings.max_seconds / 60));
  }
  return {
    from: { id: c.id, name: c.name },
    recordingId: live,
    recordingGone: live === null,
    onInterested: c.on_interested ?? "callback",
    interestedAssign: c.interested_assign ?? "shared",
    keyRows,
    ai,
  };
}

const KIND_TEXT: Record<VoiceBatch["source_kind"], string> = {
  first: "First list",
  group: "Group",
  csv: "CSV",
  paste: "Pasted numbers",
  again: "Called again",
};

/** The India-time day a batch came in. Example: "2026-12-01T20:00:00Z" -> "2 Dec". */
export function batchDay(iso: string): string {
  return new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", timeZone: INDIA_TIME_ZONE });
}

/** Example: "4 Dec · CSV · chennai-dec.csv", "6 Dec · Pasted numbers", "30 Nov · First list". */
export function batchLabel(b: VoiceBatch): string {
  const kind = KIND_TEXT[b.source_kind];
  const named = (b.source_kind === "group" || b.source_kind === "csv") && b.source_name;
  return named ? `${batchDay(b.created_at)} · ${kind} · ${b.source_name}` : `${batchDay(b.created_at)} · ${kind}`;
}

const PRESS_ONE_TEXT: Record<OnInterested, string> = {
  callback: "call-back list",
  connect: "ring a free telecaller",
  ai: "Anril AI",
};
const KEY_TEXT: Record<string, string> = { callback: "call back", connect: "ring a telecaller", stop: "stop" };

/** The teal line under "Copy an old campaign". Example: "Copied from New year offer: recording anril,
 * pressing 1 → call-back list, keys 2 = call back, 9 = stop, pressed-1 people → Shared list. …" */
export function copyNote(c: CampaignSummary, s: CopiedSettings, recordings: VoiceRecording[]): string {
  const parts: string[] = [];
  if (s.ai.mode === "ai") {
    parts.push("Anril AI starts the call");
  } else {
    const rec = recordings.find((r) => r.id === s.recordingId);
    parts.push(rec ? `recording ${rec.name}` : "recording deleted (pick a new one)");
  }
  parts.push(`pressing 1 → ${PRESS_ONE_TEXT[s.onInterested]}`);
  if (s.ai.mode !== "ai") {
    const keys = s.keyRows.map((k) => `${k.key} = ${KEY_TEXT[k.action] ?? k.action}`).join(", ");
    parts.push(`keys ${keys || "none"}`);
  }
  if (s.onInterested !== "ai") {
    parts.push(`pressed-1 people → ${s.interestedAssign === "auto" ? "Given to a free telecaller" : "Shared list"}`);
  }
  return `Copied from ${c.name}: ${parts.join(", ")}. You can change any of these in the next steps. Its results stay with ${c.name}.`;
}

const KIND_SHORT: Record<VoiceBatch["source_kind"], string> = { ...KIND_TEXT, paste: "Pasted" };

/** The call list's "Added" column. Example: "4 Dec · CSV". */
export function batchShort(b: VoiceBatch): string {
  return `${batchDay(b.created_at)} · ${KIND_SHORT[b.source_kind]}`;
}

/** The line under the "Added" filter. Example: "Added on 4 Dec from chennai-dec.csv. 303 people." */
export function batchLine(b: VoiceBatch): string {
  const from = b.source_kind === "group" ? `the group ${b.source_name ?? ""}`.trim()
    : b.source_kind === "csv" ? (b.source_name ?? "a CSV file")
    : b.source_kind === "paste" ? "pasted numbers"
    : "the first list";
  const howMany = `${people(b.added_count)}.`;
  if (b.source_kind === "again") return `Called again on ${batchDay(b.created_at)}. ${howMany}`;
  return `Added on ${batchDay(b.created_at)} from ${from}. ${howMany}`;
}
