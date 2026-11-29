/** The two optional "Stop when they…" ticks on the Start a follow-up sheet, and how they travel to the Follow-ups builder. */

export interface StopTicks {
  booked: boolean;
  lost: boolean;
}

export interface StopFlags {
  stop_on_booked: boolean;
  stop_on_lost: boolean;
}

export function stopFlagsFromTicks(ticks: StopTicks): StopFlags {
  return { stop_on_booked: ticks.booked, stop_on_lost: ticks.lost };
}

/** Adds &stops=booked,lost to a Follow-ups link. Nothing ticked adds nothing. */
export function followUpHrefWithStops(href: string, ticks: StopTicks): string {
  const parts = [ticks.booked && "booked", ticks.lost && "lost"].filter(Boolean);
  return parts.length ? `${href}&stops=${parts.join(",")}` : href;
}

/** Reads ?stops= back. No param (every other way into Follow-ups) = both off. */
export function stopFlagsFromParam(param: string | null | undefined): StopFlags {
  const set = new Set((param ?? "").split(",").map((s) => s.trim()));
  return { stop_on_booked: set.has("booked"), stop_on_lost: set.has("lost") };
}

/** "Picked people · 28 Nov" (India date). */
export function defaultFollowUpName(at: Date = new Date()): string {
  const day = at.toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });
  return `Picked people · ${day}`;
}
