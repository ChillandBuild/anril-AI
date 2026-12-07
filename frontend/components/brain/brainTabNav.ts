export type TabKey = "ArrowLeft" | "ArrowRight" | "Home" | "End";

/** Which tab a keypress moves to, wrapping at both ends (the WAI-ARIA tabs pattern). */
export function nextTabIndex(current: number, key: TabKey, length: number): number {
  if (length <= 0) return 0;
  if (key === "Home") return 0;
  if (key === "End") return length - 1;
  const step = key === "ArrowRight" ? 1 : -1;
  return (current + step + length) % length;
}
