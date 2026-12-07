export type BrainPageState = "loading" | "denied" | "error" | "ready";

export interface BrainPageInputs {
  roleLoading: boolean;
  canView: boolean;
  brainLoading: boolean;
  /** Only the /brain failure that left the page with no data. Later refresh failures never come here. */
  brainError: string | null;
  /** True while the overview (and, for at most 3 seconds, the report card) is still arriving. */
  overviewLoading: boolean;
}

/**
 * One answer to "what should the whole Brain page show right now?", so it opens once, fully
 * loaded, instead of sections popping in and pushing each other down.
 */
export function brainPageState(i: BrainPageInputs): BrainPageState {
  if (i.roleLoading) return "loading";
  if (!i.canView) return "denied";
  if (i.brainError !== null) return "error";
  if (i.brainLoading || i.overviewLoading) return "loading";
  return "ready";
}
