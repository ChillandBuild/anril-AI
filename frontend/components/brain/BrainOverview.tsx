// The Overview tab now lives in OverviewTab.tsx. What stays here is what other code imports.
export type { BrainOverviewData } from "./types";

/** "Picked 1st/2nd": a click adds the goal at the end, or takes it off. Two at most. */
export function toggleGoal(goals: string[], key: string): string[] {
  if (goals.includes(key)) return goals.filter((g) => g !== key);
  return goals.length >= 2 ? [goals[0], key] : [...goals, key];
}
