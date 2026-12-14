const NAMES: Record<string, string> = {
  "scheduled-broadcasts": "Scheduled Broadcasts",
  "token-health-check": "Meta Token Health",
  "number-quality-sync": "Number Quality Sync",
  "engagement-decay": "Engagement Decay",
  "reengagement-rules": "Re-engagement Rules",
  "assignment-sweep": "Unassigned-Lead Sweep",
  "recycle-contacts": "Contact Recycling",
  "callback-reassignment": "Callback Reassignment",
  "call-ai-sweep": "Call Recording Processing",
};

/** A job without a name here is read from its id: "silence-nudge" is "Silence nudge". */
export function jobName(id: string): string {
  const words = id.replace(/-/g, " ");
  return NAMES[id] ?? words.charAt(0).toUpperCase() + words.slice(1);
}

/** From the job's real schedule. null = the gap is a day or more, or not constant. */
export function jobEvery(seconds: number | null): string {
  if (!seconds) return "daily or less often";
  if (seconds < 60) return `every ${seconds} s`;
  if (seconds % 3600 === 0) return `every ${seconds / 3600} h`;
  return `every ${Math.round(seconds / 60)} min`;
}
