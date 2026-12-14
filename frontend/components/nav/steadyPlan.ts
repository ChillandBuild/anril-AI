/** The menu list as it stands just before a section opens or closes. All in px. */
export interface SteadyInput {
  /** The row to keep still, measured from the top of the list. */
  rowTop: number;
  rowHeight: number;
  scroll: number;
  /** Height of the list that shows at once. */
  view: number;
  /** Full height of the list. */
  content: number;
  /** What each section's box is about to gain or lose, and whether it sits above the row. */
  grows: readonly { above: boolean; by: number }[];
  /** Height of the box opening under the row, when it must end up in view. */
  reveal?: number;
}

/** Where the row shows on screen at the start and at the end (px from the list's top edge). */
export interface SteadyPlan {
  from: number;
  to: number;
}

/**
 * Where the kept row ends up: where it is now, unless the list becomes too
 * short to scroll it there, or a menu opening under it would stay hidden.
 */
export function planSteady({ rowTop, rowHeight, scroll, view, content, grows, reveal }: SteadyInput): SteadyPlan {
  const from = rowTop - scroll;
  const endTop = grows.reduce((top, g) => top + (g.above ? g.by : 0), rowTop);
  const endContent = grows.reduce((height, g) => height + g.by, content);
  const want = reveal ? Math.max(0, Math.min(from, view - rowHeight - reveal)) : from;
  const endScroll = Math.min(Math.max(0, endTop - want), Math.max(0, endContent - view));
  return { from, to: endTop - endScroll };
}

/** The scroll position that shows the row in its place at `progress` (0 to 1) of the animation. */
export function scrollFor({ from, to }: SteadyPlan, progress: number, rowTop: number): number {
  return Math.max(0, rowTop - (from + (to - from) * progress));
}
