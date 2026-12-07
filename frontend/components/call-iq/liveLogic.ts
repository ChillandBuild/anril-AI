import { CONNECT_SAFE_PCT, minutesText, talkText, type MoveLeadsResult } from "@/lib/callIqApi";

/** Live board words and colours, kept apart from the screen so they can be tested. */

export type ConnectTone = "ok" | "amber";

/** Connected is "safe" from 40% of today's calls; below that the card turns amber. */
export function connectTone(pct: number): ConnectTone {
  return pct >= CONNECT_SAFE_PCT ? "ok" : "amber";
}

/** Today so far against yesterday up to the same time: "+3 vs yesterday by this time" / "Same as ...". */
export function vsLabel(today: number, yesterday: number): string {
  const diff = today - yesterday;
  if (diff === 0) return "Same as yesterday by this time";
  return diff > 0 ? `+${diff} vs yesterday by this time` : `−${-diff} vs yesterday by this time`;
}

/** Time on the phone, in the same words as Results. */
export function talkTime(seconds: number | undefined): string {
  return talkText(seconds);
}

/** Callbacks due now that are past their time ("late" is the Results ±15 minute rule, not this). */
export function pastTimeText(past: number): string {
  if (past <= 0) return "";
  return `${past} past their time`;
}

export function waitText(minutes: number | null | undefined): string {
  if (minutes === null || minutes === undefined) return "";
  return `oldest waited ${minutesText(minutes)}`;
}

export function providerLabel(provider: string | null | undefined): "Cloud" | "SIM" | null {
  if (provider === "telecmi") return "Cloud";
  if (provider === "sim_basic") return "SIM";
  return null;
}

/** Midnight in India (IST, UTC+5:30) at the start of the day `at` falls on. */
function istMidnight(at: Date): number {
  const offset = 330 * 60_000;
  const ist = new Date(at.getTime() + offset);
  return Date.UTC(ist.getUTCFullYear(), ist.getUTCMonth(), ist.getUTCDate()) - offset;
}

/** "Has not logged in today": their status last changed before today's IST midnight (or is unknown).
 * Someone who worked today and then logged out gets no banner. */
export function notLoggedInToday(since: string | null | undefined, now: Date): boolean {
  if (!since) return true;
  const t = new Date(since).getTime();
  if (Number.isNaN(t)) return true;
  return t < istMidnight(now);
}

export function idleBannerText(name: string, openLeads: number): string {
  return `${name} has not logged in today. ${openLeads === 1 ? "1 lead is waiting" : `${openLeads} leads are waiting`}.`;
}

/** Who can receive the leads: everyone shown on the board except the person they move away from. */
export function moveTargets<T extends { caller_id: string }>(people: T[], fromId: string): T[] {
  return people.filter((p) => p.caller_id !== fromId);
}

const leads = (n: number) => (n === 1 ? "1 lead" : `${n} leads`);

/** The line shown after Confirm. `chosen` = a person was picked (not "Share evenly"). */
export function moveResultText(result: MoveLeadsResult, chosen: boolean): string {
  if (result.no_one_free) return chosen ? "That person can't take leads right now." : "Nobody else is free right now.";
  if (result.moved === 0 && (result.kept ?? 0) > 0) return "Everyone on this list already has a caller.";
  if (result.moved === 0) return "No open leads to move.";
  if (result.to.length === 1) return `Moved ${leads(result.moved)} to ${result.to[0].name}`;
  return `Moved ${leads(result.moved)}: ${result.to.map((t) => `${t.name} ${t.count}`).join(", ")}`;
}

/** Added after the result line when more than 10,000 leads were waiting. `list` = giving a list. */
export function cappedText(result: MoveLeadsResult, list: boolean): string {
  if (!result.capped) return "";
  return list ? " Only the first 10,000 moved; give the list again for the rest." : " Only the first 10,000 moved; move again for the rest.";
}

/** One person's connected calls: "3 · 60%", or "0" with no calls yet. */
export function connectedText(connected: number | undefined, calls: number): string {
  const n = connected ?? 0;
  if (!calls) return String(n);
  return `${n} · ${Math.round((n / calls) * 100)}%`;
}
