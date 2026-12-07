// Line helpers for the Profile and the History view. Hunk positions are gone with the
// review screen; what is left is line splitting, word counting and a display-only diff.

export function normalize(line: string | null | undefined): string {
  return (line ?? "").split(/\s+/).filter(Boolean).join(" ");
}

/** \r\n and \r become \n, and one trailing newline is ignored — same as lines_of(). */
export function splitLines(text: string | null | undefined): string[] {
  const t = (text ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!t) return [];
  const parts = t.split("\n");
  if (parts[parts.length - 1] === "") parts.pop();
  return parts;
}

/** Whole-text comparison key: blank lines and spacing don't count as changes. */
export function normalizeText(text: string | null | undefined): string {
  return splitLines(text).map(normalize).filter(Boolean).join("\n");
}

export function wordCount(text: string): number {
  return text.split(/\s+/).filter(Boolean).length;
}

export type DiffRow = { type: "same" | "add" | "remove"; text: string };

/** Plain LCS line diff for the History view — display only. */
export function lineDiff(before: string, after: string): DiffRow[] {
  const a = splitLines(before);
  const b = splitLines(after);
  const n = a.length;
  const m = b.length;
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] =
        normalize(a[i]) === normalize(b[j]) ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const rows: DiffRow[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (normalize(a[i]) === normalize(b[j])) {
      rows.push({ type: "same", text: b[j] });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      rows.push({ type: "remove", text: a[i++] });
    } else {
      rows.push({ type: "add", text: b[j++] });
    }
  }
  while (i < n) rows.push({ type: "remove", text: a[i++] });
  while (j < m) rows.push({ type: "add", text: b[j++] });
  return rows;
}
