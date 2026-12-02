import { RATE_PER_CALL_INR, call } from "@/lib/voiceCampaigns";

/* Bulk Calls AI agent: the types, the plain-words helpers and the three API calls the AI screens use. */

/* ---------- Types (what the server sends) ---------- */

export type AiUsage = {
  calls: number;
  minutes: number;
  minutes_cap: number;
  provider_rupees: number;
  line_rupees: number;
};

/** The "ai" part of GET /voice-campaigns/config. */
export type VoiceAiConfig = {
  enabled: boolean;
  has_gemini_key: boolean;
  second_agent: boolean;
  usage: AiUsage | null;
};

export type TranscriptMode = "full" | "summary" | "none";
export type Handover = "warm" | "blind";
export type AiDown = "pause" | "recording" | "telecaller" | "second_agent";

/** The five text boxes, the voice and the transcript choice on the Call AI page. */
export type CallAiProfile = {
  about: string;
  products: string;
  questions: string;
  tone: string;
  never: string;
  voice: string;
  transcript: TranscriptMode;
};

export type CallAiPage = {
  profile: CallAiProfile;
  voices: string[];
  has_whatsapp_setup: boolean;
  has_gemini_key: boolean;
};

/** One campaign's AI choices, as sent to and read from the server. */
export type AiSettings = {
  goal: string;
  interested_rule: string;
  handover: Handover;
  on_ai_down: AiDown;
  max_seconds: number;
};

/** What happened with the AI on one call. "none_free" and "missed" are the telecaller side of a handover. */
export type AiHandover = Handover | "none_free" | "missed" | "failed";

export type AiMeter = {
  calls: number;
  minutes: number;
  provider_rupees: number;
  line_rupees: number;
  outcomes: { interested: number; not_interested: number; handed_over: number; order_notes: number; failed: number };
  quality: { reply_ms_avg: number | null; reply_ms_max: number | null; interruptions: number; cut_off: number };
};

export type AiTranscriptLine = { role: "person" | "ai"; text: string };
export type AiConversation = { summary: string | null; transcript: AiTranscriptLine[] };

/* ---------- Limits (the server refuses anything beyond these) ---------- */

export const CALL_AI_LIMITS = { about: 1500, products: 3000, questions: 4000, tone: 600, never: 800 } as const;
export type CallAiTextField = keyof typeof CALL_AI_LIMITS;
export const GOAL_MAX = 300;
export const RULE_MAX = 300;
export const MINUTES_MIN = 1;
export const MINUTES_MAX = 15;
export const MINUTES_DEFAULT = 5;

export const TRANSCRIPT_OPTIONS: { value: TranscriptMode; label: string; help: string }[] = [
  { value: "full", label: "Full conversation", help: "Keep every word the AI and the person said. Best for checking quality." },
  { value: "summary", label: "Summary only", help: "Keep a short summary of each call, not the words." },
  { value: "none", label: "Nothing", help: "Keep no summary and no words. Only the result of the call is saved." },
];

export const HANDOVER_OPTIONS: { value: Handover; label: string; help: string }[] = [
  { value: "warm", label: "Warm", help: "The AI tells the telecaller who the person is and what they want, then connects them." },
  { value: "blind", label: "Blind", help: "The person goes straight through to the telecaller. Faster, but the telecaller starts cold." },
];

export const AI_DOWN_OPTIONS: { value: AiDown; label: string; help: string }[] = [
  { value: "pause", label: "Pause and try again", help: "Calls wait and retry every minute until the AI agent is back." },
  { value: "recording", label: "Play the recording", help: "People hear a recording instead, and press 1 as in a normal campaign." },
  { value: "telecaller", label: "Ring a telecaller", help: "A free telecaller talks to the person instead of the AI." },
  { value: "second_agent", label: "Use the second AI agent", help: "A backup AI agent in another place takes the call." },
];

/* ---------- The campaign choices on the steps ---------- */

export type StartMode = "recording" | "ai";

/** Every AI choice the steps keep. minutes is text because it is typed into a box. */
export type AiChoices = {
  mode: StartMode;
  goal: string;
  interestedRule: string;
  handover: Handover;
  onAiDown: AiDown;
  minutes: string;
};

export function defaultAiChoices(): AiChoices {
  return { mode: "recording", goal: "", interestedRule: "", handover: "warm", onAiDown: "pause", minutes: String(MINUTES_DEFAULT) };
}

/** Whole minutes 1-15 from the box, or null when it is empty, not a number, or out of range. "5" -> 5. */
export function parseMinutes(text: string): number | null {
  if (!/^\d{1,2}$/.test(text.trim())) return null;
  const n = Number(text.trim());
  return n >= MINUTES_MIN && n <= MINUTES_MAX ? n : null;
}

/** The ai_settings the server wants. Call only after aiProblem() said null. Example: 5 minutes -> max_seconds 300. */
export function buildAiSettings(c: AiChoices): AiSettings {
  return {
    goal: c.goal.trim(),
    interested_rule: c.interestedRule.trim(),
    handover: c.handover,
    on_ai_down: c.mode === "ai" ? c.onAiDown : "pause",
    max_seconds: (parseMinutes(c.minutes) ?? MINUTES_DEFAULT) * 60,
  };
}

/** True when the campaign needs a recording: a recording campaign always, an AI one only to play when the AI is down. */
export function needsRecording(c: AiChoices): boolean {
  return c.mode === "recording" || c.onAiDown === "recording";
}

/** True when the AI is used at all: it starts the call, or a press of 1 goes to it. */
export function usesAi(c: AiChoices, onInterested: string): boolean {
  return c.mode === "ai" || onInterested === "ai";
}

/** What the steps know about the account, for the checks below. */
export type AiContext = {
  hasGeminiKey: boolean;
  secondAgent: boolean;
  telecallersWithMobile: number;
  recordingId: string;
};

/** Whether the AI fields on step 2 / the confirm step are complete: a plain sentence, or null when all is well.
 *  The server checks the same rules again and its sentence is shown as it is. */
export function aiProblem(c: AiChoices, onInterested: string, ctx: AiContext): string | null {
  if (!usesAi(c, onInterested)) return null;
  if (!ctx.hasGeminiKey) return "The AI agent talks using your own Gemini key. Ask the Anril team to add it first.";
  if (!c.goal.trim() || !c.interestedRule.trim()) {
    return "Please write the AI agent's goal for this campaign and what counts as interested.";
  }
  if (c.goal.trim().length > GOAL_MAX) return `The goal can be at most ${GOAL_MAX} letters.`;
  if (c.interestedRule.trim().length > RULE_MAX) return `"Who counts as interested" can be at most ${RULE_MAX} letters.`;
  if (parseMinutes(c.minutes) === null) return `Pick a call length from ${MINUTES_MIN} to ${MINUTES_MAX} minutes.`;
  if (c.mode === "ai") {
    if (c.onAiDown === "recording" && !ctx.recordingId) return "Pick a recording to play when the AI agent cannot take a call.";
    if (c.onAiDown === "telecaller" && ctx.telecallersWithMobile === 0) {
      return "Add a mobile number for at least one telecaller to ring them when the AI agent is down.";
    }
    if (c.onAiDown === "second_agent" && !ctx.secondAgent) {
      return "A second AI agent is not set up yet. Please pick another choice for when the AI is down.";
    }
  }
  return null;
}

/** The part of the create request that is about the AI. recording_id is undefined (so it is not sent) when the
 *  AI starts the call and no recording is needed. Example: AI campaign, down = pause -> {mode:"ai", ai_settings, recording_id: undefined}. */
export function aiCreateFields(c: AiChoices, onInterested: string): {
  mode: StartMode;
  ai_settings?: AiSettings;
  recording_id?: undefined;
} {
  const ai_settings = usesAi(c, onInterested) ? buildAiSettings(c) : undefined;
  return {
    mode: c.mode,
    ...(ai_settings ? { ai_settings } : {}),
    ...(needsRecording(c) ? {} : { recording_id: undefined }),
  };
}

/** The most the line can cost for an AI campaign, whole rupees: every person talking the full length. */
/** The longest an AI campaign can take: every call runs to its max length. Example: 118 people, 5 min each,
 *  4 at a time -> 148 min. Shown as "Up to 148 min", the same worst case the "Costs at most" tile uses. */
export function estimateAiMinutes(people: number, maxMinutes: number, atATime: number): number {
  if (people <= 0) return 0;
  return Math.max(1, Math.ceil((people * maxMinutes) / Math.max(atATime, 1)));
}

export function estimateAiLineInr(people: number, minutes: number, ratePerMinute: number = RATE_PER_CALL_INR): number {
  return Math.max(0, Math.ceil(people * minutes * ratePerMinute - 1e-9));
}

/* ---------- Words for the results screen ---------- */

/** Why a campaign stopped, in plain words, or null when there is nothing to add. */
export function stopReasonNote(reason: string | null | undefined): string | null {
  switch (reason) {
    case "monthly_cap": return "Stopped: this month's call limit was reached";
    case "switched_off": return "Stopped: Bulk Calls was switched off";
    case "ai_switched_off": return "Stopped: the AI agent was switched off for your account";
    case "ai_monthly_cap": return "Stopped: this month's AI minutes were used up";
    default: return null;
  }
}

export const AI_PAUSED_TEXT = "AI calls are paused: the AI agent is not answering. Calls wait and retry each minute.";

/** What happened at the handover, or null when there was none to show. */
export function handoverText(h: AiHandover | null | undefined): string | null {
  switch (h) {
    case "warm": return "Handed to a telecaller with a briefing";
    case "blind": return "Handed to a telecaller straight away";
    case "none_free": return "No telecaller was free";
    case "missed": return "The telecaller did not pick up";
    case "failed": return "The handover failed";
    default: return null;
  }
}

/** Milliseconds as seconds with one decimal, "-" when unknown. 900 -> "0.9 s". */
export function secondsText(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "-";
  return `${(ms / 1000).toFixed(1)} s`;
}

/** The tiles of the AI meter: [label, value]. Nothing is hidden, so a quiet campaign reads as zeros. */
export function meterTiles(m: AiMeter, rupees: (n: number) => string): [string, string][] {
  return [
    ["AI calls", String(m.calls)],
    ["AI minutes", String(m.minutes)],
    ["Line cost", rupees(m.line_rupees)],
    ["AI voice cost (estimate)", rupees(m.provider_rupees)],
    ["Interested", String(m.outcomes.interested)],
    ["Not interested", String(m.outcomes.not_interested)],
    ["Handed to a telecaller", String(m.outcomes.handed_over)],
    ["Order notes", String(m.outcomes.order_notes)],
    ["Failed", String(m.outcomes.failed)],
    ["Average reply time", secondsText(m.quality.reply_ms_avg)],
    ["Slowest reply", secondsText(m.quality.reply_ms_max)],
    ["Interruptions", String(m.quality.interruptions)],
    ["Hung up mid-sentence", String(m.quality.cut_off)],
  ];
}

/* ---------- API ---------- */

export const voiceCampaignsAi = {
  callAi: () => call<CallAiPage>("/call-ai"),
  saveCallAi: (profile: CallAiProfile) => call<CallAiPage>("/call-ai", { method: "PUT" }, profile),
  /** A filled-in page from the WhatsApp setup. Not saved. 404 when there is no WhatsApp setup. */
  fromWhatsapp: () => call<CallAiPage>("/call-ai/from-whatsapp"),
  conversation: (campaignId: string, callId: string) =>
    call<AiConversation>(`/${campaignId}/calls/${callId}/ai`),
};
