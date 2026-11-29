import type { CallList, CallListRow } from "@/lib/callIqApi";

/** Leads to call: words and filters, kept apart from the screen so they can be tested. */

export const ANY_LANGUAGE = "Any";

/** "Priya 8 · Karthik 4 · Not given yet 3", or "Not given yet 3" / "Nobody has any" when empty. */
export function givenToLine(list: Pick<CallList, "given_to" | "unassigned">): string {
  const parts = list.given_to.map((g) => `${g.name} ${g.count}`);
  if (list.unassigned > 0) parts.push(`Not given yet ${list.unassigned}`);
  return parts.length ? parts.join(" · ") : "Nobody has any";
}

/** "Any" keeps every row; a language keeps only the rows whose latest call named it. */
export function filterByLanguage<T extends Pick<CallListRow, "language">>(rows: T[], language: string): T[] {
  if (!language || language === ANY_LANGUAGE) return rows;
  return rows.filter((r) => r.language === language);
}

/** The chips to show: Any first, then each language that appears in the rows (A to Z). */
export function languagesIn(rows: Pick<CallListRow, "language">[]): string[] {
  const seen = new Set(rows.map((r) => r.language).filter((l) => l && l !== ANY_LANGUAGE));
  return [ANY_LANGUAGE, ...Array.from(seen).sort((a, b) => a.localeCompare(b))];
}

/** "tamil" -> "Tamil". */
export function languageLabel(language: string): string {
  return language ? language.charAt(0).toUpperCase() + language.slice(1) : ANY_LANGUAGE;
}

export function kindLabel(kind: CallList["kind"]): string {
  return kind === "upload" ? "Upload" : "Fills itself";
}

export function countLabel(n: number): string {
  return n === 1 ? "1 lead" : `${n} leads`;
}

/** The "How leads are shared" line. It only points at the settings: a sentence about push / pull could be wrong. */
export const SHARING_LINE = "Set in Telecalling settings";

/** Who sees "How leads are shared" (and so may read the telecalling settings), and who gets its Change link. */
export function settingsAccess(role: string | null, permissions: string[]): { view: boolean; edit: boolean } {
  const edit = role === "owner" || permissions.includes("settings.manage");
  return { view: edit || permissions.includes("settings.view"), edit };
}

/** The retry rules Anril follows after a call that did not connect. `maxAttempts` comes from the config. */
export function retryLines(maxAttempts: number | undefined): string[] {
  const lines = [
    "Not picked: try again after 2 hours.",
    "Busy: try again after 30 minutes.",
    "Switched off, or 3 misses in a row: try again tomorrow at 10 AM.",
  ];
  if (maxAttempts && maxAttempts > 0) lines.push(`Up to ${maxAttempts} tries for one lead.`);
  return lines;
}
