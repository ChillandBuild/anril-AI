/**
 * Call Report v1 helpers: labels, tones and speech-bar layout for the manager's
 * report panel. Pure functions, no React. Tones reuse the TONE_CHIP palette in call-wrapup.ts.
 */
import type {
  CallLog, CallReport, ReportDirection, ReportHandling, ReportMood, SpeechSegments,
} from "@/lib/api";
import { TEMPERATURE_LABEL, type Tone } from "@/lib/call-wrapup";

export interface SpeechBar {
  leftPct: number;
  widthPct: number;
}

/** True when the report has at least one section the panel can draw (segments alone don't count). */
export function hasReportContent(report: CallReport | null | undefined): boolean {
  if (!report) return false;
  const talk = report.talk;
  return Boolean(
    report.mood?.length ||
      report.turning_point ||
      report.objections?.length ||
      report.promises?.length ||
      report.coach ||
      (talk && (isNumber(talk.longest_monologue_s) || isNumber(talk.dead_air_s))),
  );
}

function isNumber(n: unknown): n is number {
  return typeof n === "number" && Number.isFinite(n);
}

/** The lead's temperature from the CRM check, or null when unknown ("none" / empty). */
export function temperatureOf(log: Pick<CallLog, "ai_call_status">): "hot" | "warm" | "cold" | null {
  const t = log.ai_call_status;
  return t === "hot" || t === "warm" || t === "cold" ? t : null;
}

/** True when the verdict row has something to show: a score, a temperature or a next step. */
export function hasVerdict(log: CallLog): boolean {
  const scored = log.score != null && (log.score_status === "scored" || log.score_status === "provisional");
  return scored || temperatureOf(log) !== null || Boolean(log.ai_summary?.next_action?.trim());
}

/** 48 -> "0:48", 125 -> "2:05". Negative, NaN and Infinity read as "0:00". */
export function formatSeconds(seconds: number): string {
  const total = isNumber(seconds) && seconds > 0 ? Math.round(seconds) : 0;
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export const MOOD_LABEL: Record<ReportMood, string> = { positive: "Positive", neutral: "Neutral", negative: "Negative" };
const MOOD_TONE: Record<ReportMood, Tone> = { positive: "won", neutral: "lost", negative: "missed" };

export function moodLabel(mood: ReportMood): string {
  return MOOD_LABEL[mood] ?? "Neutral";
}
export function moodTone(mood: ReportMood): Tone {
  return MOOD_TONE[mood] ?? "lost";
}

export const HANDLING_LABEL: Record<ReportHandling, string> = { handled: "Handled", partly: "Partly", dodged: "Dodged" };
const HANDLING_TONE: Record<ReportHandling, Tone> = { handled: "won", partly: "warm", dodged: "blocked" };

export function handlingLabel(handling: ReportHandling): string {
  return HANDLING_LABEL[handling] ?? "Partly";
}
export function handlingTone(handling: ReportHandling): Tone {
  return HANDLING_TONE[handling] ?? "warm";
}

export const DIRECTION_LABEL: Record<ReportDirection, string> = { warmed: "Warmed up", cooled: "Went cold" };
const DIRECTION_TONE: Record<ReportDirection, Tone> = { warmed: "won", cooled: "cold" };

export function directionLabel(direction: ReportDirection): string {
  return DIRECTION_LABEL[direction] ?? "Went cold";
}
export function directionTone(direction: ReportDirection): Tone {
  return DIRECTION_TONE[direction] ?? "cold";
}

/** Hot / Warm / Cold label for ai_call_status; null for "none", null or anything unknown. */
export function temperatureLabel(status: CallLog["ai_call_status"] | undefined): string | null {
  return status === "hot" || status === "warm" || status === "cold" ? TEMPERATURE_LABEL[status] : null;
}
export function temperatureTone(status: CallLog["ai_call_status"] | undefined): Tone {
  return status === "hot" || status === "warm" || status === "cold" ? status : "neutral";
}

/**
 * Lay speech segments [[start, end], ...] (seconds) out as bars on a 0-100% track.
 * Segments are clamped to the call length; empty, reversed or out-of-range ones are dropped.
 */
export function speechBars(segments: SpeechSegments | null | undefined, duration: number): SpeechBar[] {
  if (!segments?.length || !isNumber(duration) || duration <= 0) return [];
  const bars: SpeechBar[] = [];
  for (const seg of segments) {
    if (!Array.isArray(seg) || !isNumber(seg[0]) || !isNumber(seg[1])) continue;
    const start = Math.min(Math.max(seg[0], 0), duration);
    const end = Math.min(Math.max(seg[1], 0), duration);
    if (end <= start) continue;
    bars.push({ leftPct: (start / duration) * 100, widthPct: ((end - start) / duration) * 100 });
  }
  return bars;
}

type SegmentsBySide = { telecaller?: SpeechSegments; customer?: SpeechSegments } | null | undefined;

/** True when either side has at least one saved speech segment (mono and legacy calls have none). */
export function hasSegments(segments: SegmentsBySide): boolean {
  return Boolean(segments?.telecaller?.length || segments?.customer?.length);
}

/** Latest segment end across both sides, in seconds; 0 when there are none. */
export function segmentsDuration(segments: SegmentsBySide): number {
  let max = 0;
  for (const side of [segments?.telecaller, segments?.customer]) {
    for (const seg of side ?? []) {
      if (Array.isArray(seg) && isNumber(seg[1]) && seg[1] > max) max = seg[1];
    }
  }
  return max;
}

export interface InShortChip {
  label: string;
  tone: Tone;
}
export interface InShort {
  story: string | null;
  chips: InShortChip[];
  /** Says the card is Anril's reading, and whether the telecaller has wrapped the call up. */
  note: string;
}

const IN_SHORT_MOOD: Record<ReportMood, string> = { positive: "Happy", neutral: "Neutral", negative: "Unhappy" };

/** The mood most of the call was in; a tie goes to the mood heard later in the call. */
function mainMood(items: CallReport["mood"]): ReportMood | null {
  const known = (items ?? []).filter((m) => m.mood in IN_SHORT_MOOD);
  if (!known.length) return null;
  const count = new Map<ReportMood, { n: number; last: number }>();
  for (const m of known) {
    const c = count.get(m.mood) ?? { n: 0, last: -Infinity };
    count.set(m.mood, { n: c.n + 1, last: Math.max(c.last, m.start) });
  }
  return Array.from(count.entries()).sort((a, b) => b[1].n - a[1].n || b[1].last - a[1].last)[0][0];
}

/** The "In short" card: Anril's one-line story plus chips, built only from data the call already has.
 *  "Visit asked" appears only when the AI suggestion says the customer wanted a visit. */
export function inShortOf(log: CallLog): InShort | null {
  const s = log.evaluation?.suggestion ?? null;
  const story = s?.story?.trim() || log.ai_summary?.brief?.trim().split("\n")[0]?.trim() || null;
  const chips: InShortChip[] = [];
  const temp = temperatureOf(log) ?? s?.temperature ?? null;
  if (temp) chips.push({ label: TEMPERATURE_LABEL[temp], tone: temp });
  if (s?.visit?.wanted) chips.push({ label: "Visit asked", tone: "callback" });
  const mood = mainMood(log.evaluation?.report?.mood);
  if (mood) chips.push({ label: IN_SHORT_MOOD[mood], tone: moodTone(mood) });
  const topic = s?.topic?.trim();
  if (topic) chips.push({ label: topic, tone: "neutral" });
  if (!story && !chips.length) return null;
  const note = log.manual_status
    ? "Anril's reading of this call. The telecaller's saved result is in the wrap-up."
    : "Anril's reading of this call. Not wrapped up yet.";
  return { story, chips, note };
}
